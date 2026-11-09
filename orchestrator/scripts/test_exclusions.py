"""test_exclusions.py — the durable exclusion manifest: removed files stay out of a re-ingest.

Runs the REAL ingest_corpus.py and ingest_blind target selection over synthetic PDFs, with a stub
store and fake embeddings. No live services and no organization documents.

PASS criteria:
  - The shipped example parses and lists nothing.
  - With no list configured nothing is excluded and the ingest says so, from any working directory.
  - A listed file is skipped wherever it sits and under any name, and is logged as excluded.
  - A path entry skips one location and keeps a byte-identical copy elsewhere.
  - A configured list that's missing, or any malformed list, stops the ingest.
"""
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import fitz  # noqa: E402

from training.rag.exclusions import (DEFAULT_MANIFEST, ExclusionManifestError, load_exclusions,  # noqa: E402
                                     parse_manifest, sha256_file, sha256_relpath)

PASS = True


def check(label, ok, detail=""):
    global PASS
    PASS = PASS and bool(ok)
    print(f"  [{'PASS' if ok else 'FAIL'}] {label}" + (f": {detail}" if detail else ""))


def make_pdf(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    doc = fitz.open()
    doc.new_page().insert_text((72, 72), text * 8, fontsize=9)
    doc.save(path)
    doc.close()


print("=== test_exclusions ===")

# 1. The shipped example: the format, and no deployment's data.
text = (ROOT / "config" / "ingest_exclusions.example.txt").read_text()
check("the shipped example parses", len(parse_manifest(text)) == 0)
check("the shipped example lists nothing", not [ln for ln in text.splitlines() if ln.strip() and not ln.startswith("#")])

# 1b. Where a list is looked for, and what its absence means.
with tempfile.TemporaryDirectory(prefix="alis-excl-default-") as d:
    d = Path(d)
    check("no list configured excludes nothing", len(load_exclusions({"_project_root": str(d)})) == 0)
    default = d / DEFAULT_MANIFEST
    default.parent.mkdir(parents=True)
    default.write_text(f"file {'a' * 64}\npath {'b' * 64}\n")
    check("the installed list is read", len(load_exclusions({"_project_root": str(d)})) == 2)
    default.write_text("not a hash line\n")
    try:
        load_exclusions({"_project_root": str(d)})
        check("a malformed installed list stops it", False)
    except ExclusionManifestError:
        check("a malformed installed list stops it", True)
    try:
        load_exclusions({"ingest_exclusions_file": str(d / "absent.txt")})
        check("a configured list that's missing stops it", False)
    except ExclusionManifestError:
        check("a configured list that's missing stops it", True)
r = subprocess.run([sys.executable, "-c", "from training.rag.exclusions import TREE_ROOT; print(TREE_ROOT)"],
                   cwd="/", env={**os.environ, "PYTHONPATH": str(ROOT)}, capture_output=True, text=True, timeout=60)
check("the default path doesn't depend on the working directory", r.stdout.strip() == str(ROOT), r.stderr[-200:])

# 2. Malformed manifests refuse.
try:
    parse_manifest("file some-client-name.pdf\n")
    check("malformed line refused", False)
except ExclusionManifestError:
    check("malformed line refused", True)

with tempfile.TemporaryDirectory(prefix="alis-excl-") as tmp:
    tmp = Path(tmp)
    src = tmp / "src"
    make_pdf(src / "Organization" / "keep.pdf", "Egress window schedule and sheet notes. ")
    make_pdf(src / "Organization" / "removed.pdf", "A document that was removed from the index. ")
    (src / "Organization" / "elsewhere").mkdir()
    (src / "Organization" / "elsewhere" / "renamed copy.pdf").write_bytes((src / "Organization" / "removed.pdf").read_bytes())
    make_pdf(src / "Organization" / "kept_copy.pdf", "A set that was filed twice, in two folders. ")
    (src / "Organization" / "dup_location.pdf").write_bytes((src / "Organization" / "kept_copy.pdf").read_bytes())

    manifest = tmp / "exclusions.txt"
    manifest.write_text(f"file {sha256_file(src / 'Organization' / 'removed.pdf')}\n"
                        f"path {sha256_relpath('Organization/dup_location.pdf')}\n")

    # A throwaway config beside the real one: the loader only reads config/config.<env>.yaml.
    env_name = f"excltest{os.getpid()}"
    cfg_path = ROOT / "config" / f"config.{env_name}.yaml"
    cfg_path.write_text(f'environment: {env_name}\nsource_root: "{src}"\n'
                        f'ingest_exclusions_file: "{manifest}"\nsecrets_path: "{tmp}/none.env"\n')
    env = {**os.environ, "ALIS_CONFIG": env_name, "PYTHONPATH": str(ROOT)}
    try:
        # 3. The real CLI, dry-run.
        r = subprocess.run([sys.executable, "scripts/ingest_corpus.py", "--full", "--dry-run", "--json"],
                           cwd=ROOT, env=env, capture_output=True, text=True, timeout=120)
        check("dry-run ingest exits 0", r.returncode == 0, r.stderr[-300:] if r.returncode else "")
        s = json.loads(r.stdout)
        ingested = set(s["files_ingested"])
        excluded = {e["relpath"]: e["matched"] for e in s["files_excluded"]}
        check("the listed file is skipped", "Organization/removed.pdf" in excluded)
        check("the same bytes under another name are skipped", "Organization/elsewhere/renamed copy.pdf" in excluded)
        check("a path entry skips that one location", excluded.get("Organization/dup_location.pdf") == "path")
        check("the byte-identical copy elsewhere is kept", "Organization/kept_copy.pdf" in ingested)
        check("an unlisted file is ingested", "Organization/keep.pdf" in ingested)
        check("nothing listed reached the store", not (ingested & set(excluded)))
        check("each exclusion is logged", r.stderr.count("excluded (") == 3, r.stderr.strip()[:200])

        # 4. Blind ingest shares the same gate.
        code = ("import sys,types;sys.argv=['x'];import scripts.ingest_blind as b;from config.loader import load_config;"
                "from pathlib import Path;cfg=load_config();"
                "a=types.SimpleNamespace(project=None,include_junk=False);"
                "t,j,e=b.select_targets(Path(cfg['source_root']),cfg,a,{'pdfs':{}});"
                "print(sorted(r for _,r in t));print(sorted(x['relpath'] for x in e))")
        r = subprocess.run([sys.executable, "-c", code], cwd=ROOT, env=env, capture_output=True, text=True, timeout=120)
        lines = r.stdout.strip().splitlines()
        check("blind ingest selection skips the same files",
              r.returncode == 0 and "removed.pdf" not in lines[0] and "dup_location" not in lines[0]
              and "kept_copy" in lines[0], (r.stderr or r.stdout)[-300:])

        # 5. Junk paths are skipped by default, and a real whole-root run needs confirming.
        make_pdf(src / "Org" / "AppData" / "cache.pdf", "An application cache file with enough words. ")
        r = subprocess.run([sys.executable, "scripts/ingest_corpus.py", "--full", "--dry-run", "--json"],
                           cwd=ROOT, env=env, capture_output=True, text=True, timeout=120)
        s = json.loads(r.stdout)
        check("application data is skipped by default", "Org/AppData/cache.pdf" not in s["files_ingested"] and s["pdfs_junk"] == 1)
        r = subprocess.run([sys.executable, "scripts/ingest_corpus.py", "--full"],
                           cwd=ROOT, env=env, capture_output=True, text=True, timeout=120)
        check("a real --full refuses without --reviewed", r.returncode == 2 and "--reviewed" in r.stderr, r.stderr[:160])
        r = subprocess.run([sys.executable, "scripts/ingest_blind.py", "--full"],
                           cwd=ROOT, env=env, capture_output=True, text=True, timeout=120)
        check("a whole-root OCR --full refuses without --reviewed", r.returncode == 2 and "--reviewed" in r.stderr, r.stderr[:160])

        # 6. Fail-closed.
        manifest.unlink()
        r = subprocess.run([sys.executable, "scripts/ingest_corpus.py", "--full", "--dry-run", "--json"],
                           cwd=ROOT, env=env, capture_output=True, text=True, timeout=120)
        check("a missing manifest stops the ingest", r.returncode != 0 and "manifest not found" in r.stderr)
    finally:
        cfg_path.unlink(missing_ok=True)

print(f"\n=== test_exclusions: {'PASS' if PASS else 'FAIL'} ===")
sys.exit(0 if PASS else 1)
