#!/usr/bin/env python3
"""The acceptance runner's SQLite probe needs no sqlite3 command-line tool and never writes.

The installed front-end host has Python but not the sqlite3 binary; the probe used to shell
out to it and the run died before the schema checks. Runs the probe in a subprocess whose PATH
holds no executables at all, against a disposable database shaped like the installed one.
"""
from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
TOOL = HERE / "post_install_acceptance.py"
PASSED: list[str] = []
FAILED: list[str] = []


def check(label: str, ok: bool, detail: str = "") -> None:
    (PASSED if ok else FAILED).append(label)
    print(f"  {'ok  ' if ok else 'FAIL'}  {label}" + (f": {detail}" if detail and not ok else ""))


PROBE = r"""
import importlib.util, json, sys
from pathlib import Path
spec = importlib.util.spec_from_file_location("acceptance", sys.argv[1])
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)
db = Path(sys.argv[2])
out = {
    "tables": mod.sqlite_tables(db),
    "users": mod.sqlite_count(db, "users"),
    "missing_table": mod.sqlite_count(db, "no_such_table"),
    "bad_name": mod.sqlite_count(db, "users; DROP TABLE users"),
    "not_a_db": mod.sqlite_tables(Path(sys.argv[3])),
    "not_a_db_count": mod.sqlite_count(Path(sys.argv[3]), "users"),
    "absent": mod.sqlite_tables(Path(sys.argv[4])),
    "core": list(mod.CORE_TABLES),
}
print(json.dumps(out))
"""


def main() -> int:
    with tempfile.TemporaryDirectory() as tmp:
        scratch = Path(tmp)
        db = scratch / "uiapi.db"
        empty_path = scratch / "no-executables"
        empty_path.mkdir()
        text = scratch / "notes.txt"
        text.write_text("not a database\n")

        # A database with the installed schema's core tables and one user row.
        probe_tables = json.loads(subprocess.run(
            [sys.executable, "-c", "import importlib.util,sys,json; s=importlib.util.spec_from_file_location('a', sys.argv[1]); "
             "m=importlib.util.module_from_spec(s); s.loader.exec_module(m); print(json.dumps(list(m.CORE_TABLES)))", str(TOOL)],
            capture_output=True, text=True, check=True).stdout)
        conn = sqlite3.connect(db)
        for name in probe_tables:
            conn.execute(f'CREATE TABLE "{name}" (id INTEGER PRIMARY KEY, note TEXT)')
        conn.execute('INSERT INTO "users" (note) VALUES (?)', ("seeded",))
        conn.commit()
        conn.close()
        before = hashlib.sha256(db.read_bytes()).hexdigest()
        siblings_before = sorted(p.name for p in scratch.iterdir())

        env = {k: v for k, v in os.environ.items() if k not in {"PATH", "SQLITE3"}}
        env["PATH"] = str(empty_path)
        run = subprocess.run([sys.executable, "-c", PROBE, str(TOOL), str(db), str(text), str(scratch / "absent.db")],
                             env=env, capture_output=True, text=True, timeout=60)
        check("the probe runs with no sqlite3 binary on PATH", run.returncode == 0, (run.stdout + run.stderr)[-800:])
        if run.returncode != 0:
            return 1
        out = json.loads(run.stdout.strip().splitlines()[-1])

        check("every core table is listed", all(t in out["tables"] for t in out["core"]), str(out["tables"]))
        check("the user count is read", out["users"] == 1, str(out["users"]))
        check("a missing table is None, not an exception", out["missing_table"] is None, str(out["missing_table"]))
        check("a table name that is not an identifier is refused", out["bad_name"] is None, str(out["bad_name"]))
        check("a file that is not a database lists no tables", out["not_a_db"] == [], str(out["not_a_db"]))
        check("and counts None", out["not_a_db_count"] is None, str(out["not_a_db_count"]))
        check("an absent database lists no tables and is not created", out["absent"] == [] and not (scratch / "absent.db").exists())

        after = hashlib.sha256(db.read_bytes()).hexdigest()
        siblings_after = sorted(p.name for p in scratch.iterdir())
        check("the database bytes are unchanged", before == after)
        check("no journal or wal file was created beside it", siblings_before == siblings_after, str(siblings_after))

    print(f"=== test_acceptance_sqlite_probe: {'PASS' if not FAILED else 'FAIL'} ({len(PASSED)} checks, {len(FAILED)} failed) ===")
    return 1 if FAILED else 0


if __name__ == "__main__":
    raise SystemExit(main())
