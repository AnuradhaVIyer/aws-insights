"""Generates the sample JSON files for the dashboard demo using the same report builder as the Lambda."""
import json
import os
import sys
from datetime import date, timedelta

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "lambda"))
import lambda_function as L  # noqa: E402

TODAY = date(2026, 10, 4)
OUT = os.path.join(HERE, "..", "sample-data")

ACCOUNT = {"id": "123456780001", "name": "Sample Organization"}
FAIL = {3: 6, 6: 1, 8: 2, 12: 1, 15: 2, 17: 2, 19: 4, 20: 1, 22: 3, 28: 1, 31: 1}
NA = {24, 26, 29}
FIXED = [
    (5, "2026-09-12"),
    (2, "2026-09-18"),
    (10, "2026-09-26"),
    (14, "2026-09-30"),
    (18, "2026-10-01"),
    (13, "2026-10-02"),
]

BASE = {
    3: "svc-deploy", 6: "acme-public-assets", 8: "us-east-1:sg-0a1b2c", 12: "us-east-1:vpc-0d1e2f",
    15: "us-east-1:vpc-0a1b2c", 17: "acme-logs", 19: "us-east-1:/aws/lambda/fn", 20: "no budgets defined",
    22: "us-east-1:i-0a1b2c3d4e5f", 24: "us-east-1:orders-table", 26: "us-east-1:orders-webhook",
    28: "eu-central-1", 31: "us-east-1:acme-public-alb",
}

# The 12-week series this demo accompanies (titles from the published outline). Used by the demo only; the
# Lambda does not write it. "gaps" lists topics from each weekly post that have no dashboard check yet.
SERIES = [
    (1, "New AWS Account Setup", [1, 2, 20, 21], ["AWS Organizations and service control policies"]),
    (2, "S3 Security", [6, 7, 17], ["Versioning", "Access logging and Object Lock"]),
    (3, "IAM Deep Dive", [3, 4, 5, 18], ["Permission boundaries", "Service control policies", "IAM Access Analyzer"]),
    (4, "VPC and Networking", [8, 12, 15], ["Network ACLs", "Public and private subnet layout", "NAT Gateway", "VPC endpoints and PrivateLink"]),
    (5, "EC2 Security", [8, 22, 23], ["Key pair handling", "Patch management with Systems Manager", "AMI hardening"]),
    (6, "Databases and Secrets Manager", [9, 11], ["RDS encryption in transit (SSL)", "Secrets Manager rotation", "Least-privilege database users"]),
    (7, "DynamoDB Security", [14, 24], ["AWS-owned versus customer-managed keys", "LeadingKeys row-level access", "VPC endpoints for DynamoDB"]),
    (8, "Lambda Security", [25, 26], ["Environment variable encryption", "VPC configuration", "Code signing", "X-Ray tracing"]),
    (9, "CloudWatch and Logging", [10, 13, 19], ["Metric filters and alarms", "Anomaly detection"]),
    (10, "AWS Config and Compliance", [16, 27], ["Managed rules", "Conformance packs", "Automated remediation"]),
    (11, "GuardDuty and Threat Detection", [28, 29], ["Automated response with EventBridge", "Custom threat intelligence lists"]),
    (12, "Security Hub and WAF", [30, 31], ["Security Hub standards enabled", "Shield Advanced", "Firewall Manager"]),
]


REGIONS = ["us-east-1", "eu-central-1", "ap-south-1"]


NAMES = {
    3: ["svc-deploy (key 1)", "ci-pipeline (key 1)", "backup-job (key 1)",
        "reports-app (key 1)", "priya.s (key 2)", "rahul.k (key 1)"],
    6: ["acme-public-assets"],
    8: ["us-east-1:sg-0a1b2c3d4e5f6a7b8", "eu-central-1:sg-09f8e7d6c5b4a3f21"],
    12: ["us-east-1:vpc-0d1e2f3a4b5c6d7e8"],
    15: ["us-east-1:vpc-0a1b2c3d4e5f6a7b8", "eu-central-1:vpc-0f9e8d7c6b5a43210"],
    17: ["acme-app-logs", "acme-donor-reports"],
    19: ["us-east-1:/aws/lambda/send-receipts", "eu-central-1:/aws/lambda/resize-images",
         "ap-south-1:/aws/lambda/nightly-backup", "us-east-1:/aws/apigateway/public-api"],
    20: ["no budgets defined"],
    22: ["us-east-1:i-0a1b2c3d4e5f6a7b8", "eu-central-1:i-07c8d9e0f1a2b3c4d",
         "ap-south-1:i-0b5c6d7e8f9a0b1c2"],
    31: ["us-east-1:acme-public-alb"],
}


