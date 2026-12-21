"""Cost data builder.

Runs in the organization's AWS account using its Lambda execution role. It reads the
account's AWS Data Exports (FOCUS 1.2) from S3, builds the JSON files read by the
dashboard, and writes them into the dashboard bucket. It uses S3 reads only for cost
data, so no Cost Explorer API charges apply, and it makes no AI calls. An optional scan
lists idle and unattached resources in the account.
"""
import calendar
import csv
import gzip
import io
import json
import os
import re
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError

SCHEMA_VERSION = "1.0"
BOTO_CFG = Config(retries={"max_attempts": 6, "mode": "standard"}, user_agent_extra="cost-meter/1.0")
UNTAGGED = "(untagged)"

SERVICES = [
    (("amazon elastic compute cloud", "amazonec2"), "EC2", "AmazonEC2", "🖥️", "#EDE9FE", "#7C3AED"),
    (("amazon relational database service", "amazonrds"), "RDS", "AmazonRDS", "🗄️", "#DCFCE7", "#16A34A"),
    (("amazon simple storage service", "amazons3"), "S3", "AmazonS3", "🪣", "#DBEAFE", "#2563EB"),
    (("amazon elastic kubernetes service", "amazoneks"), "EKS", "AmazonEKS", "☸️", "#FCE7F3", "#DB2777"),
    (("amazoncloudwatch", "amazon cloudwatch"), "CloudWatch", "AmazonCloudWatch", "📈", "#FEF3C7", "#D97706"),
    (("aws data transfer", "awsdatatransfer"), "Data Transfer", "AWSDataTransfer", "🔀", "#E0E7FF", "#4F46E5"),
    (("amazon ec2 container registry (ecr)", "amazon elastic container registry", "amazonecr"), "ECR", "AmazonECR", "📦", "#CFFAFE", "#0891B2"),
    (("aws secrets manager", "awssecretsmanager"), "Secrets Manager", "AWSSecretsManager", "🔐", "#FFE4E6", "#E11D48"),
    (("aws lambda", "awslambda"), "Lambda", "AWSLambda", "λ", "#FFEDD5", "#C2410C"),
    (("amazon dynamodb", "amazondynamodb"), "DynamoDB", "AmazonDynamoDB", "⚡", "#E0F2FE", "#0369A1"),
    (("amazon cloudfront", "amazoncloudfront"), "CloudFront", "AmazonCloudFront", "🌐", "#ECFCCB", "#4D7C0F"),
    (("amazon virtual private cloud", "amazonvpc"), "VPC", "AmazonVPC", "🕸️", "#F3E8FF", "#7E22CE"),
    (("elastic load balancing", "awselb"), "Load Balancing", "AWSELB", "⚖️", "#FAE8FF", "#A21CAF"),
    (("amazon route 53", "amazonroute53"), "Route 53", "AmazonRoute 53", "🧭", "#FEF9C3", "#A16207"),
    (("aws key management service", "awskms"), "KMS", "awskms", "🗝️", "#FFE4E6", "#BE123C"),
    (("amazon simple queue service", "awsqueueservice"), "SQS", "AWSQueueService", "📬", "#DCFCE7", "#15803D"),
    (("amazon simple notification service", "amazonsns"), "SNS", "AmazonSNS", "🔔", "#FFEDD5", "#9A3412"),
    (("aws config", "awsconfig"), "Config", "AWSConfig", "🧾", "#E0E7FF", "#4338CA"),
    (("aws cloudtrail", "awscloudtrail"), "CloudTrail", "AWSCloudTrail", "🔍", "#CFFAFE", "#0E7490"),
    (("amazon elasticache", "amazonelasticache"), "ElastiCache", "AmazonElastiCache", "🧠", "#FCE7F3", "#BE185D"),
    (("amazon opensearch service", "amazones"), "OpenSearch", "AmazonES", "🔎", "#DBEAFE", "#1D4ED8"),
    (("amazon bedrock", "amazonbedrock"), "Bedrock", "AmazonBedrock", "🪨", "#EDE9FE", "#6D28D9"),
    (("aws support (business)", "aws support (developer)", "aws support (enterprise)", "awssupportbusiness", "awssupportdeveloper", "awssupportenterprise"), "Support", "AWSSupport", "🛟", "#FEF3C7", "#B45309"),
]
PALETTE = [("#FEF9C3", "#A16207"), ("#ECFCCB", "#4D7C0F"), ("#FFEDD5", "#C2410C"),
           ("#F3E8FF", "#7E22CE"), ("#E0F2FE", "#0369A1"), ("#FAE8FF", "#A21CAF")]

