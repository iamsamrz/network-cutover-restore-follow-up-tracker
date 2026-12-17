import contextlib
import io
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import tracker

EXAMPLES = Path(__file__).resolve().parents[1] / "examples"


def snapshot(case):
    return json.loads((EXAMPLES / case / "verdict.json").read_bytes())


class TrackerTests(unittest.TestCase):
    def test_fresh_site_b_observation_resolves_optics(self):
        report = tracker.compare(snapshot("previous"), snapshot("recovered"))
        self.assertEqual(report["status"], "ready_to_close")
        self.assertEqual([row["check"] for row in report["resolved"]], ["Site B optics"])
        self.assertEqual(report["resolved"][0]["current_observed_at"], "2026-12-20T04:04:30Z")
        self.assertIn("## Resolved", tracker.markdown(report))

    def test_stale_and_reused_observations_keep_optics_open(self):
        previous = snapshot("previous")
        followup = snapshot("recovered")
        for status, observed_at, expected in [
            ("pending", "2026-12-20T04:00:10Z", "Observation is stale"),
            ("pass", "2026-12-20T04:03:00Z", "No passing observation newer than the previous evaluation"),
        ]:
            with self.subTest(status=status):
                followup["checks"][1].update(status=status, observed_at=observed_at,
                                             reason="Observation is stale" if status == "pending" else "Matches")
                result = tracker.compare(previous, followup)
                self.assertEqual(result["status"], "keep_open")
                self.assertEqual(result["still_open"][0]["reason"], expected)
                self.assertEqual(result["resolved"], [])

    def test_regression_is_visible_alongside_recovery(self):
        followup = snapshot("recovered")
        followup["checks"][0].update(status="fail", reason="Differs from expectation", observed="idle")
        report = tracker.compare(snapshot("previous"), followup)
        self.assertEqual(report["status"], "regression")
        self.assertEqual([row["check"] for row in report["regressions"]], ["Site A routing neighbor"])
        self.assertEqual([row["check"] for row in report["resolved"]], ["Site B optics"])

    def test_baseline_drift_keeps_otherwise_healthy_restore_open(self):
        followup = snapshot("recovered")
        followup["report_changes"] = [{"report": "summary.json", "change": "modified"}]
        report = tracker.compare(snapshot("previous"), followup)
        self.assertEqual(report["status"], "keep_open")
        self.assertIn("Modified: summary.json", tracker.markdown(report))

    def test_rejects_mixed_out_of_order_and_changed_checks(self):
        previous = snapshot("previous")
        with self.assertRaisesRegex(ValueError, "out-of-order"):
            tracker.compare(previous, previous)
        with self.assertRaisesRegex(ValueError, "out-of-order"):
            tracker.compare(snapshot("recovered"), previous)
        for field, value in (("restored_at", "2026-12-20T04:00:01Z"),
                             ("approval_verdict_sha256", "a" * 64),
                             ("approved_baseline_sha256", "b" * 64)):
            with self.subTest(field=field), self.assertRaisesRegex(ValueError, "mixed evidence"):
                tracker.compare(previous, {**snapshot("recovered"), field: value})
        followup = snapshot("recovered")
        followup["checks"].pop()
        with self.assertRaisesRegex(ValueError, "site check names differ"):
            tracker.compare(previous, followup)
        followup = snapshot("recovered")
        followup["checks"][0].update(expected="idle", observed="idle")
        with self.assertRaisesRegex(ValueError, "expected value changed"):
            tracker.compare(previous, followup)

    def test_rejects_passing_check_with_invalid_observation(self):
        followup = snapshot("recovered")
        followup["checks"][1]["observed_at"] = "2026-12-20T04:05:01Z"
        with self.assertRaisesRegex(ValueError, "passing check contradicts"):
            tracker.compare(snapshot("previous"), followup)

    def test_verifier_failure_is_rejected(self):
        with patch.object(tracker.subprocess, "run", return_value=subprocess.CompletedProcess(
                [], 2, '{"error":"checksum mismatch"}', "")) as run:
            with self.assertRaisesRegex(ValueError, "offline verification failed.*checksum mismatch"):
                tracker.read_pack(Path("verifier.py"), EXAMPLES / "previous", "a" * 64)
        self.assertIn("--manifest-sha256", run.call_args.args[0])

    def test_cli_writes_both_exports_and_declines_nested_output(self):
        with tempfile.TemporaryDirectory() as temp:
            output = Path(temp) / "out"
            common = ["--verifier", "verifier.py", "--previous", str(EXAMPLES / "previous"),
                      "--followup", str(EXAMPLES / "recovered")]
            with patch.object(tracker, "read_pack", side_effect=[snapshot("previous"), snapshot("recovered")]):
                with contextlib.redirect_stdout(io.StringIO()) as stdout:
                    self.assertEqual(tracker.main([*common, "--output", str(output)]), 0)
                self.assertEqual(json.loads(stdout.getvalue()), json.loads((output / "followup.json").read_bytes()))
                self.assertIn("READY TO CLOSE", (output / "handoff.md").read_text())
            with contextlib.redirect_stdout(io.StringIO()) as stdout:
                self.assertEqual(tracker.main([*common, "--output", str(EXAMPLES / "previous" / "out")]), 2)
            self.assertIn("outside both input packs", json.loads(stdout.getvalue())["error"])

    def test_rejects_timestamps_without_offsets_and_normalizes_equivalent_times(self):
        for invalid in (None, "2026-12-20T04:03:00"):
            with self.subTest(invalid=invalid), self.assertRaisesRegex(ValueError, "UTC offset"):
                tracker.timestamp(invalid)
        self.assertEqual(tracker.timestamp("2026-12-20T04:03:00Z"),
                         tracker.timestamp("2026-12-20T05:03:00+01:00"))

    def test_rejects_duplicate_check_names(self):
        previous, followup = snapshot("previous"), snapshot("recovered")
        followup["checks"].append(followup["checks"][0])
        with self.assertRaisesRegex(ValueError, "duplicate site check: Site A routing neighbor"):
            tracker.compare(previous, followup)

    def test_verifier_accepts_open_and_filed_packs_but_rejects_inconsistent_status(self):
        for case, code in (("previous", 1), ("recovered", 0), ("recovered", 1)):
            with self.subTest(case=case, code=code):
                expected = snapshot(case)
                response = subprocess.CompletedProcess([], code, json.dumps(expected), "")
                with patch.object(tracker.subprocess, "run", return_value=response) as run:
                    if case == "recovered" and code == 1:
                        with self.assertRaisesRegex(ValueError, "inconsistent evidence-verifier status"):
                            tracker.read_pack(Path("verifier.py"), EXAMPLES / case)
                    else:
                        result = tracker.read_pack(Path("verifier.py"), EXAMPLES / case)
                        self.assertEqual(result, expected)
                    self.assertNotIn("--manifest-sha256", run.call_args.args[0])

    def test_failed_json_write_removes_partial_handoff(self):
        report = tracker.compare(snapshot("previous"), snapshot("recovered"))
        write_text = Path.write_text

        def fail_json(path, data, **kwargs):
            if path.name == "followup.json":
                raise OSError("simulated write failure")
            return write_text(path, data, **kwargs)

        with tempfile.TemporaryDirectory() as temp:
            output = Path(temp) / "out"
            with patch.object(Path, "write_text", fail_json):
                with self.assertRaisesRegex(OSError, "simulated write failure"):
                    tracker.write_outputs(output, report)
            self.assertFalse(output.exists())
