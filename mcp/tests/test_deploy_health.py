import importlib.util, sys, unittest
from pathlib import Path
from unittest.mock import patch
ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("deploy_health", ROOT/"scripts"/"deploy.py")
deploy = importlib.util.module_from_spec(spec); spec.loader.exec_module(deploy)


def state(**platforms):
    return {"state": "running", "result": {"failed": sum(v != "ok" and not v.endswith("_paused") for v in platforms.values()),
            "platforms": {k: {"status": v} for k, v in platforms.items()}}}


class DeployHealthTest(unittest.TestCase):
    def test_not_due_keeps_platforms_with_an_unbroken_success_record(self):
        previous = state(boss="not_due", liepin="not_due", first_use="not_due",
                         unknown="not_due", job51="risk_control_paused")
        rows = previous["result"]["platforms"]
        rows["boss"].update(last_success_at=10, consecutive_failures=0)
        rows["liepin"].update(last_success_at=10, consecutive_failures=1)
        rows["first_use"].update(last_success_at=None, consecutive_failures=0)
        rows["unknown"].update(last_success_at=10)
        with patch.object(deploy, "monitor_runtime", return_value=previous):
            baseline = deploy.baseline_ok_platforms(None)
        self.assertEqual(baseline, ["boss", "job51"])
        self.assertFalse(deploy.poll_healthy(previous, baseline))
        self.assertFalse(deploy.poll_healthy(state(boss="fetch_failed", job51="risk_control_paused"), baseline))
        self.assertTrue(deploy.poll_healthy(state(boss="ok", job51="risk_control_paused"), baseline))

    def test_staggered_reads_require_success_in_this_process_and_a_current_read(self):
        poll = state(boss="not_due", liepin="ok", job51="risk_control_paused")
        poll.update(started_at=100, last_poll_at=150)
        baseline = ["boss", "liepin", "job51"]
        boss = poll["result"]["platforms"]["boss"]
        boss.update(consecutive_failures=0, last_success_at=120)
        self.assertTrue(deploy.poll_healthy(poll, baseline))

        for timestamp in (None, 99, 151):
            with self.subTest(timestamp=timestamp):
                boss["last_success_at"] = timestamp
                self.assertFalse(deploy.poll_healthy(poll, baseline))
        boss.update(last_success_at=120, consecutive_failures=1)
        self.assertFalse(deploy.poll_healthy(poll, baseline))
        boss.update(consecutive_failures=0, status="page_timeout")
        self.assertFalse(deploy.poll_healthy(poll, baseline))
        boss["status"] = "not_due"
        poll["result"]["platforms"]["liepin"].update(status="not_due", last_success_at=130, consecutive_failures=0)
        self.assertFalse(deploy.poll_healthy(poll, baseline))

    def test_already_failing_platform_does_not_block_deploy(self):
        self.assertTrue(deploy.poll_healthy(state(boss="ok", liepin="receipt_unknown"), ["boss"]))

    def test_regression_of_a_healthy_platform_blocks_deploy(self):
        self.assertFalse(deploy.poll_healthy(state(boss="receipt_unknown", liepin="ok"), ["boss", "liepin"]))

    def test_paused_counts_as_healthy_and_no_baseline_requires_zero_failures(self):
        self.assertTrue(deploy.poll_healthy(state(boss="ok", job51="risk_control_paused"), ["boss", "job51"]))
        self.assertFalse(deploy.poll_healthy(state(boss="ok", liepin="receipt_unknown"), None))
        self.assertTrue(deploy.poll_healthy(state(boss="ok"), None))

    def test_platform_busy_during_daily_is_not_a_regression(self):
        self.assertTrue(deploy.poll_healthy(state(boss="ok", zhilian="platform_busy"), ["boss", "zhilian"]))
        self.assertFalse(deploy.poll_healthy(state(boss="platform_busy", zhilian="platform_busy"), ["boss", "zhilian"]))

    def test_busy_poll_is_never_healthy(self):
        busy = state(boss="ok"); busy["result"]["busy"] = True
        self.assertFalse(deploy.poll_healthy(busy, ["boss"]))


if __name__ == "__main__":
    unittest.main()