EBS_PRICE = {"gp3": 0.08, "gp2": 0.10, "io1": 0.125, "io2": 0.125, "st1": 0.045, "sc1": 0.015, "standard": 0.05}
EIP_MONTHLY = 3.60
LB_MONTHLY = 16.20
MIN_SPEND = 1.0  # projected spend below this gives no score
MIN_PARTS = 2  # a score needs at least this many measurable parts

# ---------------------------------------------------------------- helpers

def r4(x):
    v = round(x, 4)
    return 0.0 if v == 0 else v


def totals(items):
    charges = r4(sum(i["charges"] for i in items))
    credits = r4(sum(i["credits"] for i in items))
    return {"charges": charges, "credits": credits, "BilledCost": r4(charges + credits)}

def now_utc():
    return datetime.now(timezone.utc)


def clean(value, limit=80):
    s = re.sub(r"[<>&\"'`]", "", str(value if value is not None else "")).replace("::", ":").strip()
    return s[:limit]


def norm_key(key):
    k = str(key).lower()
    for prefix in ("user_", "user:"):
        if k.startswith(prefix):
            k = k[len(prefix):]
    return k.replace("-", "_")


def client(creds, service, region=None):
    return boto3.session.Session(**(creds or {})).client(service, region_name=region, config=BOTO_CFG)


def s3_local():
    return boto3.client("s3", config=BOTO_CFG)


def get_json(s3, bucket, key):
    try:
        return json.loads(s3.get_object(Bucket=bucket, Key=key)["Body"].read())
    except ClientError as exc:
        if exc.response["Error"]["Code"] in ("NoSuchKey", "404"):
            return None
        raise


def put_json(s3, bucket, key, obj, acl=None):
    kwargs = {"ACL": acl} if acl else {}
    s3.put_object(
        Bucket=bucket, Key=key, Body=json.dumps(obj, separators=(",", ":"), ensure_ascii=False).encode("utf-8"),
        ContentType="application/json", CacheControl="no-cache", **kwargs,
    )


# ---------------------------------------------------------------- service metadata and splits

def service_meta(name, code):
    for names, display, scode, icon, bg, fg in SERVICES:
        if name.lower() in names or (code or "").lower() in names:
            return display, scode, icon, bg, fg
    display = clean(re.sub(r"^(Amazon|AWS)\s+", "", name)) or "Other"
    scode = clean(code) or re.sub(r"[^A-Za-z0-9]", "", name) or "Other"
    bg, fg = PALETTE[sum(map(ord, display)) % len(PALETTE)]
    return display, scode, "☁️", bg, fg


_REGION_PREFIX = re.compile(r"^(?:[A-Z]{2,4}\d-|EU-)")


def split_label(usage_type, description, operation=None, meter=None):
    u = _REGION_PREFIX.sub("", str(usage_type or "")).strip()
    if not u:
        return clean(meter, 40) or clean(description, 40) or clean(operation, 40) or None
    low = u.lower()
    head, _, tail = u.partition(":")
    if head in ("BoxUsage", "SpotUsage", "InstanceUsage", "Multi-AZUsage") and tail:
        return clean(tail, 30)
    if head == "BoxUsage":
        return "Instance hours"
    if low.startswith("ebs:"):
        return "EBS snapshots" if "snapshot" in low else "EBS volumes" if "volume" in low else "EBS other"
    if "datatransfer" in low or "data-transfer" in low:
        return "Data transfer"
    if "natgateway" in low:
        return "NAT gateway"
    if "loadbalancer" in low:
        return "Load balancers"
    if "alarm" in low:
        return "Alarms"
    if "metric" in low:
        return "Metrics"
    if "dataprocessing" in low or "logs" in low:
        return "Logs"
    if "backup" in low:
        return "Backups"
    if "request" in low:
        return "Requests"
    if "storage" in low:
        return "Storage"
    if "hours:percluster" in low:
        return "Cluster hours"
    if "fargate" in low:
        return "Fargate"
    return clean(head, 30)


