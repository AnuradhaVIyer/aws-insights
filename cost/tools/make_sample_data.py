"""Builds the cost demo month files (cost-data-YYYY-MM.json) from synthetic FOCUS data.

The files use the same format as live data but with whole-dollar amounts and no real account data.
resource-splits.json and idle-resources.json in ../sample-data are maintained by hand. In manifest.json this
script updates first_month, regions and tags and leaves the other fields unchanged.
"""
import calendar
import json
import os
import random
import sys
import tempfile
from datetime import date

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "lambda"))
sys.path.insert(0, HERE)
import lambda_function as L  # noqa: E402
import make_sample_focus_export as G  # noqa: E402

OUT = os.path.join(HERE, "..", "sample-data")
FIRST = date(2024, 7, 1)
LAST = date(2026, 9, 24)
TAG_KEYS = ["env", "cost-center"]

# Spend grows about 1.2 percent a month, and three services accelerate in the last two weeks so the
# "trending over pace" section has content.
def growth(day):
    return 0.80 + 0.0115 * (day - FIRST).days / 30.4


SURGES = {
    "AmazonEKS": (date(2026, 9, 14), 1.8),
    "AWSDataTransfer": (date(2026, 9, 15), 1.6),
    "AmazonCloudWatch": (date(2026, 9, 16), 2.2),
}


def months():
    d = FIRST
    while d <= LAST:
        yield d
        d = date(d.year + (d.month == 12), d.month % 12 + 1, 1)


def to_whole_dollars(month):
    for day in month["days"]:
        for svc in day["services"]:
            for cell in svc["breakdown"]:
                cell["BilledCost"] = int(round(cell["BilledCost"]))
            svc["breakdown"] = [c for c in svc["breakdown"] if c["BilledCost"]]
            svc["BilledCost"] = sum(c["BilledCost"] for c in svc["breakdown"])
        day["services"] = [s for s in day["services"] if s["BilledCost"]]
        day["BilledCost"] = sum(s["BilledCost"] for s in day["services"])
    return month


def main():
    os.makedirs(OUT, exist_ok=True)
    rng = random.Random(7)
    regions, tag_values = set(), {k: set() for k in TAG_KEYS}
    with tempfile.TemporaryDirectory() as tmp:
        for start in months():
            last_day = min(date(start.year, start.month, calendar.monthrange(start.year, start.month)[1]), LAST)
            path = G.write_period(tmp, "focus-daily", start, last_day, rng, "123456789012", growth, SURGES)
            import csv
            import gzip
            with gzip.open(path, "rt", encoding="utf-8", newline="") as fh:
                rows = list(csv.DictReader(fh))
            period = f"{start:%Y-%m}"
            agg = L.aggregate_period(rows, period, TAG_KEYS, None, set(), "9999-12-31")
            regions |= agg["regions"]
            for k in TAG_KEYS:
                tag_values[k] |= agg["tag_values"][k]
            month = to_whole_dollars(L.build_month(period, agg, TAG_KEYS, "demo"))
            with open(os.path.join(OUT, f"cost-data-{period}.json"), "w", encoding="utf-8") as fh:
                json.dump(month, fh, separators=(",", ":"), ensure_ascii=False)
            print(period, sum(d["BilledCost"] for d in month["days"]))

    manifest_path = os.path.join(OUT, "manifest.json")
    with open(manifest_path, encoding="utf-8") as fh:
        manifest = json.load(fh)
    manifest["first_month"] = f"{FIRST:%Y-%m}"
    manifest["regions"] = sorted(regions)
    manifest["tags"] = {k: sorted(tag_values[k] | {L.UNTAGGED}) for k in TAG_KEYS}
    with open(manifest_path, "w", encoding="utf-8") as fh:
        json.dump(manifest, fh, indent=2)


if __name__ == "__main__":
    main()