def fake_ids(cid, n):
    if cid in NAMES:
        return NAMES[cid][:n]
    if BASE.get(cid) in REGIONS:
        return [BASE[cid]] * n
    ids = []
    for i in range(n):
        base = BASE.get(cid, "resource")
        if base.startswith("us-east-1:"):
            base = REGIONS[i % len(REGIONS)] + base[len("us-east-1"):]
        ids.append(f"{base}-{i + 1:02d}")
    return ids


def results():
    res = {}
    for cid in L.CHECKS:
        n = FAIL.get(cid, 0)
        if cid in NA:
            res[cid] = {"status": "na", "count": 0, "resources": [], "error": None}
            continue
        res[cid] = {"status": "fail" if n else "pass", "count": n, "resources": fake_ids(cid, min(n, 25)), "error": None}
    return {ACCOUNT["id"]: res}


def previous_report():
    findings = []
    for cid, n in FAIL.items():
        age = 7 * (cid % 9 + 1)
        findings.append({
            "check_id": cid, "account_id": ACCOUNT["id"], "status": "open", "resources": n, "resource_ids": [],
            "first_seen": (TODAY - timedelta(days=age)).isoformat(), "fixed_on": None,
        })
    for cid, fixed_on in FIXED:
        findings.append({
            "check_id": cid, "account_id": ACCOUNT["id"], "status": "fixed", "resources": 0, "resource_ids": [],
            "first_seen": "2026-08-20", "fixed_on": fixed_on,
        })
    return {"findings": findings}


def main():
    os.makedirs(OUT, exist_ok=True)
    report = L.build_report("Sample Organization", [ACCOUNT], results(), previous_report(), TODAY)
    report["generated_at"] = "2026-10-04T02:00:00+00:00"
    report["series"] = [
        {"week": w, "title": t, "check_ids": ids, "gaps": gaps} for w, t, ids, gaps in SERIES
    ]
    assert {i for _, _, ids, _ in SERIES for i in ids} == set(L.CHECKS), "every check must appear in at least one week"
    filename = f"security-{TODAY.isoformat()}.json"
    s = report["summary"]

    score_offsets = [22, 21, 19, 17, 17, 13, 11, 9, 8, 5, 2, 0]
    open_offsets = [14, 13, 12, 11, 10, 8, 7, 6, 4, 3, 1, 0]
    crit_offsets = [3, 3, 3, 2, 2, 2, 1, 1, 1, 1, 0, 0]
    high_offsets = [5, 5, 4, 4, 4, 3, 3, 2, 2, 1, 1, 0]
    history = []
    for i in range(12):
        d = TODAY - timedelta(days=7 * (11 - i))
        history.append({
            "date": d.isoformat(),
            "score": s["score"] - score_offsets[i],
            "open": s["open"] + open_offsets[i],
            "critical": s["critical"] + crit_offsets[i],
            "high": s["high"] + high_offsets[i],
            "v": L.SCORING_VERSION,
        })

    manifest = L.update_manifest(None, report, filename)
    manifest["source"] = "demo"
    manifest["history"] = history
    manifest["scans"] = [{"date": h["date"], "file": f"security-{h['date']}.json"} for h in history]

    for old in os.listdir(OUT):
        if old.startswith("security-"):
            os.remove(os.path.join(OUT, old))
    with open(os.path.join(OUT, filename), "w", encoding="utf-8") as fh:
        json.dump(report, fh, indent=1)
    with open(os.path.join(OUT, "security-manifest.json"), "w", encoding="utf-8") as fh:
        json.dump(manifest, fh, indent=1)
    with open(os.path.join(OUT, "summary.json"), "w", encoding="utf-8") as fh:
        json.dump(L.build_summary(report, source="demo"), fh, indent=1)
    names = {2: "dev-user", 5: "password policy below baseline", 10: "no multi-region trail",
             13: "us-east-1:management-trail", 14: "us-east-1:orders-key",
             18: "user ops-user (AdministratorAccess)"}
    fixed = [{"check_id": cid, "account_id": ACCOUNT["id"], "resource": names[cid],
              "open_since": "2026-08-20", "fixed_on": fixed_on} for cid, fixed_on in FIXED]
    with open(os.path.join(OUT, "history.json"), "w", encoding="utf-8") as fh:
        json.dump({"open": {}, "fixed": fixed}, fh, indent=1)
    print(f"score {s['score']}, open {s['open']}, critical {s['critical']}, high {s['high']}, fixed {s['fixed_recent']}")


if __name__ == "__main__":
    main()