# ---------------------------------------------------------------- reading Data Exports

def data_root(exp):
    prefix = (exp.get("prefix") or "").strip("/")
    return (prefix + "/" if prefix else "") + exp["name"] + "/data/"


def list_periods(s3, exp):
    periods = set()
    root = data_root(exp)
    for page in s3.get_paginator("list_objects_v2").paginate(Bucket=exp["bucket"], Prefix=root, Delimiter="/"):
        for cp in page.get("CommonPrefixes", []):
            m = re.search(r"billing_period=(\d{4}-\d{2})/$", cp["Prefix"])
            if m:
                periods.add(m.group(1))
    return sorted(periods)


def latest_version_files(s3, exp, period):
    groups = defaultdict(list)
    for folder in ("billing_period", "BILLING_PERIOD"):
        prefix = f"{data_root(exp)}{folder}={period}/"
        for page in s3.get_paginator("list_objects_v2").paginate(Bucket=exp["bucket"], Prefix=prefix):
            for obj in page.get("Contents", []):
                key = obj["Key"]
                if key.endswith((".csv.gz", ".csv", ".gz", ".parquet")):
                    groups[key.rsplit("/", 1)[0]].append(obj)
    if not groups:
        return []
    newest = max(groups.values(), key=lambda objs: max(o["LastModified"] for o in objs))
    return sorted(o["Key"] for o in newest)


def iter_rows(s3, bucket, key):
    body = s3.get_object(Bucket=bucket, Key=key)["Body"]
    required = {"BilledCost", "ChargePeriodStart", "ServiceName"}
    if key.endswith(".parquet"):
        import pyarrow.parquet as pq  # provided by the AWS SDK for pandas Lambda layer

        pf = pq.ParquetFile(io.BytesIO(body.read()))
        if not required <= set(pf.schema_arrow.names):
            raise ValueError(f"Not a FOCUS export, missing columns in {key}")
        for batch in pf.iter_batches(batch_size=50000):
            yield from batch.to_pylist()
        return
    raw = gzip.GzipFile(fileobj=body) if key.endswith(".gz") else body
    reader = csv.DictReader(io.TextIOWrapper(raw, encoding="utf-8", newline=""))
    if not required <= set(reader.fieldnames or []):
        raise ValueError(f"Not a FOCUS export, missing columns in {key}")
    yield from reader


def parse_tags(raw):
    if not raw:
        return {}
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, (list, tuple)):
        try:
            return {k: v for k, v in raw}
        except (TypeError, ValueError):
            return {}
    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def row_date(row):
    d = row.get("ChargePeriodStart")
    return d.isoformat()[:10] if hasattr(d, "isoformat") else str(d or "")[:10]


# ---------------------------------------------------------------- aggregation

