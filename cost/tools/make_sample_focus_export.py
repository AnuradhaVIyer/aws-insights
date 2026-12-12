"""Writes a synthetic FOCUS 1.2 Data Export (CSV, gzip) in the S3 folder layout used by AWS Data Exports.

Used to test the Lambda before a real export has been delivered. Contains no real account data.
"""
import argparse
import calendar
import csv
import gzip
import json
import os
import random
from datetime import date, timedelta

HEADER = [
    "BillingAccountId", "SubAccountId", "ChargePeriodStart", "ChargePeriodEnd", "ChargeCategory", "ChargeDescription",
    "ServiceName", "ServiceCategory", "RegionId", "RegionName", "BilledCost", "BillingCurrency", "Tags",
    "x_ServiceCode", "x_UsageType",
]

# service name, category, service code, daily base, [(usage type, description, share)]
SERVICES = [
    ("Amazon Elastic Compute Cloud", "Compute", "AmazonEC2", 150, [
        ("BoxUsage:m5.large", "m5.large instance hours", 0.45), ("BoxUsage:t3.micro", "t3.micro instance hours", 0.30),
        ("EBS:VolumeUsage.gp3", "EBS gp3 storage", 0.25)]),
    ("Amazon Relational Database Service", "Databases", "AmazonRDS", 70, [
        ("InstanceUsage:db.r5.large", "db.r5.large hours", 0.55), ("RDS:StorageUsage", "RDS storage", 0.30),
        ("ChargedBackupUsage", "RDS backup storage", 0.15)]),
    ("Amazon Simple Storage Service", "Storage", "AmazonS3", 40, [
        ("TimedStorage-ByteHrs", "S3 standard storage", 0.60), ("Requests-Tier1", "S3 requests", 0.25),
        ("DataTransfer-Out-Bytes", "S3 data transfer", 0.15)]),
    ("Amazon Elastic Kubernetes Service", "Compute", "AmazonEKS", 45, [
        ("AmazonEKS-Hours:perCluster", "EKS cluster hours", 0.40), ("BoxUsage:m5.xlarge", "worker nodes", 0.45),
        ("LoadBalancerUsage", "load balancers", 0.15)]),
    ("AmazonCloudWatch", "Management and Governance", "AmazonCloudWatch", 22, [
        ("MetricMonitorUsage", "metrics", 0.50), ("DataProcessing-Bytes", "log ingestion", 0.35),
        ("AlarmMonitorUsage", "alarms", 0.15)]),
    ("AWS Data Transfer", "Networking", "AWSDataTransfer", 20, [
        ("DataTransfer-Regional-Bytes", "inter-region transfer", 0.55), ("DataTransfer-Out-Bytes", "internet egress", 0.45)]),
    ("Amazon EC2 Container Registry (ECR)", "Containers", "AmazonECR", 8, [
        ("TimedStorage-ByteHrs", "ECR storage", 0.70), ("DataTransfer-Out-Bytes", "ECR data transfer", 0.30)]),
    ("AWS Secrets Manager", "Security", "AWSSecretsManager", 4, [
        ("AWSSecretsManager-Secrets", "secrets", 0.80), ("AWSSecretsManager-APIRequest", "API calls", 0.20)]),
]
REGIONS = [("us-east-1", "US East (N. Virginia)", 0.55), ("eu-central-1", "Europe (Frankfurt)", 0.30), ("ap-south-1", "Asia Pacific (Mumbai)", 0.15)]
TAGS = [
    {"user_env": "prod", "user_cost-center": "cc-101-engineering"},
    {"user_env": "prod", "user_cost-center": "cc-204-data-platform"},
    {"user_env": "staging", "user_cost-center": "cc-101-engineering"},
    {"user_env": "dev", "user_cost-center": "cc-309-shared-services"},
    {"user_env": "prod"},
    {"user_cost-center": "cc-204-data-platform"},
    {},
]
# The last three sets are untagged for cost-center only, for env only, and for both
TAG_WEIGHTS = [0.30, 0.22, 0.12, 0.12, 0.08, 0.08, 0.08]


def month_start(d, back):
    y, m = d.year, d.month - back
    while m <= 0:
        y, m = y - 1, m + 12
    return date(y, m, 1)


def write_period(root, name, period_start, last_day, rng, account, growth=None, surges=None, credit_share=0.0):
    folder = os.path.join(root, name, "data", f"BILLING_PERIOD={period_start:%Y-%m}")
    os.makedirs(folder, exist_ok=True)
    path = os.path.join(folder, f"{name}-00001.csv.gz")
    days = calendar.monthrange(period_start.year, period_start.month)[1]
    with gzip.open(path, "wt", encoding="utf-8", newline="") as fh:
        writer = csv.writer(fh)
        writer.writerow(HEADER)
        for i in range(days):
            day = period_start + timedelta(days=i)
            if day > last_day:
                break
            weekend = 0.8 if day.weekday() >= 5 else 1.0
            for svc, cat, code, base, usages in SERVICES:
                svc_day = 0.0
                for region, region_name, rshare in REGIONS:
                    for tags, tshare in zip(TAGS, TAG_WEIGHTS):
                        for usage, desc, ushare in usages:
                            cost = base * weekend * rshare * tshare * ushare * rng.uniform(0.85, 1.15)
                            if growth:
                                cost *= growth(day)
                            if surges and code in surges and day >= surges[code][0]:
                                cost *= surges[code][1]
                            svc_day += cost
                            writer.writerow([
                                account, account, f"{day.isoformat()}T00:00:00Z", f"{(day + timedelta(days=1)).isoformat()}T00:00:00Z",
                                "Usage", desc, svc, cat, region, region_name, f"{cost:.6f}", "USD",
                                json.dumps(tags) if tags else "", code, usage,
                            ])
                if credit_share:
                    writer.writerow([
                        account, account, f"{day.isoformat()}T00:00:00Z", f"{(day + timedelta(days=1)).isoformat()}T00:00:00Z",
                        "Credit", "Promotional credit applied", svc, cat, "us-east-1", "US East (N. Virginia)",
                        f"{-svc_day * credit_share:.6f}", "USD", "", code, "",
                    ])
    return path


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="sample-export")
    ap.add_argument("--prefix", default="cost-exports")
    ap.add_argument("--name", default="focus-daily")
    ap.add_argument("--months", type=int, default=2)
    ap.add_argument("--today", default=date.today().isoformat())
    ap.add_argument("--account", default="123456789012")
    ap.add_argument("--credit-share", type=float, default=0.0, help="Adds credit rows worth this share of each service's daily cost")
    args = ap.parse_args()
    today = date.fromisoformat(args.today)
    rng = random.Random(42)
    root = os.path.join(args.out, args.prefix)
    for back in range(args.months - 1, -1, -1):
        start = month_start(today, back)
        print(write_period(root, args.name, start, today, rng, args.account, credit_share=args.credit_share))


if __name__ == "__main__":
    main()
