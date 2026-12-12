"""Writes a synthetic FOCUS Data Export (CSV, gzip) in the S3 folder layout used by AWS Data Exports

The files use the same format as live data but with whole-dollar amounts and no real account data.
resource-splits.json and idle-resources.json in ../sample-data are maintained by hand. In manifest.json this
script updates first_month, regions and tags and leaves the other fields unchanged. It also writes summary.json
and credits.json.
"""
import calendar
import json
import os
import random
import sys
import tempfile
from datetime import date, timedelta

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
                cell["charges"] = int(round(cell["charges"]))
                cell["credits"] = int(round(cell["credits"]))
                cell["BilledCost"] = cell["charges"] + cell["credits"]
            svc["breakdown"] = [c for c in svc["breakdown"] if c["charges"] or c["credits"]]
            svc.update(L.totals(svc["breakdown"]))
        day["services"] = [s for s in day["services"] if s["charges"] or s["credits"]]
        day.update(L.totals(day["services"]))
    return month

DEMO_CREDITS = [{"type": "Promotional", "description": "Sample nonprofit credits", "initial": 5000.0,
                 "remaining": 2400.0, "ends_on": "2027-03-31", "currency": "USD"}]
def main():
    os.makedirs(OUT, exist_ok=True)
    rng = random.Random(7)
    regions, tag_values = set(), {k: set() for k in TAG_KEYS}
    aggs = {}
    with tempfile.TemporaryDirectory() as tmp:
        for start in months():
            last_day = min(date(start.year, start.month, calendar.monthrange(start.year, start.month)[1]), LAST)
            path = G.write_period(tmp, "focus-daily", start, last_day, rng, "123456789012", growth, SURGES, credit_share=0.10)
            import csv
            import gzip
            with gzip.open(path, "rt", encoding="utf-8", newline="") as fh:
                rows = list(csv.DictReader(fh))
            period = f"{start:%Y-%m}"
            agg = L.aggregate_period(rows, period, TAG_KEYS, None, set(), "9999-12-31")
            aggs[period] = agg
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
    manifest["organization"] = "Sample Organization"
    manifest["account_id"] = "123456780001"
    manifest["first_month"] = f"{FIRST:%Y-%m}"
    manifest["regions"] = sorted(regions)
    manifest["tags"] = {k: sorted(tag_values[k] | {L.UNTAGGED}) for k in TAG_KEYS}
    with open(manifest_path, "w", encoding="utf-8") as fh:
        json.dump(manifest, fh, indent=2)

    with open(os.path.join(OUT, "idle-resources.json"), encoding="utf-8") as fh:
        idle_total = sum(r["monthly_cost_estimate"] for r in json.load(fh)["resources"])
    summary = L.build_cost_summary(aggs, manifest["last_available_date"], manifest["budget_monthly"], TAG_KEYS, idle_total, "demo", organization=manifest["organization"], account_id=manifest["account_id"])
    with open(os.path.join(OUT, "summary.json"), "w", encoding="utf-8") as fh:
        json.dump(summary, fh, indent=1)
    
    snaps = [{"date": (LAST - timedelta(days=k)).isoformat(), "balance": 2400 + 15 * k} for k in range(30, 0, -1)]
    credits = L.build_credits(DEMO_CREDITS, {"snapshots": snaps}, aggs, manifest["last_available_date"], LAST)
    credits["generated_at"] = "2026-09-24T02:00:00+00:00"
    credits["source"] = "demo"
    with open(os.path.join(OUT, "credits.json"), "w", encoding="utf-8") as fh:
        json.dump(credits, fh, indent=1)
    
    print("cost score", summary["score"], summary["headline"], [b["value"] for b in summary["breakdown"]])


if __name__ == "__main__":
    main()
