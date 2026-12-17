"""Rebuild and compare fictional packs using the released restore toolchain."""

import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import sys

TRACKER = Path(__file__).resolve().parents[1] / "tracker.py"


def run(script, *args, code=0):
    result = subprocess.run([sys.executable, str(script), *map(str, args)],
                            capture_output=True, text=True, check=False)
    if result.returncode != code:
        raise RuntimeError(f"{script.name}: expected {code}, got {result.returncode}\n"
                           f"{result.stdout}\n{result.stderr}")
    return result.stdout


def demo(args):
    reconciler = args.reconciler.resolve()
    root = args.output
    root.mkdir()
    replay = root / "restore-replay"
    run(reconciler.parent / "examples" / "two_site.py", "--analyzer", args.analyzer,
        "--gate", args.gate, "--evaluator", args.evaluator, "--output", replay)
    expected = args.analyzer.resolve().parent / "examples" / "label-only" / "restore" / "restored-baseline"
    approval = replay / "decision" / "verdict.json"
    packs = root / "packs"
    packs.mkdir()
    previous = packs / "previous"
    run(args.verifier, "build", "--approval", approval, "--reconciliation",
        replay / "reports" / "stale" / "verdict.json", "--output", previous, code=1)

    cases = [
        ("recovered", "established", "2026-12-20T04:04:30Z", "2026-12-20T04:00:00Z", 0),
        ("stale", "established", "2026-12-20T04:00:10Z", "2026-12-20T04:00:00Z", 1),
        ("regression", "idle", "2026-12-20T04:04:30Z", "2026-12-20T04:00:00Z", 1),
        ("mixed", "established", "2026-12-20T04:04:30Z", "2026-12-20T04:00:01Z", 0),
    ]
    for name, routing, optics_at, restored, code in cases:
        observation = root / f"{name}-observations.json"
        observation.write_text(json.dumps({
            "site_a_bgp": {"value": routing, "observed_at": "2026-12-20T04:04:15Z"},
            "site_b_optics": {"value": "up", "observed_at": optics_at},
        }), encoding="utf-8")
        decision = root / f"{name}-reconciliation"
        run(reconciler, "--approval", approval, "--expected", expected, "--active", replay / "active",
            "--rules", reconciler.parent / "examples" / "rules.json", "--observations", observation,
            "--evaluator", args.evaluator, "--restored-at", restored, "--at", "2026-12-20T04:05:00Z",
            "--output", decision, code=code)
        run(args.verifier, "build", "--approval", approval, "--reconciliation", decision / "verdict.json",
            "--output", packs / name, code=code)

    for name in ("previous", "recovered"):
        sample = Path(__file__).resolve().parent / name
        assert {path.name: path.read_bytes() for path in sample.iterdir()} == {
            path.name: path.read_bytes() for path in (packs / name).iterdir()
        }, name

    reports = root / "reports"
    reports.mkdir()
    for name, code, status in [
        ("recovered", 0, "ready_to_close"), ("stale", 1, "keep_open"), ("regression", 1, "regression"),
        ("mixed", 2, "invalid_evidence"), ("out-of-order", 2, "invalid_evidence"),
    ]:
        earlier, later = ((packs / "recovered", previous) if name == "out-of-order"
                          else (previous, packs / name))
        output = reports / name
        stdout = run(TRACKER, "--verifier", args.verifier, "--previous", earlier, "--followup", later,
                     "--previous-manifest-sha256", hashlib.sha256((earlier / "SHA256SUMS").read_bytes()).hexdigest(),
                     "--followup-manifest-sha256", hashlib.sha256((later / "SHA256SUMS").read_bytes()).hexdigest(),
                     "--output", output, code=code)
        report = json.loads(stdout)
        assert report["status"] == status, name
        if code == 2:
            expected_error = "mixed evidence packs" if name == "mixed" else "out-of-order evidence packs"
            assert expected_error in report["error"] and not output.exists(), name
            (reports / f"{name}.json").write_text(stdout, encoding="utf-8")
        else:
            handoff = (output / "handoff.md").read_text(encoding="utf-8")
            assert report == json.loads((output / "followup.json").read_bytes()), name
            if name == "stale":
                assert [(item["check"], item["reason"]) for item in report["still_open"]] == [
                    ("Site B optics", "Observation is stale")
                ], name
                assert "Site B optics**. Observation is stale." in handoff, name
            else:
                assert [item["check"] for item in report["resolved"]] == ["Site B optics"], name
                assert "Site B optics**. Matches expectation." in handoff, name
            if name == "regression":
                assert [(item["check"], item["observed"]) for item in report["regressions"]] == [
                    ("Site A routing neighbor", "idle")
                ], name
                assert "## New regressions" in handoff and "Site A routing neighbor" in handoff, name
        print(f"{name}: {status} (exit {code})")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("verifier", "reconciler", "analyzer", "gate", "evaluator", "output"):
        parser.add_argument(f"--{name}", required=True, type=Path)
    demo(parser.parse_args())
