#!/usr/bin/env python3
"""Execution lifecycle under real process crashes, restarts, stalls, and concurrency.

Each orchestrator is a separate interpreter running the real app.server.main: the real
lifespan (heartbeat, shared claim recovery, targeted reconciler), submit_job, the job
executor, _run_background, authorize_claimed_job, Orchestrator.run_job, and RedisJobQueue,
against a disposable password-protected Redis. Only the task agent is a stub (no model).

* A crash is SIGKILL. A restart is a fresh interpreter.
* A Redis stall is a real server-side CLIENT PAUSE ALL, so TTLs expire by wall clock.
* A frozen worker is SIGSTOP/SIGCONT.
* An outage is a connection error raised at the client boundary.

Every scenario runs in its own Redis database seeded with historical entries in both lanes
(a queued interactive job, a queued heavy job, a terminal job left in a lane, a fairness
streak) and with upload/ingest lane entries. Every scenario checks that those are unchanged,
that no job executed more than once, that every job reaches a truthful terminal state
within a bound, and that no targeted bookkeeping is left behind.
"""
from __future__ import annotations

import argparse
import json
import os
import signal
import subprocess
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HERE = Path(__file__).resolve()

TERMINAL = ("completed", "needs_review", "failed")
LISTS = ("alis:jobs:interactive", "alis:jobs:heavy", "alis:jobs:active:interactive", "alis:jobs:active:heavy")
INGEST = ("alis:jobs:ingest", "alis:jobs:ingest:active")


