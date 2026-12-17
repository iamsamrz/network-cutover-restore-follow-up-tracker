# Network Cutover Restore Follow-up Tracker

[![Tests](https://github.com/iamsamrz/network-cutover-restore-follow-up-tracker/actions/workflows/tests.yml/badge.svg?branch=main)](https://github.com/iamsamrz/network-cutover-restore-follow-up-tracker/actions/workflows/tests.yml)
[![Latest release](https://img.shields.io/github/v/release/iamsamrz/network-cutover-restore-follow-up-tracker)](https://github.com/iamsamrz/network-cutover-restore-follow-up-tracker/releases/latest)
[![MIT license](https://img.shields.io/badge/license-MIT-blue)](LICENSE)
[![Python 3.9+](https://img.shields.io/badge/python-3.9%2B-blue)](#quick-start)

Compare two snapshots of the same approved restore. The [Restore Reconciler](https://github.com/iamsamrz/network-cutover-restore-reconciler) evaluates each snapshot. The tracker verifies both saved [Restore Evidence Packs](https://github.com/iamsamrz/network-cutover-restore-evidence-pack) and reports what recovered, what remains open, and what regressed.

## Quick start

From this checkout with Python 3.9 or later, fetch the released evidence verifier and compare the bundled fictional two-site packs:

```bash
tools=$(mktemp -d)
git clone --depth 1 --branch v1.0.0 https://github.com/iamsamrz/network-cutover-restore-evidence-pack.git "$tools/evidence"
python3 tracker.py --verifier "$tools/evidence/evidence_pack.py" \
  --previous examples/previous --followup examples/recovered --output demo-followup
cat demo-followup/handoff.md
```

| Two-site case | Tracker verdict | Exit |
| --- | --- | --- |
| Site B optics passes with a new observation | READY TO CLOSE | 0 |
| Site B optics remains stale | KEEP OPEN, with the stale reason | 1 |
| Site A routing neighbor fails while Site B recovers | REGRESSION, naming both changes | 1 |
| Packs describe different restores or evaluations arrive out of order | INVALID EVIDENCE | 2 |

Valid comparisons write `handoff.md` and `followup.json` to a new directory. Invalid evidence yields a JSON diagnostic on stdout and creates no output directory.

## Comparison rules

- Both packs must verify and share the same approval digest, approved baseline fingerprint, and recorded restore time. The follow-up evaluation must be strictly later.
- The check names and expected values must match. A previously open check requires a passing observation newer than the previous evaluation to count as resolved.
- A previously passing check that becomes pending or failing is a regression. Active baseline drift also prevents closeout and appears in the handoff.
- Use a trusted, pinned verifier. If you recorded the manifest digests independently, supply them with `--previous-manifest-sha256` and `--followup-manifest-sha256`. The comparison runs offline once the verifier and packs are available.

Run unit tests with `python3 -m unittest discover -s tests -v`. GitHub Actions rebuilds the bundled samples and verifies all five two-site cases against released dependencies.

CI requires at least 95% combined line and branch coverage for the tracker. To check it locally with Python 3.14:

```bash
python -m pip install coverage==7.15.4
python -m coverage run --branch --source=tracker -m unittest discover -s tests -v
python -m coverage json -o coverage.json
python -c 'import json; raise SystemExit(json.load(open("coverage.json"))["totals"]["percent_covered"] < 95)'
```

[Changelog](CHANGELOG.md)
