"""Cost Meter data builder.

Runs in the provider AWS account. For each customer it reads the customer's AWS Data Exports
(FOCUS 1.0) from S3, builds the JSON files read by the dashboard, and writes them into the
customer's dashboard bucket. It uses S3 reads only for cost data, so no Cost Explorer API
charges apply, and it makes no AI calls. An optional scan lists idle and unattached resources
through a read-only role.
"""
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
    (("amazon route 53", "amazonroute53"), "Route 53", "AmazonRoute53", "🧭", "#FEF9C3", "#A16207"),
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


# ---------------------------------------------------------------- helpers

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


def assume(sts, role_arn, external_id=None):
    kwargs = {"RoleArn": role_arn, "RoleSessionName": "cost-meter", "DurationSeconds": 3600}
    if external_id:
        kwargs["ExternalId"] = external_id
    c = sts.assume_role(**kwargs)["Credentials"]
    return {
        "aws_access_key_id": c["AccessKeyId"],
        "aws_secret_access_key": c["SecretAccessKey"],
        "aws_session_token": c["SessionToken"],
    }


def client(creds, service, region=None):
    return boto3.session.Session(**creds).client(service, region_name=region, config=BOTO_CFG)


def s3_for(sts, block):
    if block.get("role_arn"):
        return client(assume(sts, block["role_arn"], block.get("external_id")), "s3")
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


def split_label(usage_type, description):
    u = _REGION_PREFIX.sub("", str(usage_type or "")).strip()
    if not u:
        d = clean(description, 40)
        return d or None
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
            m = re.search(r"BILLING_PERIOD=(\d{4}-\d{2})/$", cp["Prefix"])
            if m:
                periods.add(m.group(1))
    return sorted(periods)


def latest_version_files(s3, exp, period):
    prefix = f"{data_root(exp)}BILLING_PERIOD={period}/"
    groups = defaultdict(list)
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
        code = row.get("x_ServiceCode") or ""
        meta = service_meta(str(row.get("ServiceName") or code or "Other"), code)
        display = meta[0]
        region = clean(row.get("RegionId")) or "global"
        tmap = {norm_key(k): v for k, v in parse_tags(row.get("Tags")).items()}
        values = tuple(clean(tmap.get(norm_key(k))) or UNTAGGED for k in tag_keys)
        entry = days.setdefault(date, {}).setdefault(
            display, {"meta": meta, "category": clean(row.get("ServiceCategory")) or "Other", "cells": defaultdict(float)}
        )
        entry["cells"][(region, values)] += cost
        regions.add(region)
        for k, v in zip(tag_keys, values):
            tag_values[k].add(v)
        if date >= split_from:
            label = split_label(row.get("x_UsageType"), row.get("ChargeDescription"))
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
            for (region, values), cost in sorted(entry["cells"].items(), key=lambda kv: -kv[1]):
                cost = round(cost, 2)
                if cost:
                    cells.append({"RegionId": region, "tags": dict(zip(tag_keys, values)), "BilledCost": cost})
            if not cells:
                continue
            _, scode, icon, bg, fg = entry["meta"]
            services.append({
                "ServiceName": display, "ServiceCategory": entry["category"], "code": scode,
                "icon": icon, "bg": bg, "fg": fg,
                "BilledCost": round(sum(c["BilledCost"] for c in cells), 2), "breakdown": cells,
            })
        services.sort(key=lambda s: -s["BilledCost"])
        out_days.append({"date": date, "BilledCost": round(sum(s["BilledCost"] for s in services), 2), "services": services})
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


def scan_idle(sts, idle_cfg, previous, today):
    seen_before = {r["resource_id"]: r.get("idle_since") for r in (previous or {}).get("resources", [])}
    found = []
    for acct in idle_cfg.get("accounts", []):
        creds = assume(sts, acct["role_arn"], acct.get("external_id"))
        regions = idle_cfg.get("regions") or [
            r["RegionName"] for r in client(creds, "ec2", "us-east-1").describe_regions()["Regions"]
        ]
        with ThreadPoolExecutor(max_workers=6) as ex:
            for part in ex.map(lambda r: idle_in_region(creds, r, acct["name"]), regions):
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


# ---------------------------------------------------------------- orchestration

def load_config():
    raw = os.environ.get("CONFIG_JSON")
    if raw:
        return json.loads(raw)
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "config.json")
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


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


def run_customer(cfg, cust):
    sts = boto3.client("sts", config=BOTO_CFG)
    exp, out = cust["export"], cust["output"]
    tag_keys = list(cust.get("tag_keys", []))[:5]
    s3_in, s3_out = s3_for(sts, exp), s3_for(sts, out)
    prefix, bucket, acl = out.get("prefix", "data/cost/"), out["bucket"], out.get("acl")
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
        "customer": cust["name"],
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
    if cust.get("idle_scan"):
        previous_idle = get_json(s3_out, bucket, prefix + "idle-resources.json")
        idle = scan_idle(sts, cust["idle_scan"], previous_idle, today)
        put_json(s3_out, bucket, prefix + "idle-resources.json", idle, acl)
        idle_count = len(idle["resources"])
    elif get_json(s3_out, bucket, prefix + "idle-resources.json") is None:
        put_json(s3_out, bucket, prefix + "idle-resources.json",
                 {"source": "live", "generated_at": manifest["generated_at"], "resources": []}, acl)

    put_json(s3_out, bucket, prefix + "manifest.json", manifest, acl)
    try:
        notify(cust, manifest)
    except Exception as exc:
        print(f"Notification failed for {cust['name']}: {exc}")
    return {"customer": cust["name"], "months_written": written, "last_available_date": manifest["last_available_date"],
            "idle_resources": idle_count}


def lambda_handler(event, context):
    cfg = load_config()
    only = (event or {}).get("customers")
    summary = []
    for cust in cfg["customers"]:
        if only and cust["name"] not in only:
            continue
        try:
            summary.append(run_customer(cfg, cust))
        except Exception as exc:
            print(f"Run failed for {cust['name']}: {exc}")
            summary.append({"customer": cust["name"], "error": str(exc)[:300]})
    return summary


if __name__ == "__main__":
    print(json.dumps(lambda_handler({}, None), indent=2))