def aggregate_period(rows, period, tag_keys, cutoff, exclude, split_from):
    days = {}
    splits = defaultdict(lambda: defaultdict(float))
    regions = set()
    tag_values = {k: set() for k in tag_keys}
    max_date = None
    for row in rows:
        date = row_date(row)
        if not date or date[:7] != period or (cutoff and date >= cutoff):
            continue
        if exclude and row.get("ChargeCategory") in exclude:
            continue
        try:
            cost = float(row.get("BilledCost") or 0)
        except (TypeError, ValueError):
            continue
        if cost == 0:
            continue
        is_credit = row.get("ChargeCategory") == "Credit"
        code = row.get("x_ServiceCode") or ""
        meta = service_meta(str(row.get("ServiceName") or code or "Other"), code)
        display = meta[0]
        region = clean(row.get("RegionId")) or "global"
        tmap = {norm_key(k): v for k, v in parse_tags(row.get("Tags")).items()}
        values = tuple(clean(tmap.get(norm_key(k))) or UNTAGGED for k in tag_keys)
        entry = days.setdefault(date, {}).setdefault(
            display, {"meta": meta, "category": clean(row.get("ServiceCategory")) or "Other", "cells": {}}
        )
        entry["cells"].setdefault((region, values), [0.0, 0.0])[1 if is_credit else 0] += cost
        regions.add(region)
        for k, v in zip(tag_keys, values):
            tag_values[k].add(v)
        if date >= split_from and not is_credit:
            label = split_label(row.get("x_UsageType"), row.get("ChargeDescription"), row.get("x_Operation"), row.get("SkuMeter"))
            if label:
                splits[display][label] += cost
        if max_date is None or date > max_date:
            max_date = date
    return {"days": days, "splits": splits, "regions": regions, "tag_values": tag_values, "max_date": max_date}


def build_month(period, agg, tag_keys, source):
    out_days = []
    for date in sorted(agg["days"]):
        services = []
        for display, entry in agg["days"][date].items():
            cells = []
            for (region, values), (charges, credits) in sorted(entry["cells"].items(), key=lambda kv: -sum(kv[1])):
                charges, credits = r4(charges), r4(credits)
                if charges or credits:
                    cells.append({"RegionId": region, "tags": dict(zip(tag_keys, values)),
                                  "charges": charges, "credits": credits, "BilledCost": r4(charges + credits)})
            if not cells:
                continue
            _, scode, icon, bg, fg = entry["meta"]
            services.append({
                "ServiceName": display, "ServiceCategory": entry["category"], "code": scode,
                "icon": icon, "bg": bg, "fg": fg, **totals(cells), "breakdown": cells,
            })
        services.sort(key=lambda s: -s["BilledCost"])
        out_days.append({"date": date, **totals(services), "services": services})
    return {"month": period, "source": source, "days": out_days}


def compile_splits(parts):
    total = defaultdict(lambda: defaultdict(float))
    for part in parts:
        for svc, labels in part.items():
            for label, cost in labels.items():
                total[svc][label] += cost
    out = {}
    for svc, labels in total.items():
        positive = {k: v for k, v in labels.items() if v > 0}
        s = sum(positive.values())
        if s <= 0:
            continue
        ranked = sorted(positive.items(), key=lambda kv: -kv[1])
        items = [[k, v] for k, v in ranked[:4]]
        if ranked[4:]:
            items.append(["Other", sum(v for _, v in ranked[4:])])
        out[svc] = [[k, round(v / s, 2)] for k, v in items]
    return out


# ---------------------------------------------------------------- idle resources

def idle_in_region(creds, region, account_name):
    ec2 = client(creds, "ec2", region)
    elb = client(creds, "elbv2", region)
    found = []

    def add(kind, rid, cost):
        found.append({"type": kind, "resource_id": rid, "region": region, "account": account_name,
                      "monthly_cost_estimate": round(cost, 2)})

    try:
        for page in ec2.get_paginator("describe_volumes").paginate(Filters=[{"Name": "status", "Values": ["available"]}]):
            for v in page["Volumes"]:
                add("EBS Volume", v["VolumeId"], v["Size"] * EBS_PRICE.get(v["VolumeType"], 0.08))
    except ClientError:
        pass
    try:
        for a in ec2.describe_addresses()["Addresses"]:
            if not (a.get("AssociationId") or a.get("InstanceId") or a.get("NetworkInterfaceId")):
                add("Elastic IP", a.get("AllocationId") or a.get("PublicIp"), EIP_MONTHLY)
    except ClientError:
        pass
    try:
        for page in elb.get_paginator("describe_load_balancers").paginate():
            for lb in page["LoadBalancers"]:
                if lb.get("Type") not in ("application", "network"):
                    continue
                healthy = False
                for tg in elb.describe_target_groups(LoadBalancerArn=lb["LoadBalancerArn"])["TargetGroups"]:
                    health = elb.describe_target_health(TargetGroupArn=tg["TargetGroupArn"])["TargetHealthDescriptions"]
                    if any(t["TargetHealth"]["State"] == "healthy" for t in health):
                        healthy = True
                        break
                if not healthy:
                    add("Load Balancer", lb["LoadBalancerArn"].split("loadbalancer/")[-1], LB_MONTHLY)
    except ClientError:
        pass
    return found


