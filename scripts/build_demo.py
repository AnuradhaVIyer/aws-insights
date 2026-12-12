#!/usr/bin/env python3
"""Builds the public demo repository content from the main repository.

Copies both dashboards and both sample-data sets, plus the overview page, the series page, and the README and the licence, into the
target folder, after validating that nothing private is included. Everything is copied every time;
use `git status` in the demo repository to see what changed.

Usage:
    python scripts/build_demo.py --out ../aws-insights-demo
    python scripts/build_demo.py --check
"""
import argparse
import json
import re
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

FILES = [
    (ROOT / "cost/dashboard/cost-dashboard.html", "cost-dashboard.html"),
    (ROOT / "security/dashboard/security-dashboard.html", "security-dashboard.html"),
    (ROOT / "overview/index.html", "index.html"),
    (ROOT / "demo/series.html", "series.html"),
    (ROOT / "demo/README.md", "README.md"),
    (ROOT / "LICENSE", "LICENSE"),
]
TREES = [
    (ROOT / "cost/sample-data", "data/cost"),
    (ROOT / "security/sample-data", "data/security"),
]

TWELVE_DIGITS = re.compile(r"(?<!\d)\d{12}(?!\d)")
ALLOWED_IDS = re.compile(r"1234567800\d\d|123456789012")
ARN = re.compile(r"arn:aws[a-z-]*:")
EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")


def month_range(first, last):
    y, m = int(first[:4]), int(first[5:7])
    ly, lm = int(last[:4]), int(last[5:7])
    while (y, m) <= (ly, lm):
        yield f"{y:04d}-{m:02d}"
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)


def validate():
    errors = []
    cost = ROOT / "cost/sample-data"
    try:
        manifest = json.loads((cost / "manifest.json").read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return [f"cost manifest unreadable: {exc}"]
    if manifest.get("source") != "demo":
        errors.append("cost manifest source must be 'demo'")
    for period in month_range(manifest["first_month"], manifest["last_available_date"][:7]):
        path = cost / f"cost-data-{period}.json"
        if not path.exists():
            errors.append(f"missing cost month file: {path.name}")
            continue
        if json.loads(path.read_text(encoding="utf-8")).get("source") != "demo":
            errors.append(f"{path.name} source must be 'demo'")
    for name in ("resource-splits.json", "idle-resources.json"):
        if not (cost / name).exists():
            errors.append(f"missing cost file: {name}")

    sec = ROOT / "security/sample-data"
    try:
        smanifest = json.loads((sec / "security-manifest.json").read_text(encoding="utf-8"))
        if not (sec / smanifest["latest"]).exists():
            errors.append(f"missing security scan file: {smanifest['latest']}")
        if smanifest.get("source") != "demo":
            errors.append("security manifest source must be 'demo'")
        if not str(smanifest.get("organization", "")).startswith("Sample"):
            errors.append("security manifest organization must start with 'Sample'")
    except (OSError, ValueError, KeyError) as exc:
        errors.append(f"security manifest problem: {exc}")

    for pillar in ("cost", "security"):
        path = ROOT / pillar / "sample-data" / "summary.json"
        try:
            summary = json.loads(path.read_text(encoding="utf-8"))
            if summary.get("source") != "demo":
                errors.append(f"{pillar} summary source must be 'demo'")
            if summary.get("score") is None:
                errors.append(f"{pillar} summary has no score")
        except (OSError, ValueError) as exc:
            errors.append(f"{pillar} summary.json unreadable: {exc}")

    sources = [src for src, _ in FILES] + [p for tree, _ in TREES for p in tree.rglob("*") if p.is_file()]
    for path in sources:
        if not path.exists():
            errors.append(f"missing source file: {path.relative_to(ROOT)}")
            continue
        text = path.read_text(encoding="utf-8", errors="ignore")
        bad_ids = {m for m in TWELVE_DIGITS.findall(text) if not ALLOWED_IDS.fullmatch(m)}
        if bad_ids:
            errors.append(f"{path.relative_to(ROOT)}: possible real account ID {sorted(bad_ids)[:3]}")
        if path.suffix == ".json" and ARN.search(text):
            errors.append(f"{path.relative_to(ROOT)}: contains an ARN")
        if path.suffix == ".json" and EMAIL.search(text):
            errors.append(f"{path.relative_to(ROOT)}: contains an email address")
    return errors


def release_label():
    try:
        out = subprocess.run(["git", "-C", str(ROOT), "describe", "--tags", "--always", "--dirty"],
                             capture_output=True, text=True, check=True)
        return out.stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return "untagged"


def build(out):
    out.mkdir(parents=True, exist_ok=True)
    for item in out.iterdir():
        if item.name == ".git":
            continue
        shutil.rmtree(item) if item.is_dir() else item.unlink()
    for src, name in FILES:
        shutil.copy2(src, out / name)
    for tree, name in TREES:
        shutil.copytree(tree, out / name)
    (out / ".nojekyll").write_text("", encoding="utf-8")
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    (out / "DEMO_VERSION.txt").write_text(f"Release: {release_label()}\nBuilt: {stamp}\n", encoding="utf-8")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", default=str(ROOT / "build" / "demo"), help="demo repository folder")
    ap.add_argument("--check", action="store_true", help="validate only, copy nothing")
    args = ap.parse_args()

    errors = validate()
    if errors:
        print("Validation failed:")
        for e in errors:
            print(f"  - {e}")
        return 1
    print("Validation passed.")
    if args.check:
        return 0

    out = Path(args.out).resolve()
    build(out)
    print(f"Demo built in {out}")
    if (out / ".git").exists():
        status = subprocess.run(["git", "-C", str(out), "status", "--short"], capture_output=True, text=True)
        print("\nChanges in the demo repository:")
        print(status.stdout.rstrip() or "  none")
    return 0


if __name__ == "__main__":
    sys.exit(main())