# ============================================================================ role process
def role_main(argv: list[str]) -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", required=True)
    ap.add_argument("--config", required=True)
    ap.add_argument("--steps", required=True)
    ap.add_argument("--runner", action="store_true")
    args = ap.parse_args(argv)
    if "@" not in args.url:
        raise SystemExit("role refuses a Redis URL without the disposable instance's password")
    t0 = time.monotonic()
    os.chdir(ROOT)
    sys.path.insert(0, str(ROOT))
    sys.path.insert(0, str(HERE.parent))
    os.environ["ALIS_CONFIG_PATH"] = args.config
    os.environ["ALIS_IGNORE_DEPLOY_OVERLAY"] = "1"
    os.environ["ALIS_ORCH_TOKEN"] = "lifecycle-test-token-0123456789abcdef"
    if args.runner:
        # The runner starts only when requested and acknowledged (app/orchestrator/runner_policy.py).
        os.environ["ALIS_QUEUE_RUNNER_ENABLED"] = "1"
        os.environ["ALIS_QUEUE_RUNNER_ACK"] = "reviewed"
    else:
        os.environ.pop("ALIS_QUEUE_RUNNER_ENABLED", None)
        os.environ.pop("ALIS_QUEUE_RUNNER_ACK", None)

    import asyncio
    import redis as redislib

    direct = redislib.from_url(args.url, decode_responses=True)

    def ev(msg: str) -> None:
        print(f"EV|{time.monotonic() - t0:6.2f}|{msg}", flush=True)

    import app.server.main as server
    from app.agents.tasks.base import TaskResult
    from quality.jobs import make_job
    from schemas.common import ModelTier
    from schemas.jobs import JobStatus

    queue = server._orch.queue

    class StubAgent:
        name = "lifecycle-stub"
        uses_model = False

        def handle(self, job):
            direct.incr(f"qe:exec:{job.job_id}")
            mode = (job.input.instruction or "").split()[-1]
            if mode == "block":
                while True:
                    time.sleep(1)
            if mode == "explode":
                raise RuntimeError("stub agent failure")
            if mode.startswith("slow:"):
                time.sleep(float(mode.split(":")[1]))
            return TaskResult(application=str(job.application), output={"ok": job.job_id},
                              requires_human_review=False, provenance_summary="lifecycle stub")

    server._orch.resolve = lambda *a, **k: StubAgent()
    # Ingest entries are seeded as a preservation canary; the upload consumer stays off here.
    server._upload_worker.start = lambda: None

    class Faults:
        outage_until = 0.0
        hooks: list = []

    class FaultyClient:
        def __init__(self, real):
            object.__setattr__(self, "_real", real)

        def __getattr__(self, name):
            attr = getattr(self._real, name)
            if not callable(attr):
                return attr

            def call(*a, **k):
                if time.monotonic() < Faults.outage_until:
                    raise redislib.ConnectionError(f"injected outage ({name})")
                if name == "eval":
                    for hook in list(Faults.hooks):
                        out = hook(a, k, attr)
                        if out is not None:
                            return out
                return attr(*a, **k)
            return call

    queue._r()
    queue._client = FaultyClient(queue._client)
    real_authorize = server.authorize_claimed_job
    authorize_hooks: dict[str, tuple] = {}

    def authorize(job, cfg_, *, via):
        hook = authorize_hooks.get(job.job_id)
        if hook:
            kind, value = hook
            if kind == "delay":
                time.sleep(value)
            elif kind == "pause":
                direct.execute_command("CLIENT", "PAUSE", str(int(value)), "ALL")
                time.sleep(value / 1000.0 + 0.05)
                ev(f"redis paused {value} ms between claim and fence for {job.job_id}")
        return real_authorize(job, cfg_, via=via)
    server.authorize_claimed_job = authorize

    loop = asyncio.new_event_loop()
    cm = None
    for step in json.loads(args.steps):
        op = step["op"]
        if op == "lifespan":
            cm = server._lifespan(server.app)
            loop.run_until_complete(cm.__aenter__())
            ev("lifespan entered")
        elif op == "submit":
            tier = ModelTier.heavy if step.get("tier") == "heavy" else ModelTier.everyday
            job = make_job(step["id"], instruction=f"lifecycle {step.get('mode', 'quick')}", tier=tier)
            try:
                ev(f"submit {step['id']} -> {server.submit_job(job)}")
            except Exception as exc:  # noqa: BLE001 — recorded for the controller
                ev(f"submit {step['id']} -> {type(exc).__name__}:{getattr(exc, 'status_code', '')}")
        elif op == "sleep":
            time.sleep(step["s"])
        elif op == "wait_exec":
            end = time.monotonic() + step.get("timeout", 20)
            while time.monotonic() < end and int(direct.get(f"qe:exec:{step['id']}") or 0) < 1:
                time.sleep(0.02)
            time.sleep(step.get("after", 0.3))
            ev(f"EXECUTING {step['id']}")
        elif op == "delay_authorize":
            authorize_hooks[step["id"]] = ("delay", step["s"])
        elif op == "pause_before_fence":
            authorize_hooks[step["id"]] = ("pause", step["ms"])
        elif op == "pause_redis":
            direct.execute_command("CLIENT", "PAUSE", str(int(step["ms"])), "ALL")
            ev(f"redis paused {step['ms']} ms")
        elif op == "outage":
            Faults.outage_until = time.monotonic() + step["s"]
            ev(f"client outage {step['s']} s")
        elif op == "outage_after_enqueue":
            real_accept = server._orch.accept
            target, seconds = step["id"], step["s"]

            def accept(job, _real=real_accept, _t=target, _s=seconds):
                created = _real(job)
                if job.job_id == _t:
                    Faults.outage_until = time.monotonic() + _s
                return created
            server._orch.accept = accept
        elif op == "cancel":
            ev(f"cancel {step['id']} -> {server.cancel_job(step['id']).get('state')}")
        elif op == "cancel_before_resolve":
            fired = {"done": False}
            jid = step["id"]

            def hook(a, k, real, _jid=jid, _fired=fired):
                if not _fired["done"] and "redis.call('HDEL', KEYS[7], ARGV[1])" in a[0] and _jid in a:
                    _fired["done"] = True
                    ev(f"forced cancel before resolve -> {server._orch.request_cancel(_jid).get('state')}")
                return None
            Faults.hooks.append(hook)
        elif op == "complete_lost_reply":
            fired = {"n": 0}
            jid = step["id"]

            def hook(a, k, real, _jid=jid, _fired=fired):
                if _fired["n"] == 0 and "'EX', ARGV[5])" in a[0] and _jid in a:
                    _fired["n"] += 1
                    real(*a, **k)
                    raise redislib.ConnectionError("injected lost completion reply")
                return None
            Faults.hooks.append(hook)
        elif op == "terminal_update_blip":
            real_update = queue.update
            jid = step["id"]
            count = {"n": 0}

            def update(job, _real=real_update, _jid=jid, _count=count):
                if job.job_id == _jid and job.status == JobStatus.failed and _count["n"] < 2:
                    _count["n"] += 1
                    raise redislib.ConnectionError("injected blip persisting the failure")
                return _real(job)
            queue.update = update
        elif op == "shutdown":
            loop.run_until_complete(cm.__aexit__(None, None, None))
            ev("lifespan exited")
        elif op == "hold":
            ev("HOLDING")
            time.sleep(3600)
        elif op == "done":
            break
    ev("ROLE-DONE")
    sys.stdout.flush()
    os._exit(0)


# ============================================================================ controller
FAILED: list[str] = []
LOCK = threading.Lock()


def check(scenario: str, label: str, ok: bool, detail: str = "") -> None:
    with LOCK:
        line = f"  [{'PASS' if ok else 'FAIL'}] {scenario}: {label}" + (f" ({detail})" if detail else "")
        print(line, flush=True)
        if not ok:
            FAILED.append(f"{scenario}: {label}")


class Harness:
    def __init__(self, base_url: str, workdir: Path):
        import redis as redislib
        import yaml
        self.redislib = redislib
        self.base_url = base_url.rsplit("/", 1)[0]
        self.workdir = workdir
        base = yaml.safe_load((ROOT / "config/config.local.yaml").read_text())
        self.base_cfg = base

    def url(self, db: int) -> str:
        return f"{self.base_url}/{db}"

    def client(self, db: int):
        return self.redislib.from_url(self.url(db), decode_responses=True, socket_timeout=60)

    def config(self, db: int, runner: bool = False) -> str:
        import yaml
        cfg = dict(self.base_cfg)
        cfg.update(queue_backend="redis", queue_url=self.url(db), queue_runner_enabled=runner,
                   queue_runner_ack="reviewed" if runner else "", queue_runner_poll_s=0.5)
        # Unique per Redis server and database: scenarios with private servers share a DB number.
        port = self.base_url.rsplit(":", 1)[-1]
        path = self.workdir / f"config-{port}-{db}-{'runner' if runner else 'targeted'}.yaml"
        path.write_text(yaml.safe_dump(cfg))
        return str(path)