def scan_idle(idle_cfg, previous, today, default_account_name):
    creds = {}
    seen_before = {r["resource_id"]: r.get("idle_since") for r in (previous or {}).get("resources", [])}
    found = []
    if isinstance(idle_cfg, dict):
        regions = idle_cfg.get("regions") or []
        acct_name = idle_cfg.get("account_name") or default_account_name
    else:
        regions = []
        acct_name = default_account_name
    if not regions:
        regions = [r["RegionName"] for r in client(creds, "ec2", "us-east-1").describe_regions()["Regions"]]
    with ThreadPoolExecutor(max_workers=6) as ex:
        for part in ex.map(lambda r: idle_in_region(creds, r, acct_name), regions):
            found.extend(part)
    resources = []
    for r in found:
        since = seen_before.get(r["resource_id"]) or today.isoformat()
        days = (today - datetime.strptime(since, "%Y-%m-%d").date()).days
        if r["type"] == "EBS Volume":
            detail = "Unattached, first detected today" if days == 0 else f"Unattached for {days} days since first detected"
        elif r["type"] == "Elastic IP":
            detail = "Not associated with a running instance"
        else:
            detail = "No healthy targets, first detected today" if days == 0 else f"No healthy targets for {days} days since first detected"
        resources.append({**r, "idle_since": since, "detail": detail})
    resources.sort(key=lambda r: -r["monthly_cost_estimate"])
    return {"source": "live", "generated_at": now_utc().isoformat(timespec="seconds"), "resources": resources}

def _amount(m):
    try:
        return float((m or {}).get("currencyAmount") or 0)
    except (TypeError, ValueError):
        return 0.0


def fetch_credits(account_id, today):
    """Reads credits from the Billing API. Returns None when the call is not available."""
    try:
        resp = boto3.client("billing", region_name="us-east-1", config=BOTO_CFG).get_credits(
            accountId=account_id,
            startDate=datetime.combine(today - timedelta(days=360), datetime.min.time(), tzinfo=timezone.utc),
        )
    except Exception as exc:  # older boto3, missing permission, or no access to the Billing API
        print(f"Credits not read: {type(exc).__name__}: {exc}"[:300])
        return None
    out = []
    for c in resp.get("credits", []):
        if c.get("creditStatus") == "DISABLED":
            continue
        ends = c.get("endDate")
        out.append({
            "type": c.get("creditType"), "description": clean(c.get("description"), 120),
            "initial": _amount(c.get("initialAmount")), "remaining": _amount(c.get("remainingAmount")),
            "ends_on": ends.date().isoformat() if ends else None,
            "currency": (c.get("remainingAmount") or {}).get("currencyCode") or "USD",
        })
    return out


def credit_daily_use(snaps, aggs, last_date):
    recent = snaps[-15:]
    if len(recent) >= 2:
        span = (datetime.strptime(recent[-1]["date"], "%Y-%m-%d") - datetime.strptime(recent[0]["date"], "%Y-%m-%d")).days
        drop = recent[0]["balance"] - recent[-1]["balance"]
        if span >= 3 and drop > 0:
            return drop / span
    start = (datetime.strptime(last_date, "%Y-%m-%d").date() - timedelta(days=13)).isoformat()
    per_day = defaultdict(float)
    for a in aggs.values():
        for day, svcs in a["days"].items():
            if start <= day <= last_date:
                per_day[day] += sum(-cell[1] for e in svcs.values() for cell in e["cells"].values())
    total = sum(per_day.values())
    return total / len(per_day) if per_day and total > 0 else None


