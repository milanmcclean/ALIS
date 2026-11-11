#!/usr/bin/env python
"""test_resumable_upload.py — chunked, resumable upload, through a real server over a real socket.

Runs the REAL app under uvicorn with a throwaway config: stub vector store, hash embeddings, in-memory
queue, stub vision. No live services, and nothing reaches any real index.

PASS criteria:
  1. Every chunked route refuses a missing token, and opening one applies the same rules as POST /uploads.
  2. Out-of-order and overlapping offsets, a bad chunk checksum, and a wrong total are refused cleanly,
     and none of them moves the received count. Re-sending a received chunk is idempotent.
  3. A chunk cut off partway costs only that chunk. A stalled writer can't overwrite the retry that replaced it.
  4. A completed file takes the same path as a streamed one, and gets the same acknowledgement shape.
  5. Killing the server mid-upload loses nothing: the upload resumes and completes, and the checksum matches.
     A complete retried after a lost answer gets the same job, not a second one.
  6. Chunk PUTs use the read limiter, not the job-submit limiter.
  7. DELETE and the idle sweep remove abandoned partials, and a dead queue doesn't cost the bytes.
  8. A simulated slow, flaky link: the UI's own upload logic (src/lib/uploads.ts, run under Node) sends a file of
     over 200 MB through a throttling TCP proxy that keeps cutting the connection, and is killed partway
     and restarted once. The checksum matches, and the server's memory stays bounded.

This proves behaviour on a simulated link, on one machine. It isn't a measurement of a real network.
"""
from __future__ import annotations

import hashlib
import json
import os
import secrets
import signal
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

from make_sample_document import make as make_document  # noqa: E402

CLIENT = ROOT.parent / "frontend" / "app-ui" / "tests" / "resumable_client.ts"
TOKEN = secrets.token_urlsafe(32)
AUTH = {"Authorization": f"Bearer {TOKEN}"}
SID = "conv-resumable0001"
MB = 1000 * 1000
MiB = 1024 * 1024
CHUNK_BYTES = 8 * MiB
IDLE_S = 5
MAX_BYTES = 400 * MiB
JOB_SUBMIT_MAX = 50
LARGE_BYTES = 220 * MB
LINK_BYTES_PER_S = 6 * MB
CUTS_AT = [30 * MB, 65 * MB, 100 * MB, 135 * MB, 170 * MB]  # bytes carried by the link, retransmissions included
ANSWERS_LOST_AT = [50 * MB, 120 * MB]
MEMORY_GROWTH_LIMIT_MIB = 40
PASS = True


def check(label, ok, detail=""):
    global PASS
    PASS = PASS and bool(ok)
    print(f"  [{'PASS' if ok else 'FAIL'}] {label}" + (f": {detail}" if detail else ""), flush=True)


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


PORT = free_port()
BASE = f"http://127.0.0.1:{PORT}"
tmp = Path(tempfile.mkdtemp(prefix="alis-resumable-test-"))
spool = tmp / "spool"
env_name = f"resumabletest{os.getpid()}"
cfg_path = ROOT / "config" / f"config.{env_name}.yaml"
cfg_path.write_text(f"""environment: {env_name}
source_root: "{tmp}"
model_endpoint: "http://127.0.0.1:9/v1"
startup_ready_timeout_s: 0   # a throwaway environment never waits on this dead model endpoint
model_name: "none"
embedding_backend: "hash"
embedding_dim: 768
vector_store_backend: "stub"
vision_backend: "stub"
queue_backend: "memory"
rag_min_score: 0.05
secrets_path: "{tmp}/none.env"
paths:
  uploads: "{spool}"
  logs: "{tmp}/logs"
service_auth:
  auth_fail_max: 50
  auth_fail_window_s: 60
  job_submit_max: {JOB_SUBMIT_MAX}
  job_submit_window_s: 60
  read_max: 100000
  read_window_s: 60
  health_max: 600
  health_window_s: 60
upload:
  max_bytes: {MAX_BYTES}
  disk_reserve_bytes: 0
  resumable_chunk_bytes: {CHUNK_BYTES}
  stream_idle_timeout_s: {IDLE_S}
  extract_workers: 1
  vllm_guard_endpoint: ""
""")
env = {**os.environ, "ALIS_CONFIG": env_name, "PYTHONPATH": str(ROOT), "ALIS_ORCH_TOKEN": TOKEN}
env.pop("ALIS_DEBUG", None)
server = None