class Proc:
    def __init__(self, h: Harness, scenario: str, db: int, steps: list, runner: bool = False):
        self.scenario = scenario
        self.lines: list[str] = []
        cmd = [sys.executable, "-I", "-u", str(HERE), "--role", "--url", h.url(db),
               "--config", h.config(db, runner), "--steps", json.dumps(steps)]
        if runner:
            cmd.append("--runner")
        self.p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        self.t = threading.Thread(target=self._pump, daemon=True)
        self.t.start()

    def _pump(self) -> None:
        for line in self.p.stdout:
            line = line.rstrip()
            self.lines.append(line)
            if os.environ.get("ALIS_LIFECYCLE_VERBOSE") == "1":
                print(f"    {self.scenario}| {line}", flush=True)

    def events(self) -> list[str]:
        return [x.split("|", 2)[2] for x in self.lines if x.startswith("EV|")]

    def wait_for(self, token: str, timeout: float) -> bool:
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            if any(token in x for x in self.events()):
                return True
            if self.p.poll() is not None:
                return any(token in x for x in self.events())
            time.sleep(0.05)
        return False

    def kill(self) -> None:
        if self.p.poll() is None:
            self.p.kill()
        self.p.wait(10)

    def join(self, timeout: float = 120) -> None:
        try:
            self.p.wait(timeout)
        except subprocess.TimeoutExpired:
            self.p.kill()
            self.p.wait(10)
        self.t.join(5)
        if not any("ROLE-DONE" in x for x in self.lines):
            tail = "\n".join(self.lines[-25:])
            check(self.scenario, "role process finished cleanly", False, tail[-1500:])

    def stop(self) -> None:
        os.kill(self.p.pid, signal.SIGSTOP)

    def cont(self) -> None:
        os.kill(self.p.pid, signal.SIGCONT)


def seed(r, scenario: str) -> dict:
    sys.path.insert(0, str(ROOT))
    sys.path.insert(0, str(HERE.parent))
    from app.orchestrator.queue import submission_fingerprint
    from quality.jobs import make_job
    from schemas.common import ModelTier
    from schemas.jobs import JobStatus
    r.flushdb()
    rows = [("hist-i", ModelTier.everyday, JobStatus.queued, LISTS[0]),
            ("hist-h", ModelTier.heavy, JobStatus.queued, LISTS[1]),
            ("hist-done", ModelTier.everyday, JobStatus.completed, LISTS[0])]
    for jid, tier, status, lane in rows:
        job = make_job(jid, tier=tier, instruction="lifecycle quick")
        job.input.parameters["alis_provenance"] = {"via": "POST /jobs", "at": "2026-11-07T00:00:00+00:00"}
        job.status = status
        r.set(f"alis:job:{jid}", job.model_dump_json())
        r.set(f"alis:job:{jid}:fingerprint", submission_fingerprint(job))
        r.rpush(lane, jid)
    r.set("alis:queue:interactive_streak", "3")
    r.rpush(INGEST[0], "ingest-canary-1", "ingest-canary-2")
    r.rpush(INGEST[1], "ingest-canary-active")
    return snapshot(r)


def snapshot(r) -> dict:
    return {
        "lists": {k: [x for x in r.lrange(k, 0, -1) if x.startswith("hist-")] for k in LISTS},
        "ingest": {k: r.lrange(k, 0, -1) for k in INGEST},
        "records": {k: r.get(f"alis:job:{k}") for k in ("hist-i", "hist-h", "hist-done")},
        "streak": r.get("alis:queue:interactive_streak"),
    }


def rec(r, jid: str) -> dict:
    raw = r.get(f"alis:job:{jid}")
    return json.loads(raw) if raw else {}


def failure_code(r, jid: str):
    return (rec(r, jid).get("failure") or {}).get("code")


def execs(r, jid: str) -> int:
    return int(r.get(f"qe:exec:{jid}") or 0)


def leftover(r, jid: str) -> list[str]:
    out = [k.split("alis:jobs:")[1] for k in LISTS if r.lpos(k, jid) is not None]
    if r.hexists("alis:queue:http:owner", jid) or r.hexists("alis:queue:http:phase", jid):
        out.append("registry")
    if r.exists(f"alis:queue:execution:{jid}") or r.exists(f"alis:queue:claim:{jid}"):
        out.append("fence")
    return out


def wait_resolved(r, jid: str, timeout: float) -> dict:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        state = rec(r, jid)
        if state.get("status") in TERMINAL and not leftover(r, jid):
            return state
        time.sleep(0.1)
    return rec(r, jid)


def watch_transitions(r, jid: str, seconds: float) -> list:
    seen: list = []
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        state = rec(r, jid)
        item = (state.get("status"), (state.get("failure") or {}).get("code"))
        if state and (not seen or seen[-1] != item):
            seen.append(item)
        time.sleep(0.01)
    return seen