def build_credits(api, previous, aggs, last_date, today):
    """Credits file: balance, expiry, daily snapshots and a run-out estimate. None keeps the previous file."""
    stamp = now_utc().isoformat(timespec="seconds")
    if api is None:
        if previous is not None:
            return None
        return {"source": "live", "generated_at": stamp, "available": False, "credits": [], "snapshots": []}
    today_s = today.isoformat()
    live = [c for c in api if c["remaining"] > 0 and (c["ends_on"] is None or c["ends_on"] >= today_s)]
    balance = r4(sum(c["remaining"] for c in live))
    snaps = [s for s in (previous or {}).get("snapshots", []) if s["date"] != today_s]
    snaps = (snaps + [{"date": today_s, "balance": balance}])[-90:]
    rate = credit_daily_use(snaps, aggs, last_date)
    days_left = int(balance / rate) if rate and balance > 0 else None
    expiries = sorted(c["ends_on"] for c in live if c["ends_on"])
    return {
        "source": "live", "generated_at": stamp, "available": True,
        "currency": live[0]["currency"] if live else "USD",
        "balance": balance, "initial": r4(sum(c["initial"] for c in live)),
        "expires_on": expiries[0] if expiries else None,
        "daily_use": r4(rate) if rate else None,
        "days_left": days_left,
        "runs_out_on": (today + timedelta(days=days_left)).isoformat() if days_left is not None else None,
        "credits": [{k: c[k] for k in ("type", "description", "remaining", "ends_on")} for c in live],
        "snapshots": snaps,
    }
    
# ---------------------------------------------------------------- orchestration

def clamp(x, lo=0.0, hi=1.0):
    return max(lo, min(hi, x))


def money(x):
    if x == 0:
        return "$0.00"
    if abs(x) < 0.005:
        return "<$0.01"
    sign = "-" if x < 0 else ""
    x = abs(x)
    return f"{sign}${x:,.2f}" if x < 1000 else f"{sign}${x:,.0f}"

def _caller_account_id():
    return boto3.client("sts", config=BOTO_CFG).get_caller_identity()["Account"]

def build_cost_summary(period_aggs, last_date, budget, tag_keys, idle_total, source, link="cost-dashboard.html", organization=None, account_id=None):
    """Cost score out of 100: the average of budget pace, idle waste and tag coverage, each scored 0 to 100.
    A part that cannot be measured (no budget, no idle scan, no tag keys) is left out and the rest is averaged."""
    d = datetime.strptime(last_date, "%Y-%m-%d").date()
    agg = period_aggs.get(last_date[:7])
    mtd = sum(c[0] for day in agg["days"].values() for e in day.values() for c in e["cells"].values()) if agg else 0.0
    projected = mtd / d.day * calendar.monthrange(d.year, d.month)[1] if mtd else 0.0

    cutoff = (d - timedelta(days=29)).isoformat()
    total30 = tagged30 = 0.0
    for a in period_aggs.values():
        for day_s, services in a["days"].items():
            if cutoff <= day_s <= last_date:
                for e in services.values():
                    for (_region, values), cell in e["cells"].items():
                        total30 += cell[0]
                        if all(v != UNTAGGED for v in values):
                            tagged30 += cell[0]

    enough = projected >= MIN_SPEND
    parts, metrics = [], [{"label": "Month-end forecast", "value": money(projected)}]
    headline = "Not enough data yet"
    if enough and budget:
        ratio = projected / budget
        parts.append({"label": "Budget pace", "max": 100, "earned": 100 * min(1.0, 1 / ratio),
                      "note": f"Projected {ratio * 100:.0f}% of budget"})
        metrics.append({"label": "Monthly budget", "value": money(budget)})
        headline = (f"On track: projected {money(projected)} against a {money(budget)} budget" if ratio <= 1
                    else f"Over pace: projected {money(projected)} against a {money(budget)} budget")
    if enough and idle_total is not None:
        share = idle_total / projected
        parts.append({"label": "Idle waste", "max": 100, "earned": 100 * clamp(1 - share),
                      "note": f"Idle resources are {share * 100:.1f}% of spend"})
        metrics.append({"label": "Idle resources", "value": f"{money(idle_total)} a month"})
    if enough and tag_keys and total30:
        coverage = tagged30 / total30
        parts.append({"label": "Tag coverage", "max": 100, "earned": 100 * coverage,
                      "note": f"{coverage * 100:.0f}% of spend fully tagged"})
        metrics.append({"label": "Tagged spend", "value": f"{coverage * 100:.0f}%"})
    max_total = sum(p["max"] for p in parts)
    score = round(100 * sum(p["earned"] for p in parts) / max_total) if max_total and len(parts) >= MIN_PARTS else None
    return {
        "schema": SCHEMA_VERSION, "pillar": "cost", "title": "Cost Optimization",
        "score": score, "as_of": last_date, "source": source, "headline": headline, "metrics": metrics,
        "breakdown": [{"label": p["label"], "value": f"{p['earned']:.0f} of {p['max']}", "note": p["note"]} for p in parts],
        "link": link,
        "schema": SCHEMA_VERSION, "pillar": "cost", "title": "Cost Optimization",
        "organization": organization, "account_id": account_id,
    }


