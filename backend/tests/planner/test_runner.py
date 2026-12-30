"""Exercise the real interpreter, private pipes, watchdog and concurrency cap."""
import json
import os
import subprocess
import sys
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from threading import Event
from unittest.mock import patch

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from backend.app import plan_runner as runner


def simulate(data, draft):
    if draft.get("crash"):
        raise RuntimeError(draft["secret"])
    if draft.get("exit"):
        os._exit(2)
    if draft.get("hang"):
        while True:
            time.sleep(1)
    if draft.get("noise"):
        print(draft["secret"], flush=True)
    return {"status": draft.get("status", "feasible"), "pid": os.getpid(),
            "tag": draft.get("tag"), "snapshot": data.get("snapshot"),
            "leaked": "RUNNER_TEST_SECRET" in os.environ or
                      any(draft.get("secret", "unused-secret") in arg for arg in sys.argv),
            "route": "x" * draft.get("size", 0)}


class RunnerTests(unittest.TestCase):
    def setUp(self):
        worker = patch.object(runner, "_WORKER", str(Path(__file__).resolve()))
        worker.start()
        self.addCleanup(worker.stop)

    def test_private_large_exchange_and_fresh_process(self):
        data = {"snapshot": "北门", "padding": "y" * 300000,
                "published_at": datetime(2025, 1, 1, tzinfo=timezone.utc)}
        with patch.dict(os.environ, {"RUNNER_TEST_SECRET": "private"}):
            result = runner.run_plan(data, {"tag": "甲", "secret": "private", "size": 300000})
        self.assertEqual((result["tag"], result["snapshot"]), ("甲", "北门"))
        self.assertNotEqual(result["pid"], os.getpid())
        self.assertFalse(result["leaked"])
        self.assertEqual(len(result["route"]), 300000)
        second = runner.run_plan({}, {"tag": "乙", "status": "infeasible"})
        self.assertEqual((second["status"], second["tag"]), ("infeasible", "乙"))
        self.assertIsNone(second["snapshot"])
        self.assertEqual(second["route"], "")

    def test_failures_do_not_disclose_payload_or_partial_route(self):
        for flag in ("crash", "exit", "noise"):
            with self.subTest(flag=flag):
                result = runner.run_plan({}, {flag: True, "secret": "private", "size": 100})
                self.assertEqual(result, {"status": "planner_failed"})
        self.assertEqual(runner.run_plan({}, {"status": "data_gap"})["status"], "data_gap")

    def test_initial_stop_does_not_launch_child(self):
        with patch.object(subprocess, "Popen") as start:
            self.assertEqual(runner.run_plan({}, {}, cancel_check=lambda: True), {"status": "cancelled"})
            self.assertEqual(runner.run_plan({}, {}, timeout=0), {"status": "timed_out"})
            start.assert_not_called()

    def test_startup_errors_fail_closed_and_return_slots(self):
        with patch.object(subprocess, "Popen", side_effect=OSError("private")):
            for _ in range(3):
                self.assertEqual(runner.run_plan({}, {}), {"status": "planner_failed"})
        self.assertEqual(runner.run_plan({}, {})["status"], "feasible")

    def test_timeout_cancel_and_probe_failure_reap_children(self):
        children = []
        launch = subprocess.Popen

        def track(*args, **kwargs):
            child = launch(*args, **kwargs)
            children.append(child)
            return child

        for status in ("timed_out", "cancelled", "planner_failed"):
            probes = []

            def probe():
                probes.append(time.monotonic())
                if len(probes) >= 2 and status == "planner_failed":
                    raise RuntimeError("private")
                return len(probes) >= 2 and status == "cancelled"

            with self.subTest(status=status), patch.object(subprocess, "Popen", track):
                result = runner.run_plan({}, {"hang": True}, timeout=0.8, cancel_check=probe)
                self.assertEqual(result, {"status": status})
                self.assertTrue(2 <= len(probes) <= 4)
                self.assertTrue(all(b - a >= 0.24 for a, b in zip(probes, probes[1:])))
                child = children[-1]
                self.assertIsNotNone(child.returncode)
                self.assertTrue(child.stdin.closed and child.stdout.closed)
        self.assertEqual(runner.run_plan({}, {})["status"], "feasible")

    def test_busy_is_immediate_and_released_slots_are_reusable(self):
        ready = [Event(), Event()]
        cancel = Event()

        def run(i):
            def check():
                ready[i].set()
                return cancel.is_set()
            return runner.run_plan({}, {"hang": True}, cancel_check=check)

        with ThreadPoolExecutor(max_workers=2) as pool:
            jobs = [pool.submit(run, i) for i in range(2)]
            try:
                self.assertTrue(all(event.wait(2) for event in ready))
                self.assertEqual(runner.run_plan({}, {}), {"status": "busy"})
            finally:
                cancel.set()
            self.assertEqual([j.result(timeout=3) for j in jobs], [{"status": "cancelled"}] * 2)
            results = list(pool.map(lambda tag: runner.run_plan({}, {"tag": tag}), ("A", "B")))
            self.assertEqual([r["tag"] for r in results], ["A", "B"])

    def test_orphan_watchdog_stops_on_parent_pipe_loss(self):
        with subprocess.Popen([sys.executable, "-I", "-B", runner._WORKER],
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL) as child:
            try:
                child.stdin.write(json.dumps([{}, {"hang": True}]).encode() + b"\n")
                child.stdin.close()
                self.assertEqual(child.wait(timeout=3), 1)
                self.assertEqual(child.stdout.read(), b"")
            finally:
                if child.poll() is None:
                    child.kill()


if __name__ == "__main__":
    sys.exit(runner._child(simulate))