def monotone_terminal(seen: list) -> bool:
    """Once a terminal state is persisted, it must never change."""
    for i, (status, _) in enumerate(seen):
        if status in TERMINAL:
            return all(x == seen[i] for x in seen[i:])
    return True


def crash_with_executing(h: Harness, name: str, db: int, jid: str) -> None:
    p = Proc(h, name, db, [{"op": "lifespan"}, {"op": "sleep", "s": 0.5},
                           {"op": "submit", "id": jid, "mode": "block"},
                           {"op": "wait_exec", "id": jid}, {"op": "hold"}])
    check(name, f"{jid} started executing before the crash", p.wait_for(f"EXECUTING {jid}", 30))
    p.kill()


# ---------------------------------------------------------------------------- scenarios
def s_clean_start(h, name, db, r):
    """Clean startup with immediate submissions, then a graceful shutdown with a backlog."""
    for n in range(3):
        ids = [f"cs{n}-{i}" for i in range(4)]
        Proc(h, name, db, [{"op": "lifespan"}] + [{"op": "submit", "id": j} for j in ids]
             + [{"op": "sleep", "s": 3}, {"op": "done"}]).join()
        for j in ids:
            state = wait_resolved(r, j, 10)
            check(name, f"{j} submitted immediately after startup completes once",
                  state.get("status") == "completed" and execs(r, j) == 1, f"{state.get('status')} exec={execs(r, j)}")
    backlog = [f"bk-{i}" for i in range(6)]
    steps = [{"op": "lifespan"}] + [{"op": "submit", "id": j, "mode": "slow:2"} for j in backlog[:4]] \
        + [{"op": "submit", "id": j} for j in backlog[4:]] + [{"op": "sleep", "s": 0.5},
                                                              {"op": "shutdown"}, {"op": "sleep", "s": 6}]
    Proc(h, name, db, steps + [{"op": "done"}]).join()
    for j in backlog[:4]:
        state = wait_resolved(r, j, 10)
        check(name, f"{j} already running at shutdown finishes", state.get("status") == "completed")
    for j in backlog[4:]:
        state = wait_resolved(r, j, 10)
        check(name, f"{j} not started before shutdown is reported as not run",
              failure_code(r, j) == "interrupted_before_start" and execs(r, j) == 0, str(state.get("failure")))


def s_unclean_restart_traffic(h, name, db, r):
    """Unclean restart, concurrent new submissions, multiple during recovery, mixed lanes."""
    crash_with_executing(h, name, db, "old")
    time.sleep(2.5)
    new = ["t1", "t2", "t3", "w1", "hv1", "hv2", "w2"]
    steps = [{"op": "lifespan"},
             {"op": "submit", "id": "t1", "mode": "slow:5"}, {"op": "submit", "id": "t2", "mode": "slow:5"},
             {"op": "submit", "id": "t3", "mode": "slow:5"}, {"op": "submit", "id": "w1"},
             {"op": "submit", "id": "hv1", "tier": "heavy"}, {"op": "submit", "id": "hv2", "tier": "heavy"},
             {"op": "sleep", "s": 6}, {"op": "delay_authorize", "id": "w2", "s": 1.2},
             {"op": "submit", "id": "w2", "mode": "slow:2"}, {"op": "sleep", "s": 22}, {"op": "done"}]
    p = Proc(h, name, db, steps)
    p.wait_for("submit w2", 30)
    seen = watch_transitions(r, "w2", 5)
    p.join()
    check(name, "a job held between claim and fence by recovery-time traffic never flips through failed",
          monotone_terminal(seen) and ("failed", "interrupted_by_restart") not in seen, str(seen))
    for j in new:
        state = wait_resolved(r, j, 10)
        check(name, f"new submission {j} during recovery completes once",
              state.get("status") == "completed" and execs(r, j) == 1, f"{state.get('status')} exec={execs(r, j)}")
    state = wait_resolved(r, "old", 5)
    check(name, "the crashed process's executing job is resolved as interrupted",
          failure_code(r, "old") == "interrupted_by_restart" and execs(r, "old") == 1, str(state.get("failure")))


def s_orphan_after_race(h, name, db, r):
    """Kill a process mid-execution of a job accepted during recovery; restart again."""
    crash_with_executing(h, name, db, "old")
    time.sleep(2.5)
    p = Proc(h, name, db, [{"op": "lifespan"}, {"op": "delay_authorize", "id": "w3", "s": 1.2},
                           {"op": "submit", "id": "w3", "mode": "block"},
                           {"op": "wait_exec", "id": "w3"}, {"op": "hold"}])
    check(name, "w3 starts executing in the restarted process", p.wait_for("EXECUTING w3", 30))
    check(name, "w3 is still owned while executing", "registry" in leftover(r, "w3"), str(leftover(r, "w3")))
    p.kill()
    time.sleep(20)
    Proc(h, name, db, [{"op": "lifespan"}, {"op": "sleep", "s": 4}, {"op": "done"}]).join()
    for jid in ("old", "w3"):
        state = wait_resolved(r, jid, 5)
        check(name, f"{jid} is resolved after the second crash, never stranded",
              failure_code(r, jid) == "interrupted_by_restart" and execs(r, jid) == 1, str(state.get("status")))