def start_server():
    global server
    server = subprocess.Popen([sys.executable, "-m", "uvicorn", "app.server.main:app", "--host", "127.0.0.1",
                               "--port", str(PORT), "--log-level", "warning"], cwd=ROOT, env=env,
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    for _ in range(120):
        try:
            requests.get(f"{BASE}/health", headers=AUTH, timeout=2)
            return
        except Exception:
            time.sleep(0.25)
    raise SystemExit("server did not start")


def kill_server():
    """SIGKILL, with its worker processes: a crash, not a clean shutdown."""
    try:
        os.killpg(server.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    server.wait(timeout=10)


def begin(name="doc.pdf", total=100, sid=SID, sha256=None):
    return requests.post(f"{BASE}/uploads/resumable", headers=AUTH, timeout=30,
                         json={"session_id": sid, "filename": name, "total": total, "sha256": sha256})


def put(upload_id, offset, data, chunk_sha="right"):
    headers = dict(AUTH)
    if chunk_sha:
        headers["X-Chunk-SHA256"] = sha(data) if chunk_sha == "right" else chunk_sha
    return requests.put(f"{BASE}/uploads/resumable/{upload_id}", params={"offset": offset}, data=data, headers=headers, timeout=60)


def received(upload_id):
    return requests.get(f"{BASE}/uploads/resumable/{upload_id}", headers=AUTH, timeout=30).json()["received"]


def complete(upload_id):
    return requests.post(f"{BASE}/uploads/resumable/{upload_id}/complete", headers=AUTH, timeout=120)


def status_or_closed(fn):
    """A refusal that closes before the body is read can reach the client as a reset. The received count is the real proof."""
    try:
        return fn().status_code
    except requests.exceptions.RequestException:
        return "closed"


def spool_dir(upload_id, sid=SID) -> Path:
    return spool / sid / upload_id


def raw_put_start(upload_id, offset, declared, chunk_sha):
    """Begin a PUT over a bare socket, so a test can stop partway through the body."""
    s = socket.create_connection(("127.0.0.1", PORT))
    s.sendall((f"PUT /uploads/resumable/{upload_id}?offset={offset} HTTP/1.1\r\nHost: t\r\nAuthorization: Bearer {TOKEN}\r\n"
               f"X-Chunk-SHA256: {chunk_sha}\r\nContent-Length: {declared}\r\n\r\n").encode())
    return s


def wait_until(fn, timeout=8.0):
    end = time.time() + timeout
    while time.time() < end:
        if fn():
            return True
        time.sleep(0.02)
    return False


class FlakyLink(threading.Thread):
    """A TCP proxy with a shared bandwidth limit. Past each byte count it resets every connection. Past
    each answer point it lets the server's next response begin to arrive, then resets, so the server
    has done the work and the client never hears about it."""

    def __init__(self, target_port: int, rate: int, cuts: list, answers_lost: list):
        super().__init__(daemon=True)
        self.target_port, self.rate = target_port, rate
        self.cuts, self.answers_lost = sorted(cuts), sorted(answers_lost)
        self.listener = socket.socket()
        self.listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.listener.bind(("127.0.0.1", 0))
        self.listener.listen(32)
        self.port = self.listener.getsockname()[1]
        self.lock = threading.Lock()
        self.next_free = 0.0
        self.carried = 0
        self.connections: set = set()
        self.cut_count = 0
        self.answers_cut = 0
        self.lose_next_answer = False
        self.alive = True

    def run(self):
        while self.alive:
            try:
                client, _ = self.listener.accept()
            except OSError:
                return
            upstream = socket.create_connection(("127.0.0.1", self.target_port))
            pair = (client, upstream)
            with self.lock:
                self.connections.add(pair)
            threading.Thread(target=self._up, args=(pair,), daemon=True).start()
            threading.Thread(target=self._down, args=(pair,), daemon=True).start()

    @staticmethod
    def _reset(pair):
        for s in pair:
            try:
                s.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
                s.shutdown(socket.SHUT_RDWR)  # on Linux, close alone leaves a thread blocked in recv, and the peer sees nothing
                s.close()
            except OSError:
                pass

    def _throttle(self, n: int):
        with self.lock:
            now = time.monotonic()
            self.next_free = max(now, self.next_free) + n / self.rate
            wait = self.next_free - now
        if wait > 0:
            time.sleep(wait)

    def _up(self, pair):
        client, upstream = pair
        try:
            while True:
                data = client.recv(65536)
                if not data:
                    break
                self._throttle(len(data))
                upstream.sendall(data)
                with self.lock:
                    self.carried += len(data)
                    while self.answers_lost and self.carried >= self.answers_lost[0]:
                        self.answers_lost.pop(0)
                        self.lose_next_answer = True
                    cut = bool(self.cuts) and self.carried >= self.cuts[0]
                    if cut:
                        self.cuts.pop(0)
                        self.cut_count += 1
                        everyone = list(self.connections)
                        self.connections.clear()
                if cut:
                    for p in everyone:
                        self._reset(p)
                    return
        except OSError:
            pass
        finally:
            self._forget(pair)

    def _down(self, pair):
        client, upstream = pair
        try:
            while True:
                data = upstream.recv(65536)
                if not data:
                    break
                with self.lock:
                    lose, self.lose_next_answer = self.lose_next_answer, False
                    self.answers_cut += int(lose)
                if lose:
                    self._reset(pair)
                    return
                client.sendall(data)
        except OSError:
            pass
        finally:
            self._forget(pair)

    def _forget(self, pair):
        with self.lock:
            self.connections.discard(pair)
        for s in pair:
            try:
                s.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            s.close()

    def stop(self):
        self.alive = False
        try:
            self.listener.shutdown(socket.SHUT_RDWR)  # wakes the accept on Linux
        except OSError:
            pass
        self.listener.close()


class MemoryWatch(threading.Thread):
    """Samples a process's resident size from outside, about five times a second."""

    def __init__(self, pid: int):
        super().__init__(daemon=True)
        self.pid, self.peak_kib = pid, 0
        self.halt = threading.Event()

    def rss_kib(self) -> int:
        out = subprocess.run(["ps", "-o", "rss=", "-p", str(self.pid)], capture_output=True, text=True).stdout.strip()
        return int(out) if out else 0

    def run(self):
        while not self.halt.wait(0.2):
            self.peak_kib = max(self.peak_kib, self.rss_kib())


IN_PROCESS = r"""
import asyncio, json, os, shutil, sys, tempfile, time
from pathlib import Path
from config.loader import load_config
from fastapi import FastAPI
from starlette.testclient import TestClient
from app.server.uploads import make_upload_router
from app.uploads import sessions, spool
from app.uploads.policy import UploadRejected

base = load_config()
root = Path(tempfile.mkdtemp(prefix="alis-resumable-sweep-", dir=sys.argv[1]))
cfg = {**base, "paths": {**base.get("paths", {}), "uploads": str(root)}}
out = {}
DAY = 86400.0

def opened(sid, name="a.pdf"):
    return spool.begin_resumable(cfg, session_id=sid, filename=name, total=100)["upload_id"]

# A partial alone in its session: kept while within the idle window, then removed with its session.
lone = opened("conv-lonepartial01")
now = time.time()
sessions.sweep(cfg, now=now + 2 * DAY)
out["fresh_partial_kept"] = (root / "conv-lonepartial01" / lone).is_dir()
sessions.sweep(cfg, now=now + 4 * DAY)
out["stale_partial_removed"] = not (root / "conv-lonepartial01").exists()

# A retained session is exempt from the drop, but its abandoned partial isn't. A finished upload stays.
class Sp: pass
sp = Sp(); sp.session_id = "conv-retained00001"; sp.upload_id = "up-done"; sp.filename = "done.pdf"; sp.kind = "pdf"; sp.size = 1; sp.sha256 = "x"
sessions.add_upload(cfg, sp, "doc-done")
sessions.update_upload(cfg, sp.session_id, "up-done", state="complete")
(root / sp.session_id / "up-done").mkdir(); (root / sp.session_id / "up-done" / "done.pdf").write_bytes(b"x")
sessions.set_retain(cfg, sp.session_id, True)
partial = opened(sp.session_id)
sessions.sweep(cfg, now=time.time() + 4 * DAY)
out["retained_partial_removed"] = not (root / sp.session_id / partial).exists()
out["retained_upload_kept"] = (root / sp.session_id / "up-done" / "done.pdf").is_file()

# An idle session isn't dropped from under an upload still arriving. Once that's abandoned, it goes.
sp2 = Sp(); sp2.session_id = "conv-idlesession01"; sp2.upload_id = "up-old"; sp2.filename = "o.pdf"; sp2.kind = "pdf"; sp2.size = 1; sp2.sha256 = "x"
sessions.add_upload(cfg, sp2, "doc-old")
sessions.update_upload(cfg, sp2.session_id, "up-old", state="complete")
live = opened(sp2.session_id)
far = time.time() + 400 * DAY
manifest = root / sp2.session_id / live / "resumable.json"
m = json.loads(manifest.read_text()); m["updated_at"] = far; manifest.write_text(json.dumps(m))
out["idle_session_kept_for_live_partial"] = sp2.session_id not in sessions.sweep(cfg, now=far) and manifest.is_file()
out["idle_session_dropped_after"] = sp2.session_id in sessions.sweep(cfg, now=far + 4 * DAY)

# The disk rule, at the start and between chunks.
tight = {**cfg, "upload": {**cfg.get("upload", {}), "disk_reserve_bytes": 10 ** 18}}
def status_of(fn):
    try:
        fn(); return None
    except UploadRejected as e:
        return e.status
out["begin_disk_rule"] = status_of(lambda: spool.begin_resumable(tight, session_id="conv-tightdisk0001", filename="a.pdf", total=100))
tight_id = opened("conv-tightdisk0002")
async def body():
    yield b"%PDF-1.7\n"
out["chunk_disk_rule"] = status_of(lambda: asyncio.run(spool.write_chunk(tight, tight_id, 0, body(), chunk_sha256="0" * 64)))

# A dead queue: the file stays, and complete can be retried without sending anything again.
class Lane:
    down = True
    enqueued = 0
    def enqueue(self, job):
        if self.down:
            raise ConnectionError("queue is down")
        Lane.enqueued += 1
lane = Lane()
jobs = {}
app = FastAPI()
app.include_router(make_upload_router(cfg, None, lane, jobs))
data = b"%PDF-1.7\n" + os.urandom(20000)
import hashlib
with TestClient(app) as client:
    uid = client.post("/uploads/resumable", json={"session_id": "conv-deadqueue0001", "filename": "a.pdf", "total": len(data)}).json()["upload_id"]
    r = client.put(f"/uploads/resumable/{uid}", params={"offset": 0}, content=data, headers={"X-Chunk-SHA256": hashlib.sha256(data).hexdigest()})
    out["put"] = r.status_code
    r = client.post(f"/uploads/resumable/{uid}/complete")
    out["queue_down_status"] = r.status_code
    out["queue_down_detail"] = r.json()["detail"]
    out["no_job_left"] = not jobs
    out["no_session_entry"] = uid not in ((sessions.read(cfg, "conv-deadqueue0001") or {}).get("uploads") or {})
    out["still_received"] = client.get(f"/uploads/resumable/{uid}").json()["received"] == len(data)
    lane.down = False
    r = client.post(f"/uploads/resumable/{uid}/complete")
    out["queue_back_status"] = r.status_code
    out["sha_after_retry"] = r.json().get("sha256") == hashlib.sha256(data).hexdigest()
    out["enqueued"] = Lane.enqueued
    # A completed upload isn't a partial: the sweep leaves it to its session's policy.
    sessions.sweep(cfg, now=time.time() + 4 * DAY)
    out["completed_not_swept"] = (root / "conv-deadqueue0001" / uid / "a.pdf").is_file()
    r = client.delete(f"/uploads/resumable/{uid}")
    out["discard_after_complete"] = r.json()["discarded"] and not (root / "conv-deadqueue0001" / uid).exists()
print(json.dumps(out))
shutil.rmtree(root, ignore_errors=True)
"""


print("=== test_resumable_upload ===")
link = None
try:
    start_server()
    sample = tmp / "sample.pdf"
    make_document(sample)
    sample_bytes = sample.read_bytes()

    print("[1] the boundary, and the rules at the start")
    opened = begin(total=30000).json()
    uid = opened["upload_id"]
    check("opening returns an upload id, a chunk size, and nothing received",
          uid.startswith("up-") and opened["chunk_size"] == CHUNK_BYTES and opened["received"] == 0, str(opened)[:160])
    for method, path, kw in (("post", "/uploads/resumable", {"json": {}}), ("put", f"/uploads/resumable/{uid}?offset=0", {"data": b"x"}),
                             ("get", f"/uploads/resumable/{uid}", {}), ("post", f"/uploads/resumable/{uid}/complete", {}),
                             ("delete", f"/uploads/resumable/{uid}", {})):
        check(f"{method.upper()} {path.split('?')[0].replace(uid, '<id>')} without a token -> 401",
              getattr(requests, method)(BASE + path, timeout=10, **kw).status_code == 401)
    check("unsupported type -> 415", begin("tool.exe").status_code == 415)
    check("over the size cap -> 413", begin(total=MAX_BYTES + 1).status_code == 413)
    check("nothing to send -> 400", begin(total=0).status_code == 400 and begin(total=-5).status_code == 400)
    check("invalid session -> 400", begin(sid="../../etc").status_code == 400)
    check("a malformed expected checksum -> 400", begin(sha256="abc").status_code == 400)
    check("a malformed upload id -> 404, and never reaches the disk",
          requests.get(f"{BASE}/uploads/resumable/..%2f..%2fetc", headers=AUTH, timeout=10).status_code == 404
          and requests.get(f"{BASE}/uploads/resumable/up-0000000000000000", headers=AUTH, timeout=10).status_code == 404)
    check("refused opens leave nothing behind", {p.name for p in spool.iterdir()} == {SID}, str(list(spool.iterdir())))

    print("[2] the protocol")
    body = b"%PDF-1.7\n" + os.urandom(30000 - 9)
    a, b, c = body[:12000], body[12000:24000], body[24000:]
    r = put(uid, 0, a)
    check("the first chunk is accepted and counted", r.status_code == 200 and r.json()["received"] == 12000 and not r.json()["duplicate"], r.text[:120])
    check("GET returns bytes received", received(uid) == 12000)
    check("a gap in the offsets -> 409", put(uid, 24000, c).status_code == 409 and received(uid) == 12000)
    r = put(uid, 6000, body[6000:18000])
    check("an overlap with what's received -> 409", r.status_code == 409 and "overlap" in r.json()["detail"] and received(uid) == 12000, r.text[:120])
    r = put(uid, 0, a)
    check("re-sending a received chunk is idempotent", r.status_code == 200 and r.json()["duplicate"] and r.json()["received"] == 12000, r.text[:120])
    r = put(uid, 0, b"X" * 12000)
    check("different bytes at a received offset -> 409, not overwritten", r.status_code == 409 and received(uid) == 12000, r.text[:120])
    r = put(uid, 12000, b, chunk_sha="0" * 64)
    check("a bad chunk checksum -> 422, not counted", r.status_code == 422 and received(uid) == 12000, r.text[:120])
    r = put(uid, 0, a, chunk_sha="0" * 64)
    check("a bad checksum on a re-send -> 422 too", r.status_code == 422)
    check("no checksum header -> 400", put(uid, 12000, b, chunk_sha=None).status_code == 400 and received(uid) == 12000)
    check("an empty chunk -> 400", put(uid, 12000, b"").status_code == 400 and received(uid) == 12000)
    r = put(uid, 12000, b + c + b"past the end")
    check("a chunk running past the declared total -> refused, not counted",
          r.status_code == 413 and received(uid) == 12000, str(r.status_code))
    code = status_or_closed(lambda: put(uid, 12000, b"0" * (CHUNK_BYTES + 1)))
    check("a chunk over the chunk size -> refused", code in (413, "closed") and received(uid) == 12000, str(code))
    r = complete(uid)
    check("complete with bytes missing -> 409, and the upload is still there",
          r.status_code == 409 and "12000 of 30000" in r.json()["detail"] and received(uid) == 12000, r.text[:120])

    print("[3] cut off partway, and a stalled writer")
    s = raw_put_start(uid, 12000, len(b), sha(b))
    s.sendall(b[:5000])
    part = spool_dir(uid) / "doc.pdf.part"
    check("the chunk's bytes reach the disk as they arrive, unbuffered", wait_until(lambda: part.stat().st_size >= 17000), str(part.stat().st_size))
    s.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
    s.close()
    time.sleep(0.3)
    check("a chunk cut off partway isn't counted", received(uid) == 12000)
    stalled = raw_put_start(uid, 12000, len(b), sha(b))
    stalled.sendall(b"Z" * 6000)  # the wrong bytes, so any that survive will break the file's checksum
    # More than the 17000 the cut writer left behind: only this writer can have put them there.
    check("the stalled writer is running", wait_until(lambda: part.stat().st_size >= 18000), str(part.stat().st_size))
    r = put(uid, 12000, b)
    check("a retry replaces a writer that has stalled", r.status_code == 200 and r.json()["received"] == 24000, r.text[:120])
    stalled.sendall(b"Z" * (len(b) - 6000))
    answer = stalled.recv(4096)
    stalled.close()
    check("the old writer wakes to a 409 and writes nothing", answer.startswith(b"HTTP/1.1 409"), answer[:40].decode(errors="replace"))
    check("the count is unmoved", received(uid) == 24000)

    def answer_within(sock, seconds):
        sock.settimeout(seconds)
        try:
            return sock.recv(4096)
        except socket.timeout:
            return b""
        finally:
            sock.close()

    def part_held_open():
        fds = Path(f"/proc/{server.pid}/fd")
        return fds.exists() and any("doc.pdf.part" in os.path.realpath(f) for f in fds.iterdir())

    # A client that vanishes without closing: the server sees no bytes and no close, so nothing else wakes the read.
    silent = raw_put_start(uid, 24000, len(c), sha(c))
    silent.sendall(c[:1000])
    answer = answer_within(silent, IDLE_S + 15)
    check("a client that goes silent is given up on", answer.startswith(b"HTTP/1.1 408"), answer[:40].decode(errors="replace"))
    check("and isn't counted", received(uid) == 24000)
    check("and its file handle is released", not part_held_open())
    ghost = raw_put_start(uid, 24000, len(c), sha(c))
    ghost.sendall(c[:2000])
    check("the second writer is running", wait_until(lambda: part.stat().st_size >= 26000), str(part.stat().st_size))  # past what the first left
    r = put(uid, 24000, c)
    check("a retry replaces a silent writer", r.status_code == 200 and r.json()["received"] == 24000 + len(c), r.text[:120])
    answer = answer_within(ghost, IDLE_S + 15)
    check("which is given up on too, with no next block to wake it", answer.startswith(b"HTTP/1.1 408"), answer[:40].decode(errors="replace"))
    check("still holding nothing", not part_held_open())
    ack = complete(uid)
    check("the rest completes", r.status_code == 200 and ack.status_code == 202, ack.text[:160])
    check("the whole-file checksum matches: nothing was corrupted", ack.json()["sha256"] == sha(body), ack.json()["sha256"][:16])
    done = spool_dir(uid) / "doc.pdf"
    check("the file on disk is the file sent, with no .part left",
          done.read_bytes() == body and not list(spool_dir(uid).glob("*.part")))
    code = put(uid, 0, a).status_code
    check("a chunk after completion -> 409", code == 409, str(code))

    print("[4] the same path as a streamed upload")
    streamed = requests.post(f"{BASE}/uploads", params={"session_id": SID, "filename": "sample.pdf"}, data=sample_bytes,
                             headers=AUTH, timeout=60)
    check("the single streamed POST still works", streamed.status_code == 202, streamed.text[:120])
    u = begin("sample.pdf", len(sample_bytes), sha256=sha(sample_bytes)).json()["upload_id"]
    size = 40000
    for at in range(0, len(sample_bytes), size):
        r = put(u, at, sample_bytes[at:at + size])
        assert r.status_code == 200, r.text
    ack = complete(u)
    check("complete -> 202", ack.status_code == 202, ack.text[:160])
    check("the acknowledgement has the same shape as POST /uploads", set(ack.json()) == set(streamed.json()),
          str(set(ack.json()) ^ set(streamed.json())))
    check("the expected checksum is honoured", ack.json()["sha256"] == sha(sample_bytes))
    final = None
    end = time.time() + 60
    while time.time() < end:
        final = requests.get(f"{BASE}/jobs/{ack.json()['job_id']}/status", headers=AUTH, timeout=10).json()
        if final["status"] in ("completed", "needs_review", "failed"):
            break
        time.sleep(0.1)
    check("the job runs through the same pipeline, and reports its unread sheet", final["status"] == "needs_review"
          and final["progress"]["sheets_indexed"] == 4, str(final)[:200])
    session = requests.get(f"{BASE}/sessions/{SID}", headers=AUTH, timeout=10).json()
    check("the session records it like any other upload", u in session["uploads"] and session["uploads"][u]["size"] == len(sample_bytes))

    bad = begin("renamed.pdf", 28000).json()["upload_id"]
    r = put(bad, 0, b"not that type " * 2000)
    check("the wrong type is refused at the first chunk, leaving nothing", r.status_code == 415 and not spool_dir(bad).exists(), r.text[:120])
    small = begin("small.pdf", 50).json()["upload_id"]
    put(small, 0, b"x" * 50)
    r = complete(small)
    check("a small file too short to check early is refused at complete", r.status_code == 415 and not spool_dir(small).exists(), r.text[:120])
    data = b"%PDF-1.7\n" + os.urandom(20000)
    wrong = begin("wrong.pdf", len(data), sha256="0" * 64).json()["upload_id"]
    put(wrong, 0, data)
    r = complete(wrong)
    check("a whole-file checksum mismatch -> 422, discarded", r.status_code == 422 and not spool_dir(wrong).exists(), r.text[:120])

    print("[5] a server restart mid-upload")
    data = b"%PDF-1.7\n" + os.urandom(6 * MiB)
    size = 2 * MiB
    u = begin("restart.pdf", len(data), sha256=sha(data)).json()["upload_id"]
    put(u, 0, data[:size])
    put(u, size, data[size:2 * size])
    s = raw_put_start(u, 2 * size, size, sha(data[2 * size:3 * size]))
    s.sendall(data[2 * size:2 * size + 100000])  # the server dies with this chunk half arrived
    wait_until(lambda: (spool_dir(u) / "restart.pdf.part").stat().st_size > 2 * size)
    kill_server()
    s.close()
    start_server()
    check("bytes received survive a kill -9", received(u) == 2 * size, str(received(u)))
    check("offsets are still enforced after it", put(u, 3 * size, data[3 * size:]).status_code == 409)
    check("a chunk received before the kill is still idempotent", put(u, size, data[size:2 * size]).json().get("duplicate") is True)
    for at in range(2 * size, len(data), size):
        r = put(u, at, data[at:at + size])
        assert r.status_code == 200, r.text
    ack = complete(u)
    check("it resumes and completes", ack.status_code == 202, ack.text[:160])
    check("the whole-file checksum matches", ack.json()["sha256"] == sha(data))
    check("the bytes on disk match", (spool_dir(u) / "restart.pdf").read_bytes() == data)
    again = complete(u)
    check("a complete retried after a lost answer gets the same job", again.status_code == 202 and again.json() == ack.json())
    kill_server()
    start_server()
    again = complete(u)
    check("and still does after another restart", again.status_code == 202 and again.json()["job_id"] == ack.json()["job_id"])

    print("[6] the rate limiters")
    tiny = b"%PDF-1.7\n" + os.urandom(JOB_SUBMIT_MAX * 2 * 10 - 9)
    u = begin("many.pdf", len(tiny)).json()["upload_id"]
    codes = {put(u, at, tiny[at:at + 10]).status_code for at in range(0, len(tiny), 10)}
    check(f"{JOB_SUBMIT_MAX * 2} chunk PUTs don't trip a job-submit cap of {JOB_SUBMIT_MAX}", codes == {200}, str(codes))
    check("and complete is on the read limiter too", complete(u).status_code == 202)

    print("[7] abandoning, the idle sweep, the disk rule, and a dead queue")
    u = begin("gone.pdf", 20000).json()["upload_id"]
    put(u, 0, b"%PDF-1.7\n" + b"0" * 9000)
    r = requests.delete(f"{BASE}/uploads/resumable/{u}", headers=AUTH, timeout=10)
    check("DELETE removes it", r.status_code == 200 and r.json()["discarded"] and not spool_dir(u).exists(), r.text[:120])
    check("GET then -> 404", requests.get(f"{BASE}/uploads/resumable/{u}", headers=AUTH, timeout=10).status_code == 404)
    r = requests.delete(f"{BASE}/uploads/resumable/{u}", headers=AUTH, timeout=10)
    check("a second DELETE is harmless", r.status_code == 200 and not r.json()["discarded"])
    r = subprocess.run([sys.executable, "-c", IN_PROCESS, str(tmp)], cwd=ROOT, env=env, capture_output=True, text=True, timeout=120)
    if r.returncode:
        check("in-process run", False, r.stderr[-1500:])
    else:
        o = json.loads(r.stdout.strip().splitlines()[-1])
        check("a partial within the idle window is kept", o["fresh_partial_kept"])
        check("a stale one is swept, session directory included", o["stale_partial_removed"])
        check("a retained session's abandoned partial is swept", o["retained_partial_removed"])
        check("and its finished upload isn't", o["retained_upload_kept"])
        check("an idle session isn't dropped from under a live upload", o["idle_session_kept_for_live_partial"])
        check("and is dropped once that's abandoned", o["idle_session_dropped_after"])
        check("too little disk -> 507 on opening", o["begin_disk_rule"] == 507, str(o["begin_disk_rule"]))
        check("and between chunks", o["chunk_disk_rule"] == 507, str(o["chunk_disk_rule"]))
        check("a dead queue -> 503, keeping the file", o["queue_down_status"] == 503 and "kept" in o["queue_down_detail"]
              and o["still_received"] and o["no_job_left"] and o["no_session_entry"], o["queue_down_detail"])
        check("complete works when it's back, with one job queued", o["queue_back_status"] == 202 and o["sha_after_retry"] and o["enqueued"] == 1)
        check("the sweep doesn't treat a completed upload as a partial", o["completed_not_swept"])
        check("discarding after completion takes the whole upload", o["discard_after_complete"])

    print("[8] a slow, flaky link, with the UI's own upload logic")
    large = tmp / "large.pdf"
    digest = hashlib.sha256()
    block = os.urandom(MiB)
    with open(large, "wb") as f:
        head = b"%PDF-1.7\n"
        f.write(head)
        digest.update(head)
        written = len(head)
        n = 0
        while written < LARGE_BYTES:
            piece = struct.pack(">Q", n) + block[:min(MiB, LARGE_BYTES - written) - 8]  # no two blocks alike
            f.write(piece)
            digest.update(piece)
            written += len(piece)
            n += 1
    want = digest.hexdigest()

    link = FlakyLink(PORT, LINK_BYTES_PER_S, CUTS_AT, ANSWERS_LOST_AT)
    link.start()
    store_path = tmp / "resume-store.json"
    options = json.dumps({"base": f"http://127.0.0.1:{link.port}", "token": TOKEN, "path": str(large), "filename": "large.pdf",
                          "session_id": "conv-flakylink0001", "store_path": str(store_path), "sha256": want, "backoff_ms": 200})
    command = ["node", "--disable-warning=ExperimentalWarning", str(CLIENT), options]
    watch = MemoryWatch(server.pid)
    baseline_kib = watch.rss_kib()
    watch.start()
    started = time.time()

    first = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    upload_id = None
    while time.time() - started < 90 and first.poll() is None:
        for d in (spool / "conv-flakylink0001").glob("up-*") if (spool / "conv-flakylink0001").exists() else []:
            upload_id = d.name
        # Its directory appears just before its manifest. A client has no id to ask about until begin returns.
        status = requests.get(f"{BASE}/uploads/resumable/{upload_id}", headers=AUTH, timeout=30) if upload_id else None
        if status is not None and status.status_code != 404 and status.json()["received"] >= LARGE_BYTES * 0.4:
            break
        time.sleep(0.2)
    check("the first client got partway", first.poll() is None and upload_id is not None, first.stderr.read()[-400:] if first.poll() is not None else "")
    first.kill()  # the page is closed, with no chance to clean up
    first.wait()
    at_kill = received(upload_id)
    time.sleep(0.3)

    second = subprocess.run(command, capture_output=True, text=True, timeout=150)
    took = time.time() - started
    watch.halt.set()
    watch.join()
    if second.returncode:
        check("the second client finished", False, second.stderr[-800:])
    else:
        result = json.loads(second.stdout.strip().splitlines()[-1])
        ack, stats = result["ack"], result["stats"]
        print(f"         {LARGE_BYTES / MB:.0f} MB in {took:.0f}s at {LINK_BYTES_PER_S / MB:.0f} MB/s; {link.cut_count} cuts, "
              f"{link.answers_cut} answers lost, {stats['reconnects']} reconnects, {stats['failed_puts']} failed PUTs, "
              f"link carried {link.carried / MB:.0f} MB")
        check("the link cut the connection mid-transfer, several times", link.cut_count >= 3, str(link.cut_count))
        check("and lost answers to chunks the server had kept", link.answers_cut >= 1, str(link.answers_cut))
        check("the client retried through it", stats["reconnects"] >= 1 and stats["failed_puts"] >= 1, str(stats))
        check("the restarted client continued rather than restarted", not stats["begun"] and stats["began_at"] >= at_kill,
              f"continued at {stats['began_at']}, had {at_kill} at the kill")
        check("it didn't send the file twice", link.carried < LARGE_BYTES * 1.25, f"{link.carried / MB:.0f} MB carried")
        check("the server's whole-file checksum matches", ack["sha256"] == want, ack["sha256"][:16])
        final_path = spool_dir(ack["upload_id"], "conv-flakylink0001") / "large.pdf"
        on_disk = hashlib.sha256()
        with open(final_path, "rb") as f:
            while piece := f.read(MiB):
                on_disk.update(piece)
        check("the file on disk matches, read back independently", on_disk.hexdigest() == want and final_path.stat().st_size == LARGE_BYTES)
        check("the client cleared its resume record", "large.pdf" not in store_path.read_text())
        grew = (watch.peak_kib - baseline_kib) / 1024
        check(f"the server's memory stayed bounded (under {MEMORY_GROWTH_LIMIT_MIB} MiB growth, on a {LARGE_BYTES // MB} MB file)",
              grew < MEMORY_GROWTH_LIMIT_MIB, f"peak grew {grew:.0f} MiB, from {baseline_kib // 1024} MiB")
finally:
    if link:
        link.stop()
    if server and server.poll() is None:
        kill_server()
    cfg_path.unlink(missing_ok=True)
    import shutil
    shutil.rmtree(tmp, ignore_errors=True)

print(f"\n=== test_resumable_upload: {'PASS' if PASS else 'FAIL'} ===")
sys.exit(0 if PASS else 1)
