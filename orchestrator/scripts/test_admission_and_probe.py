"""Deterministic AUD-005/AUD-011 regression checks; no model or endpoint is started."""
from __future__ import annotations

import threading
import time
import urllib.error
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.agents.core.base import ProbeState, VLLMProbe, probe_vllm
from app.orchestrator.admission import AdmissionTimeout, ModelAdmission


def check(label, condition):
    if not condition:
        raise AssertionError(label)
    print(f"ok: {label}")


gate = ModelAdmission(1)
gate.acquire()
finished = threading.Event()


def waiter():
    with gate.lease(1):
        finished.set()


t = threading.Thread(target=waiter)
t.start()
time.sleep(0.03)
check("second model cannot pass a held reservation", not finished.is_set() and gate.active == 1)
gate.release()
t.join(1)
check("reservation is released after execution", finished.is_set() and gate.active == 0)
gate.acquire()
try:
    try:
        gate.acquire(0.01)
    except AdmissionTimeout:
        check("busy admission fails deterministically", True)
    else:
        check("busy admission fails deterministically", False)
finally:
    gate.release()


class Response:
    def __init__(self, status):
        self.status = status
    def __enter__(self):
        return self
    def __exit__(self, *_):
        return False


import urllib.request
original = urllib.request.urlopen
try:
    for status, expected in [(200, ProbeState.RESIDENT), (202, ProbeState.STARTING),
                             (429, ProbeState.BUSY), (503, ProbeState.STARTING),
                             (404, ProbeState.NOT_RUNNING)]:
        urllib.request.urlopen = lambda *a, _status=status, **k: Response(_status)
        check(f"HTTP {status} classified", probe_vllm("http://127.0.0.1:8000").state == expected)
    urllib.request.urlopen = lambda *a, **k: (_ for _ in ()).throw(
        urllib.error.URLError(ConnectionRefusedError("refused")))
    result = probe_vllm("http://127.0.0.1:8000")
    check("refused guard is not running and does not block OCR", result.state == ProbeState.UNREACHABLE and not result.blocks_ocr)
finally:
    urllib.request.urlopen = original

print("admission/probe checks passed")