def s_restart_after_fence(h, name, db, r):
    """Process killed during execution; restart after the fence; plus an already-persisted result."""
    crash_with_executing(h, name, db, "old")
    # A second dead-owner job whose result was persisted by an older code path but whose
    # record never became terminal: recovery must finalize it, never fail it.
    from_old = {"output": {"ok": True}, "requires_human_review": False, "provenance_summary": "persisted earlier"}
    owner = r.hget("alis:queue:http:owner", "old")
    sys.path.insert(0, str(ROOT))
    from quality.jobs import make_job
    from schemas.jobs import JobStatus
    job = make_job("persisted", instruction="lifecycle quick")
    job.input.parameters["alis_provenance"] = {"via": "POST /jobs", "dispatch": "http-targeted-v1"}
    job.status = JobStatus.running
    r.set("alis:job:persisted", job.model_dump_json())
    r.set("alis:result:persisted", json.dumps(from_old), ex=600)
    r.hset("alis:queue:http:owner", "persisted", owner)
    r.hset("alis:queue:http:phase", "persisted", "executing")
    r.rpush("alis:jobs:active:interactive", "persisted")
    time.sleep(16)
    started = time.monotonic()
    Proc(h, name, db, [{"op": "lifespan"}, {"op": "sleep", "s": 3}, {"op": "done"}]).join()
    state = wait_resolved(r, "old", 5)
    check(name, "an executing job killed with its process is resolved promptly after restart",
          failure_code(r, "old") == "interrupted_by_restart" and time.monotonic() - started < 15,
          str(state.get("failure")))
    state = wait_resolved(r, "persisted", 5)
    check(name, "recovery finalizes a job whose result was already persisted",
          state.get("status") == "completed" and state.get("failure") is None and
          r.get("alis:result:persisted") is not None, str(state.get("status")))


def s_restart_within_fence(h, name, db, r):
    crash_with_executing(h, name, db, "old")
    killed = time.monotonic()
    time.sleep(2.5)
    p = Proc(h, name, db, [{"op": "lifespan"}, {"op": "sleep", "s": 22}, {"op": "done"}])
    time.sleep(3)
    check(name, "a job whose dead owner's heartbeat and fence are live is not resolved",
          rec(r, "old").get("status") == "running")
    # Between heartbeat expiry (10 s) and fence expiry (15 s) the fence alone must hold.
    time.sleep(max(0.0, killed + 12.5 - time.monotonic()))
    check(name, "after the owner's heartbeat expired, its live execution fence still prevents resolution",
          rec(r, "old").get("status") == "running" and not r.exists(f"alis:queue:process:{r.hget('alis:queue:http:owner', 'old')}"),
          str(rec(r, "old").get("status")))
    p.join()
    state = wait_resolved(r, "old", 5)
    check(name, "it is resolved once the fence and heartbeat expire",
          failure_code(r, "old") == "interrupted_by_restart", str(state.get("failure")))


def s_lease_stall(h, name, db, r):
    steps = [{"op": "lifespan"}, {"op": "sleep", "s": 0.5}, {"op": "submit", "id": "long", "mode": "slow:6"},
             {"op": "wait_exec", "id": "long"}, {"op": "pause_before_fence", "id": "second", "ms": 2500},
             {"op": "submit", "id": "second"}, {"op": "sleep", "s": 12}, {"op": "done"}]
    Proc(h, name, db, steps).join()
    for jid in ("long", "second"):
        state = wait_resolved(r, jid, 5)
        check(name, f"{jid} completes once despite the consumer lease expiring before its fence",
              state.get("status") == "completed" and execs(r, jid) == 1, f"{state.get('status')} {state.get('failure')}")


def s_fence_stall(h, name, db, r):
    steps = [{"op": "lifespan"}, {"op": "sleep", "s": 0.5}, {"op": "submit", "id": "stalled", "mode": "slow:3"},
             {"op": "wait_exec", "id": "stalled", "after": 0.2}, {"op": "pause_redis", "ms": 16500},
             {"op": "sleep", "s": 22}, {"op": "done"}]
    Proc(h, name, db, steps).join()
    state = wait_resolved(r, "stalled", 5)
    check(name, "a single owner still completes after its fence lapsed in a long Redis stall",
          state.get("status") == "completed" and execs(r, "stalled") == 1 and
          r.get("alis:result:stalled") is not None, f"{state.get('status')} {state.get('failure')}")


