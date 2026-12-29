"""Bounded, one-shot planner processes. Only the parent polls operation state."""
from __future__ import annotations

import json
import math
import os
import subprocess
import sys
from datetime import date
from pathlib import Path
from threading import BoundedSemaphore, Thread
from time import monotonic

_SLOTS = BoundedSemaphore(2)
_POLL_SECONDS = 0.25
_WORKER = str(Path(__file__).resolve())


def _watch_parent():
    # The parent deliberately keeps its end open after the single request.
    # EOF (including a parent crash) must stop even a CPU-bound calculation.
    try:
        os.read(0, 1)
    finally:
        os._exit(1)


def _child(calculate=None):
    packet = sys.stdin.buffer.readline()
    if not packet.endswith(b"\n"):
        return 1
    Thread(target=_watch_parent, daemon=True).start()
    data, draft = json.loads(packet)
    if calculate is None:
        from app.manual import calculate
    result = calculate(data, draft)
    sys.stdout.buffer.write(json.dumps(result, allow_nan=False).encode("ascii"))
    sys.stdout.buffer.flush()
    return 0


def _encode_date(value):
    # The pinned snapshot includes a database publication timestamp.
    if isinstance(value, date):
        return value.isoformat()
    raise TypeError("expected JSON planner input")


def _run(packet, cancel_check, deadline, next_check):
    # Isolate imports, environment, logs and inherited descriptors. Neither
    # the command line nor a temporary file ever contains the draft.
    env = {k: os.environ[k] for k in ("SYSTEMROOT", "WINDIR") if k in os.environ}
    with subprocess.Popen(
        [sys.executable, "-I", "-B", _WORKER],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        env=env, close_fds=True, bufsize=0,
    ) as child:
        replies = []

        def exchange():
            # Drain during calculation, before wait() completes. Large requests
            # and responses can both exceed pipe capacity.
            try:
                pending = memoryview(packet)
                while pending:
                    written = child.stdin.write(pending)
                    if not written:
                        return
                    pending = pending[written:]
                replies.append(child.stdout.read())
            except OSError:
                pass  # An interrupted pipe cannot yield a valid result.

        io = Thread(target=exchange)
        try:
            io.start()
            while True:
                now = monotonic()
                if now >= deadline:
                    return {"status": "timed_out"}
                if cancel_check is not None and now >= next_check:
                    if cancel_check():
                        return {"status": "cancelled"}
                    next_check = monotonic() + _POLL_SECONDS
                    continue
                if child.poll() is not None:
                    break
                wake = min(deadline, next_check) if cancel_check is not None else deadline
                try:
                    child.wait(timeout=wake - now)
                except subprocess.TimeoutExpired:
                    pass
        finally:
            if child.poll() is None:
                child.kill()
            child.wait()
            if io.ident is not None:
                io.join()

        if child.returncode or not replies:
            return {"status": "planner_failed"}
        result = json.loads(replies[0])
        if monotonic() >= deadline:
            return {"status": "timed_out"}
        if isinstance(result, dict) and result.get("status") in ("feasible", "infeasible", "data_gap"):
            return result
        return {"status": "planner_failed"}


def run_plan(data, draft, *, cancel_check=None, timeout=5.0) -> dict:
    """Run one pinned request, with a nonblocking, parent-only cancellation probe."""
    if not _SLOTS.acquire(blocking=False):
        return {"status": "busy"}
    try:
        if not math.isfinite(timeout) or timeout < 0:
            return {"status": "planner_failed"}
        deadline = monotonic() + timeout
        if cancel_check is not None and cancel_check():
            return {"status": "cancelled"}
        next_check = monotonic() + _POLL_SECONDS
        packet = json.dumps([data, draft], default=_encode_date, allow_nan=False).encode("ascii") + b"\n"
        if monotonic() >= deadline:
            return {"status": "timed_out"}
        return _run(packet, cancel_check, deadline, next_check)
    except Exception:
        # No exception strings, payloads, traceback or partial routes cross the API.
        return {"status": "planner_failed"}
    finally:
        _SLOTS.release()


if __name__ == "__main__":
    # -I excludes the working directory and user site packages.
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    sys.exit(_child())
