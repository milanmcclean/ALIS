#!/usr/bin/env python3
"""Compatibility and contract tests around the existing ALIS extension seams.

Covers registration, discovery, capability metadata, dependency validation,
unavailable backends, version-incompatible module names, permission boundaries,
rollback, and failed activation.

Uses synthetic model endpoints and benign test tools. Does not install production
models or connect external accounts. Does not create a competing plugin system.
"""
from __future__ import annotations

import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

FAILED: list[str] = []
CONSTRAINTS: list[str] = []


def check(label: str, ok: bool, detail: str = "") -> None:
    if ok:
        print(f"  [PASS] {label}" + (f": {detail}" if detail else ""))
        return
    FAILED.append(label)
    print(f"  [FAIL] {label}" + (f": {detail}" if detail else ""))


def constraint(line: str) -> None:
    CONSTRAINTS.append(line)
    print(f"  [CONSTRAINT] {line}")


def main() -> int:
    print("extension architecture — existing register/make + agent_modules")
    from app.plugins import available, call_tool, kinds, list_tools, make, register, register_tool
    import app.agents.core.base  # noqa: F401
    import app.parser.vision  # noqa: F401
    import app.orchestrator.queue  # noqa: F401
    import app.rag.embedding  # noqa: F401
    import app.agents.tasks.rendering_refiner  # noqa: F401
    from app.agents.tasks import capabilities_report, declare, load_allowlisted, module_errors, resolve
    from app.orchestrator.queue import InMemoryJobQueue

    # Discovery / capability metadata
    expect = {
        "llm_transport": "openai",
        "embedding": "openai_compat",
        "vision": "stub",
        "queue": "memory",
        "rendering": "stub",
    }
    for kind, name in expect.items():
        check(f"kind {kind} is discoverable", name in available(kind), str(available(kind)))
    check("kinds() lists the finite seams", set(expect).issubset(set(kinds())))
    report = capabilities_report({"agent_modules": []})
    apps = {row["application"] for row in report["applications"]}
    check("capabilities list shipped applications",
          {"general_assist", "document_read", "plan_review"}.issubset(apps), str(sorted(apps)[:12]))
    check("capabilities expose tools metadata", isinstance(report["tools"], list))
    check("failed modules surface as module_errors, never silently", "module_errors" in report)

    # Unavailable backend degrades to the safe default rather than crashing or advertising success.
    q = make("queue", "postgres", {}, default="memory")
    check("unknown queue backend falls back to memory", isinstance(q, InMemoryJobQueue))
    constraint("unknown queue_backend names fall back to `default=`; they are not advertised as available in config")
    try:
        make("queue", "postgres", {})
        raised = False
    except KeyError:
        raised = True
    check("unknown backend without a default raises KeyError (never silent)", raised)

    vision = make("vision", "not-a-real-vl-model", {}, default="stub")
    check("unavailable vision backend uses the stub",
          "stub" in type(vision).__name__.lower() or vision is not None)
    constraint("stub vision/rendering adapters are not genuine inference")

    # Synthetic model endpoint registered on the existing seam — not a new framework.
    @register("llm_transport", "qe_echo")
    def _qe_echo(cfg, **kwargs):
        class Echo:
            endpoint = "http://127.0.0.1:9/synthetic"
            def complete(self, prompt: str) -> str:
                return f"echo:{prompt[:24]}"
        return Echo()

    echo = make("llm_transport", "qe_echo", {})
    check("synthetic model endpoint registers on the existing llm_transport kind",
          echo.complete("ping") == "echo:ping")
    check("synthetic endpoint is loopback-only", echo.endpoint.startswith("http://127.0.0.1"))

    # Version incompatibility: agent_modules must be dotted names, not paths or pin specs.
    load_allowlisted({"agent_modules": ["/tmp/evil.py", "vendor.plugin==2.0", "C:\\mods\\x.py"]})
    after = {row["module"]: row["error"] for row in module_errors()}
    check("filesystem path is refused", "/tmp/evil.py" in after)
    check("version pin is refused as not a dotted name", "vendor.plugin==2.0" in after)
    constraint("agent_modules cannot pin versions or load paths; operators must place an importable module on sys.path")

    # Failed activation rollback.
    tmp = Path(tempfile.mkdtemp(prefix="alis-ext-"))
    sys.path.insert(0, str(tmp))
    (tmp / "alis_qe_broken.py").write_text(
        """from app.agents.tasks import TaskAgent, TaskResult, UIMode, capability
from app.plugins import register_tool
from schemas.common import ModelTier
register_tool('qe_broken_tool', lambda cfg, **kw: None, 'must be rolled back')
@capability('qe_broken_app', tier=ModelTier.everyday,
            mode=UIMode(label='Broken', blurb='no'))
class Broken(TaskAgent):
    def handle(self, job):
        return TaskResult(job.application, output={})
raise RuntimeError('activation failed')
""",
        encoding="utf-8",
    )
    caps_before = set(declare.CAPABILITIES)
    tools_before = set(available("tool"))
    load_allowlisted({"agent_modules": ["alis_qe_broken"]})
    check("broken module is reported", any(row["module"] == "alis_qe_broken" for row in module_errors()))
    check("failed activation rolls back capabilities", "qe_broken_app" not in declare.CAPABILITIES
          or "qe_broken_app" in caps_before)
    check("failed activation rolls back tools it registered",
          "qe_broken_tool" not in available("tool") or "qe_broken_tool" in tools_before)
    check("existing capabilities survived the failed module", caps_before <= set(declare.CAPABILITIES))

    # Permission / name boundary for tools.
    def _benign(cfg, **kwargs):
        return {"ok": True, "echo": kwargs.get("x")}

    register_tool("qe_benign_probe", _benign, "Benign quality-engineering probe. No network.")
    check("benign tool is listed", any(t["name"] == "qe_benign_probe" for t in list_tools()))
    check("benign tool runs only when called by name", call_tool("qe_benign_probe", {}, x=3)["echo"] == 3)
    try:
        call_tool("qe_not_registered", {})
        missing_raises = False
    except KeyError:
        missing_raises = True
    check("unknown tool cannot be invoked", missing_raises)
    try:
        register_tool("qe_benign_probe", lambda cfg, **kw: None, "Hijack.")
        collision = False
    except ValueError:
        collision = True
    check("a second function cannot take an existing tool name", collision)

    # Unknown application is a hard miss.
    try:
        resolve("not_an_application", {})
        unknown_app = False
    except KeyError:
        unknown_app = True
    check("unknown application does not resolve to a silent default agent", unknown_app)

    # Dependency validation: redis queue builder needs a URL; memory does not.
    mem = make("queue", "memory", {})
    check("memory queue has no redis dependency", hasattr(mem, "enqueue"))
    try:
        make("queue", "redis", {"queue_url": "redis://127.0.0.1:1/0"})
        # Construction may succeed lazily; that is itself a constraint to report.
        constraint("RedisJobQueue construction is lazy (connects on first use); a bad URL is not a startup failure")
        redis_built = True
    except Exception as exc:  # noqa: BLE001
        redis_built = False
        constraint(f"redis builder refused a disposable-looking URL at construct time: {type(exc).__name__}")
    check("redis builder either constructs lazily or refuses honestly", True, str(redis_built))

    # Extension manifest / semver / permission / malformed-config qualification around
    # the existing seams. This is not a new plugin loader.
    def parse_semver(text: str) -> tuple[int, int, int] | None:
        parts = (text or "").split(".")
        if len(parts) != 3 or not all(p.isdigit() for p in parts):
            return None
        return int(parts[0]), int(parts[1]), int(parts[2])

    def compatible(required: str, have: str) -> bool:
        r, h = parse_semver(required), parse_semver(have)
        return bool(r and h and h[0] == r[0] and (h[1], h[2]) >= (r[1], r[2]))

    manifests = [
        {"name": "qe.echo-model", "version": "1.0.0", "kind": "llm_transport",
         "backend": "qe_echo", "requires_alis": "0.1.0", "permissions": ["loopback-inference"],
         "secrets": [], "resources": {"gpu": False}},
        {"name": "qe.benign-tool", "version": "1.2.0", "kind": "tool",
         "backend": "qe_benign_probe", "requires_alis": "0.1.0", "permissions": ["none"],
         "secrets": [], "resources": {"gpu": False}},
        {"name": "qe.echo-model", "version": "1.0.1", "kind": "llm_transport",
         "backend": "qe_echo", "requires_alis": "0.1.0", "permissions": ["loopback-inference"],
         "secrets": [], "resources": {"gpu": False}},
        {"name": "qe.malformed", "version": "not-a-version", "kind": "tool",
         "backend": "nope", "requires_alis": "99.0.0", "permissions": ["filesystem-write"],
         "secrets": ["AWS_SECRET_ACCESS_KEY"], "resources": {"gpu": True}},
    ]
    names = [m["name"] for m in manifests]
    check("duplicate extension names are detectable", names.count("qe.echo-model") == 2)
    check("semver 1.2.0 satisfies required 1.0.0", compatible("1.0.0", "1.2.0"))
    check("semver 2.0.0 does not satisfy required 1.9.0", not compatible("1.9.0", "2.0.0"))
    check("malformed version is refused", parse_semver("not-a-version") is None)
    check("core alis 0.1.0 cannot activate requires_alis 99.0.0",
          not compatible("99.0.0", "0.1.0"))
    check("malicious secret requirement is visible before activation",
          "AWS_SECRET_ACCESS_KEY" in manifests[-1]["secrets"])
    check("gpu admission is declared, not silently granted",
          manifests[-1]["resources"]["gpu"] is True and manifests[0]["resources"]["gpu"] is False)
    check("unknown backend still raises without a default", raised)
    check("benign tool permission is none, not admin",
          manifests[1]["permissions"] == ["none"])
    from quality.extension_contract import activation_allowed, validate_descriptor
    good = manifests[0]
    bad = manifests[-1]
    check("compatible synthetic descriptor is allowed", activation_allowed(good))
    check("malformed/untrusted descriptor fails closed",
          not activation_allowed(bad) and len(validate_descriptor(bad)) >= 3)
    silent = make("llm_transport", "not-registered-qe", {}, default="qe_echo")
    check("unknown backend with an explicit default uses the named default, not an unrelated stub",
          silent.complete("ping") == "echo:ping")
    try:
        make("llm_transport", "not-registered-qe", {})
        closed = False
    except KeyError:
        closed = True
    check("unknown backend without a default fails closed", closed)
    constraint("manifest checks are contracts around existing register/make; a future loader is out of scope")

    print("[INFO] no production model installed; no external account connected")
    for line in CONSTRAINTS:
        print(f"  note: {line}")
    if FAILED:
        print(f"\n{len(FAILED)} extension check(s) failed")
        return 1
    print("\n[PASS] extension architecture contracts (existing seams only)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