def s_stale_worker(h, name, db, r):
    p1 = Proc(h, name, db, [{"op": "lifespan"}, {"op": "sleep", "s": 0.5},
                            {"op": "submit", "id": "frozen", "mode": "slow:4"},
                            {"op": "wait_exec", "id": "frozen", "after": 0.2}, {"op": "sleep", "s": 40},
                            {"op": "done"}])
    check(name, "the first process starts the job", p1.wait_for("EXECUTING frozen", 30))
    p1.stop()
    p2 = Proc(h, name, db, [{"op": "lifespan"}, {"op": "sleep", "s": 22}, {"op": "done"}])
    p2.join()
    resolved = rec(r, "frozen")
    p1.cont()
    time.sleep(8)
    p1.kill()
    final = rec(r, "frozen")
    check(name, "a live process resolves a frozen owner's job once its heartbeat and fence expire",
          resolved.get("status") == "failed" and (resolved.get("failure") or {}).get("code") == "interrupted_by_restart",
          str(resolved.get("failure")))
    check(name, "the resumed stale worker cannot overwrite that terminal state or publish a result",
          final.get("status") == "failed" and r.get("alis:result:frozen") is None and execs(r, "frozen") == 1,
          str(final.get("status")))


def s_outage_dispatch(h, name, db, r):
    steps = [{"op": "lifespan"}, {"op": "sleep", "s": 0.5}, {"op": "outage_after_enqueue", "id": "dark", "s": 11},
             {"op": "submit", "id": "dark"}, {"op": "sleep", "s": 3}, {"op": "submit", "id": "lit-later"},
             {"op": "sleep", "s": 16}, {"op": "done"}]
    p = Proc(h, name, db, steps)
    # Observe from the submission, not from process start: start-up time varies by host, and
    # the outage lasts 11 s from the enqueue.
    p.wait_for("submit dark", 60)
    time.sleep(4)
    check(name, "the job is still unresolved during the outage", rec(r, "dark").get("status") == "queued",
          str(rec(r, "dark").get("status")))
    p.join()
    state = wait_resolved(r, "dark", 5)
    check(name, "the same running process resolves it after the outage, without a restart",
          failure_code(r, "dark") == "dispatch_unavailable" and execs(r, "dark") == 0, str(state.get("failure")))
    state = wait_resolved(r, "lit-later", 5)
    refused = any("submit lit-later -> HTTPException:503" in e for e in p.events())
    check(name, "a submission during the outage is refused with 503 and leaves no record",
          refused and not state and execs(r, "lit-later") == 0,
          str([e for e in p.events() if "lit-later" in e]))


def s_outage_recovery(h, name, db, r):
    crash_with_executing(h, name, db, "old")
    time.sleep(16)
    Proc(h, name, db, [{"op": "outage", "s": 5}, {"op": "lifespan"}, {"op": "sleep", "s": 12},
                       {"op": "done"}]).join()
    state = wait_resolved(r, "old", 5)
    check(name, "recovery that starts during an outage resolves the job once Redis returns",
          failure_code(r, "old") == "interrupted_by_restart", str(state.get("failure")))


def s_persistence_faults(h, name, db, r):
    steps = [{"op": "lifespan"}, {"op": "sleep", "s": 0.5}, {"op": "complete_lost_reply", "id": "lost-reply"},
             {"op": "submit", "id": "lost-reply"}, {"op": "terminal_update_blip", "id": "boom"},
             {"op": "submit", "id": "boom", "mode": "explode"}, {"op": "sleep", "s": 6}, {"op": "done"}]
    Proc(h, name, db, steps).join()
    state = wait_resolved(r, "lost-reply", 5)
    check(name, "a completion whose reply was lost stays completed with its result",
          state.get("status") == "completed" and r.get("alis:result:lost-reply") is not None and
          execs(r, "lost-reply") == 1, str(state.get("status")))
    state = wait_resolved(r, "boom", 5)
    check(name, "a failure whose first persistence attempts failed is still recorded as that failure",
          failure_code(r, "boom") == "internal_execution_failure", str(state.get("failure")))


def s_cancel_recovery(h, name, db, r):
    crash_with_executing(h, name, db, "old-a")
    time.sleep(2.5)
    Proc(h, name, db, [{"op": "lifespan"}, {"op": "sleep", "s": 1}, {"op": "cancel", "id": "old-a"},
                       {"op": "sleep", "s": 21}, {"op": "done"}]).join()
    state = wait_resolved(r, "old-a", 5)
    check(name, "a cancellation requested during recovery is authoritative",
          failure_code(r, "old-a") == "job_cancelled" and (state.get("failure") or {}).get("retryable") is False,
          str(state.get("failure")))
    crash_with_executing(h, name, db, "old-b")
    time.sleep(2.5)
    p = Proc(h, name, db, [{"op": "cancel_before_resolve", "id": "old-b"}, {"op": "lifespan"},
                           {"op": "sleep", "s": 22}, {"op": "done"}])
    p.join()
    state = wait_resolved(r, "old-b", 5)
    check(name, "a cancellation racing the recovery write is not lost",
          any("forced cancel before resolve" in e for e in p.events()) and
          failure_code(r, "old-b") == "job_cancelled", str(state.get("failure")))