def load_config():
    raw = os.environ.get("CONFIG_JSON")
    if raw and raw.strip():
        return json.loads(raw)
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "config.json")
    if os.path.exists(path):
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    return {}


def select_periods(available, previous, refresh, max_months):
    known = set((previous or {}).get("months", []))
    todo = {p for p in available if p not in known} | set(available[-refresh:])
    return sorted(todo)[-max_months:]


def process_period(s3_in, exp, period, tag_keys, cutoff, exclude, split_from):
    keys = latest_version_files(s3_in, exp, period)
    if not keys:
        return period, None
    def rows():
        for key in keys:
            yield from iter_rows(s3_in, exp["bucket"], key)
    return period, aggregate_period(rows(), period, tag_keys, cutoff, exclude, split_from)


def notify(cust, manifest):
    n = cust.get("notify")
    if not n:
        return
    boto3.client("ses", config=BOTO_CFG).send_email(
        Source=n["from"],
        Destination={"ToAddresses": n["to"]},
        Message={
            "Subject": {"Data": "Cost dashboard updated"},
            "Body": {"Text": {"Data": f"Your cost dashboard has been updated with data through {manifest['last_available_date']}.\n"}},
        },
    )


def normalize_targets(cfg):
    if cfg.get("organizations"):
        return cfg["organizations"]
    return [{
        "name": cfg.get("name") or "default",
        "export": cfg.get("export") or {},
        "output": cfg.get("output") or {},
        "tag_keys": cfg.get("tag_keys") or [],
        "budget_monthly": cfg.get("budget_monthly", 0),
        "idle_scan": cfg.get("idle_scan"),
        "refresh_months": cfg.get("refresh_months", 2),
        "max_months": cfg.get("max_months", 13),
        "include_today": cfg.get("include_today", False),
        "exclude_charge_categories": cfg.get("exclude_charge_categories") or [],
        "notify": cfg.get("notify"),
    }]


