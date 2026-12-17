"""Compare verified evidence packs for successive snapshots of one cutover restore."""

import argparse
from datetime import datetime, timezone
from html import escape
import json
from pathlib import Path
import shutil
import subprocess
import sys


def timestamp(value):
    if not isinstance(value, str):
        raise ValueError("expected a timestamp with a UTC offset")
    parsed = datetime.fromisoformat(value[:-1] + "+00:00" if value.endswith("Z") else value)
    if parsed.utcoffset() is None:
        raise ValueError("expected a timestamp with a UTC offset")
    return parsed.astimezone(timezone.utc)


def read_pack(verifier, path, digest=None):
    command = [sys.executable, "-I", str(verifier.resolve()), "verify", "--pack", str(path)]
    if digest is not None:
        command.extend(["--manifest-sha256", digest])
    result = subprocess.run(command, capture_output=True, text=True, timeout=90, check=False)
    if result.returncode not in (0, 1):
        raise ValueError(f"{path}: offline verification failed: {(result.stdout or result.stderr).strip()}")
    verdict = json.loads(result.stdout)
    if verdict["status"] != ("ready_to_file" if result.returncode == 0 else "keep_open"):
        raise ValueError(f"{path}: inconsistent evidence-verifier status")
    return verdict


def indexed_checks(pack, restored, evaluated):
    indexed = {}
    for row in pack["checks"]:
        name = row["check"]
        if name in indexed:
            raise ValueError(f"duplicate site check: {name}")
        if row["status"] == "pass":
            seen = timestamp(row["observed_at"])
            if (not restored <= seen <= evaluated or type(row["observed"]) is not type(row["expected"])
                    or row["observed"] != row["expected"]):
                raise ValueError(f"{name}: passing check contradicts its observation")
        indexed[name] = row
    return indexed


def compare(before, after):
    restored = timestamp(before["restored_at"])
    if (restored != timestamp(after["restored_at"])
            or before["approval_verdict_sha256"] != after["approval_verdict_sha256"]
            or before["approved_baseline_sha256"] != after["approved_baseline_sha256"]):
        raise ValueError("mixed evidence packs: restore time or approval identity differs")
    before_at, after_at = timestamp(before["evaluated_at"]), timestamp(after["evaluated_at"])
    if not restored <= before_at < after_at:
        raise ValueError("out-of-order evidence packs: follow-up evaluation must be strictly later")
    previous = indexed_checks(before, restored, before_at)
    current = indexed_checks(after, restored, after_at)
    if previous.keys() != current.keys():
        raise ValueError("site check names differ between the packs")

    groups = {"resolved": [], "still_open": [], "regressions": [], "unchanged_passing": []}
    for name in sorted(previous):
        old, new = previous[name], current[name]
        if type(old["expected"]) is not type(new["expected"]) or old["expected"] != new["expected"]:
            raise ValueError(f"{name}: expected value changed between the packs")
        reason = new["reason"]
        if new["status"] == "pass":
            if old["status"] == "pass":
                group = "unchanged_passing"
            elif timestamp(new["observed_at"]) > before_at:
                group = "resolved"
            else:
                group, reason = "still_open", "No passing observation newer than the previous evaluation"
        else:
            group = "regressions" if old["status"] == "pass" else "still_open"
        groups[group].append({
            "check": name, "previous_status": old["status"], "current_status": new["status"],
            "reason": reason, "previous_observed_at": old["observed_at"],
            "current_observed_at": new["observed_at"], "expected": new["expected"], "observed": new["observed"],
        })

    changes = after["report_changes"]
    if groups["regressions"]:
        status = "regression"
    elif groups["still_open"] or changes:
        status = "keep_open"
    else:
        status = "ready_to_close"
    return {
        "status": status,
        "approval_verdict_sha256": after["approval_verdict_sha256"],
        "approved_baseline_sha256": after["approved_baseline_sha256"],
        "active_baseline_sha256": after["active_baseline_sha256"],
        "restored_at": restored.isoformat(),
        "previous_evaluated_at": before_at.isoformat(),
        "followup_evaluated_at": after_at.isoformat(),
        "report_changes": changes,
        **groups,
    }


def markdown(report):
    def safe(value):
        return "".join("\\" + char if char in "\\`*_{}[]|~" else char
                       for char in escape(" ".join(value.split()), quote=False))

    lines = ["# Cutover restore follow-up", "", f"**{report['status'].replace('_', ' ').upper()}**", "",
             f"- Restored at: {report['restored_at']}",
             f"- Previous evaluation: {report['previous_evaluated_at']}",
             f"- Follow-up evaluation: {report['followup_evaluated_at']}",
             f"- Approval verdict SHA-256: `{report['approval_verdict_sha256']}`"]
    for title, key in (("New regressions", "regressions"), ("Still open", "still_open"),
                       ("Resolved", "resolved"), ("Still passing", "unchanged_passing")):
        if report[key]:
            lines.extend(["", f"## {title}", ""])
            for item in report[key]:
                observed_at = item["current_observed_at"] or "unavailable"
                lines.append(f"- **{safe(item['check'])}**. {safe(item['reason'])}. "
                             f"Observation time: {safe(observed_at)}.")
    if report["report_changes"]:
        lines.extend(["", "## Active baseline changes", ""])
        lines.extend(f"- {safe(item['change'].title())}: {safe(item['report'])}"
                     for item in report["report_changes"])
    return "\n".join(lines) + "\n"


def write_outputs(output, report):
    output.mkdir()
    try:
        (output / "handoff.md").write_text(markdown(report), encoding="utf-8")
        (output / "followup.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    except OSError:
        shutil.rmtree(output)
        raise


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("previous", "followup", "verifier", "output"):
        parser.add_argument(f"--{name}", type=Path, required=True)
    parser.add_argument("--previous-manifest-sha256")
    parser.add_argument("--followup-manifest-sha256")
    args = parser.parse_args(argv)
    try:
        output = args.output.resolve()
        if output.exists() or any(output.is_relative_to(root.resolve()) for root in (args.previous, args.followup)):
            raise ValueError("output must be new and outside both input packs")
        before = read_pack(args.verifier, args.previous, args.previous_manifest_sha256)
        after = read_pack(args.verifier, args.followup, args.followup_manifest_sha256)
        report = compare(before, after)
        write_outputs(output, report)
    except (OSError, ValueError, TypeError, KeyError, RecursionError, subprocess.TimeoutExpired) as exc:
        print(json.dumps({"status": "invalid_evidence", "error": str(exc)}, indent=2))
        return 2
    print(json.dumps(report, indent=2))
    return int(report["status"] != "ready_to_close")


if __name__ == "__main__":
    raise SystemExit(main())