def s_history(h, name, db, r):
    steps = [{"op": "lifespan"}, {"op": "sleep", "s": 0.5}, {"op": "submit", "id": "hist-i"},
             {"op": "submit", "id": "fresh-1"}, {"op": "submit", "id": "fresh-2", "tier": "heavy"},
             {"op": "sleep", "s": 4}, {"op": "done"}]
    p = Proc(h, name, db, steps)
    p.join()
    check(name, "a historical job ID is refused, not dispatched",
          any("submit hist-i -> HTTPException:409" in e for e in p.events()) and execs(r, "hist-i") == 0,
          str([e for e in p.events() if "hist-i" in e]))
    for jid in ("fresh-1", "fresh-2"):
        check(name, f"{jid} completes without consuming historical entries",
              wait_resolved(r, jid, 5).get("status") == "completed")
    # Shared startup recovery is unchanged: an unregistered historical *active* entry
    # with no fence is still returned to its pending lane at startup, as it was before.
    r.rpush("alis:jobs:active:interactive", "hist-act")
    sys.path.insert(0, str(ROOT))
    from quality.jobs import make_job
    from schemas.jobs import JobStatus
    act = make_job("hist-act", instruction="lifecycle quick")
    act.status = JobStatus.running
    r.set("alis:job:hist-act", act.model_dump_json())
    Proc(h, name, db, [{"op": "lifespan"}, {"op": "sleep", "s": 1}, {"op": "done"}]).join()
    state = rec(r, "hist-act")
    check(name, "documented, unchanged: shared startup recovery requeues a historical active entry",
          state.get("status") == "queued" and r.lpos("alis:jobs:interactive", "hist-act") is not None and
          execs(r, "hist-act") == 0, str(state.get("status")))
    r.lrem("alis:jobs:interactive", 0, "hist-act")
    r.delete("alis:job:hist-act")


def s_runner(h, name, db, r):
    # A leftover targeted job from a runner-off process that died before dispatching it.
    sys.path.insert(0, str(ROOT))
    from quality.jobs import make_job
    left = make_job("leftover", instruction="lifecycle quick")
    left.input.parameters["alis_provenance"] = {"via": "POST /jobs", "dispatch": "http-targeted-v1"}
    r.set("alis:job:leftover", left.model_dump_json())
    r.rpush("alis:jobs:interactive", "leftover")
    r.hset("alis:queue:http:owner", "leftover", "dead-process")
    r.hset("alis:queue:http:phase", "leftover", "submitted")
    p = Proc(h, name, db, [{"op": "lifespan"}, {"op": "sleep", "s": 0.5}, {"op": "submit", "id": "via-runner"},
                           {"op": "sleep", "s": 6}, {"op": "done"}], runner=True)
    p.join()
    check(name, "with the runner enabled, HTTP jobs are not registered as targeted",
          r.hget("alis:queue:http:owner", "via-runner") is None)
    check(name, "the runner executes HTTP submissions as before",
          wait_resolved(r, "via-runner", 5).get("status") == "completed" and execs(r, "via-runner") == 1)
    state = wait_resolved(r, "leftover", 5)
    check(name, "the runner never executes a registered targeted job; it is resolved as not run",
          execs(r, "leftover") == 0 and failure_code(r, "leftover") == "interrupted_before_start",
          str(state.get("failure")))
    check(name, "documented: the runner consumes historical queued entries (why it stays off in production)",
          execs(r, "hist-i") == 1 and execs(r, "hist-h") == 1)


def s_repeated_restarts(h, name, db, r):
    ids: list[str] = []
    for cycle in range(4):
        cid = [f"rr{cycle}-a", f"rr{cycle}-b", f"rr{cycle}-c"]
        ids += cid
        p = Proc(h, name, db, [{"op": "lifespan"}, {"op": "submit", "id": cid[0]},
                               {"op": "submit", "id": cid[1], "mode": "slow:1", "tier": "heavy"},
                               {"op": "submit", "id": cid[2], "mode": "block"},
                               {"op": "wait_exec", "id": cid[2], "after": 1.5}, {"op": "hold"}])
        p.wait_for("HOLDING", 30)
        p.kill()
        time.sleep(1.0)
    Proc(h, name, db, [{"op": "lifespan"}, {"op": "sleep", "s": 18}, {"op": "done"}]).join()
    for jid in ids:
        state = wait_resolved(r, jid, 5)
        ok = state.get("status") in TERMINAL and execs(r, jid) <= 1 and not leftover(r, jid)
        if jid.endswith("-c"):
            ok = ok and failure_code(r, jid) == "interrupted_by_restart"
        else:
            ok = ok and state.get("status") == "completed"
        check(name, f"{jid} is terminal, ran at most once, and left nothing behind", ok,
              f"{state.get('status')} {failure_code(r, jid)} exec={execs(r, jid)} {leftover(r, jid)}")


def s_two_live(h, name, db, r):
    """A live process never resolves another live process's unfenced work."""
    busy = [f"busy-{i}" for i in range(4)]
    p1 = Proc(h, name, db, [{"op": "lifespan"}, {"op": "sleep", "s": 0.5}]
              + [{"op": "submit", "id": j, "mode": "slow:6"} for j in busy]
              + [{"op": "submit", "id": "waiting"}, {"op": "sleep", "s": 14}, {"op": "done"}])
    p2 = Proc(h, name, db, [{"op": "lifespan"}, {"op": "sleep", "s": 13}, {"op": "done"}])
    # Observe once both processes are live and the job is queued, not at a fixed time from process
    # start: start-up time varies by host, and the busy jobs free a worker 6 s after submission.
    p1.wait_for("submit waiting", 60)
    p2.wait_for("lifespan entered", 60)
    time.sleep(1)
    check(name, "work queued behind a busy live process stays owned by it",
          rec(r, "waiting").get("status") == "queued" and r.hget("alis:queue:http:owner", "waiting") is not None,
          str(rec(r, "waiting").get("status")))
    p1.join()
    p2.join()
    for jid in busy + ["waiting"]:
        state = wait_resolved(r, jid, 5)
        check(name, f"{jid} completes in its own process while another process reconciles",
              state.get("status") == "completed" and execs(r, jid) == 1, f"{state.get('status')} {state.get('failure')}")