def run_customer(cfg, cust):
    exp, out = cust["export"], cust["output"]
    tag_keys = list(cust.get("tag_keys", []))[:5]
    s3_in = s3_local()
    s3_out = s3_local()
    prefix, bucket, acl = out.get("prefix", "data/cost/"), out["bucket"], out.get("acl")
    if prefix and not prefix.endswith("/"):
        prefix += "/"
    account_id = cust.get("account_id") or _caller_account_id()
    source = "focus"

    previous = get_json(s3_out, bucket, prefix + "manifest.json")
    available = list_periods(s3_in, exp)
    if not available:
        raise RuntimeError(f"No BILLING_PERIOD folders found under s3://{exp['bucket']}/{data_root(exp)}")
    periods = select_periods(available, previous, int(cust.get("refresh_months", 2)), int(cust.get("max_months", 13)))

    today = now_utc().date()
    cutoff = None if cust.get("include_today") else today.isoformat()
    split_from = (today - timedelta(days=30)).isoformat()
    exclude = set(cust.get("exclude_charge_categories", []))

    with ThreadPoolExecutor(max_workers=int(cfg.get("period_workers", 2))) as ex:
        results = list(ex.map(
            lambda p: process_period(s3_in, exp, p, tag_keys, cutoff, exclude, split_from), periods))

    written, regions, tag_values, max_date, split_parts = [], set(), {k: set() for k in tag_keys}, None, []
    for period, agg in results:
        if not agg or not agg["days"]:
            continue
        put_json(s3_out, bucket, f"{prefix}cost-data-{period}.json", build_month(period, agg, tag_keys, source), acl)
        written.append(period)
        regions |= agg["regions"]
        for k in tag_keys:
            tag_values[k] |= agg["tag_values"][k]
        split_parts.append(agg["splits"])
        if agg["max_date"] and (max_date is None or agg["max_date"] > max_date):
            max_date = agg["max_date"]
    if not written:
        raise RuntimeError("The export contained no usable cost rows for the selected periods")

    prev = previous or {}
    months = sorted(set(prev.get("months", [])) | set(written))
    prev_tags = prev.get("tags", {})
    manifest = {
        "schema": SCHEMA_VERSION,
        "source": source,
        "organization": cust["name"],
        "account_id": account_id,
        "first_month": min([prev["first_month"]] + written) if prev.get("first_month") else min(written),
        "last_available_date": max(filter(None, [prev.get("last_available_date"), max_date])),
        "budget_monthly": cust.get("budget_monthly", prev.get("budget_monthly", 0)),
        "generated_at": now_utc().isoformat(timespec="seconds"),
        "months": months,
        "regions": sorted(regions | set(prev.get("regions", []))),
        "tags": {k: sorted(tag_values[k] | set(prev_tags.get(k, [])) | {UNTAGGED}) for k in tag_keys},
    }

    splits = compile_splits(split_parts)
    if splits or get_json(s3_out, bucket, prefix + "resource-splits.json") is None:
        put_json(s3_out, bucket, prefix + "resource-splits.json", splits, acl)

    idle_count = None
    idle_total = None
    if cust.get("idle_scan"):
        previous_idle = get_json(s3_out, bucket, prefix + "idle-resources.json")
        idle = scan_idle(cust["idle_scan"], previous_idle, today, cust["name"])
        put_json(s3_out, bucket, prefix + "idle-resources.json", idle, acl)
        idle_count = len(idle["resources"])
        idle_total = sum(r["monthly_cost_estimate"] for r in idle["resources"])
    elif get_json(s3_out, bucket, prefix + "idle-resources.json") is None:
        put_json(s3_out, bucket, prefix + "idle-resources.json",
                 {"source": "live", "generated_at": manifest["generated_at"], "resources": []}, acl)

    aggs = {period: agg for period, agg in results if agg and agg["days"]}
    credits_doc = build_credits(
       fetch_credits(account_id, today),
       get_json(s3_out, bucket, prefix + "credits.json"), aggs, manifest["last_available_date"], today)
    if credits_doc:
        put_json(s3_out, bucket, prefix + "credits.json", credits_doc, acl)
        summary = build_cost_summary(aggs, manifest["last_available_date"], manifest["budget_monthly"], tag_keys, idle_total, "live", organization=cust["name"], account_id=account_id)
    put_json(s3_out, bucket, prefix + "summary.json", summary, acl)
    put_json(s3_out, bucket, prefix + "manifest.json", manifest, acl)
    try:
        notify(cust, manifest)
    except Exception as exc:
        print(f"Notification failed for {cust['name']}: {exc}")
    return {"organization": cust["name"], "months_written": written, "last_available_date": manifest["last_available_date"],
            "idle_resources": idle_count}


def lambda_handler(event, context):
    cfg = load_config()
    targets = normalize_targets(cfg)
    only = (event or {}).get("organizations")
    summary = []
    for cust in targets:
        if only and cust["name"] not in only:
            continue
        try:
            summary.append(run_customer(cfg, cust))
        except Exception as exc:
            print(f"Run failed for {cust['name']}: {exc}")
            summary.append({"organization": cust["name"], "error": str(exc)[:300]})
    return summary


if __name__ == "__main__":
    print(json.dumps(lambda_handler({}, None), indent=2))