SCENARIOS = [
    ("clean-start", s_clean_start), ("unclean-restart-traffic", s_unclean_restart_traffic),
    ("orphan-after-race", s_orphan_after_race), ("restart-after-fence", s_restart_after_fence),
    ("restart-within-fence", s_restart_within_fence), ("lease-stall", s_lease_stall),
    ("fence-stall", s_fence_stall), ("stale-worker", s_stale_worker), ("outage-dispatch", s_outage_dispatch),
    ("outage-recovery", s_outage_recovery), ("persistence-faults", s_persistence_faults),
    ("cancel-recovery", s_cancel_recovery), ("history", s_history), ("runner", s_runner),
    ("repeated-restarts", s_repeated_restarts), ("two-live-processes", s_two_live),
]
HISTORY_CONSUMED = {"runner"}       # the runner scenario documents that the runner drains history
# CLIENT PAUSE ALL stalls a whole Redis server, so these scenarios get a private instance.
OWN_REDIS = {"lease-stall", "fence-stall"}


def run_scenario(shared_url: str, workdir: Path, shared_db: int, name: str, fn) -> None:
    from quality.ephemeral import start_redis
    service = start_redis() if name in OWN_REDIS else None
    h = Harness(service.url if service else shared_url, workdir)
    db = 1 if service else shared_db
    try:
        _run_scenario(h, db, name, fn)
    finally:
        if service is not None:
            service.stop()


def _run_scenario(h: Harness, db: int, name: str, fn) -> None:
    r = h.client(db)
    before = seed(r, name)
    try:
        fn(h, name, db, r)
    except Exception as exc:  # noqa: BLE001 — reported as a failure, never swallowed
        check(name, "scenario ran to completion", False, f"{type(exc).__name__}: {exc}")
    after = snapshot(r)
    if name not in HISTORY_CONSUMED:
        check(name, "historical lanes, records, fairness streak, and ingest lanes are unchanged",
              after == before, "" if after == before else json.dumps({"before": before, "after": after})[:800])
    over = {k.split("qe:exec:")[1]: int(r.get(k)) for k in r.scan_iter("qe:exec:*") if int(r.get(k)) > 1}
    check(name, "no job executed more than once", not over, str(over))
    registered = r.hgetall("alis:queue:http:owner")
    check(name, "no targeted ownership is left registered", not registered, str(registered))


def controller() -> int:
    sys.path.insert(0, str(ROOT))
    sys.path.insert(0, str(HERE.parent))
    from quality.ephemeral import (IsolationError, PrerequisiteMissing, refuse_inherited_live_urls,
                                   skip_or_fail, start_redis)
    try:
        refuse_inherited_live_urls()
        redis = start_redis()
    except (PrerequisiteMissing, IsolationError) as exc:
        skip_or_fail(exc)
        return 0
    started = time.time()
    print(f"disposable Redis: {redis.host}:{redis.port} (password-protected, loopback only)")
    print("inference: none (stub agent); crashes: SIGKILL; stalls: CLIENT PAUSE ALL; freezes: SIGSTOP")
    selected = os.environ.get("ALIS_LIFECYCLE_ONLY", "").split(",") if os.environ.get("ALIS_LIFECYCLE_ONLY") else None
    try:
        with tempfile.TemporaryDirectory(prefix="alis-lifecycle-") as tmp:
            chosen = [(n, f) for n, f in SCENARIOS if not selected or n in selected]
            shared = [n for n, _ in chosen if n not in OWN_REDIS]
            if len(shared) > 15:
                raise SystemExit("more shared scenarios than Redis databases 1-15")
            plan = [(shared.index(n) + 1 if n in shared else 1, n, f) for n, f in chosen]
            with ThreadPoolExecutor(max_workers=len(plan)) as pool:
                for future in [pool.submit(run_scenario, redis.url, Path(tmp), db, n, f) for db, n, f in plan]:
                    future.result()
    finally:
        redis.stop()
    print(f"\nscenarios: {len(SCENARIOS) if not selected else len(selected)}; elapsed {time.time() - started:.0f}s")
    if FAILED:
        print(f"[FAIL] {len(FAILED)} execution lifecycle check(s) failed")
        for item in FAILED:
            print(f"  - {item}")
        return 1
    print("[PASS] execution lifecycle under crashes, restarts, stalls, and concurrency")
    return 0


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "--role":
        role_main(sys.argv[2:])
    else:
        raise SystemExit(controller())
