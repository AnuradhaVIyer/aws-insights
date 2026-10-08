"""Security and compliance scanner.

Runs in the provider AWS account. For each customer it assumes a read-only role in every
configured account, evaluates 20 configuration checks, and writes JSON for the dashboard
into the customer's S3 bucket. It reads configuration settings only, never stored data,
and makes no AI calls.
"""
import csv
import io
import json
import os
import re
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError

SCHEMA_VERSION = "1.0"
BOTO_CFG = Config(retries={"max_attempts": 6, "mode": "standard"}, user_agent_extra="security-scanner/1.0")
WEIGHT = {"critical": 5, "high": 3, "medium": 2, "low": 1}
FRAMEWORKS = {"HIPAA": "HIPAA-aligned technical checks", "CIS": "CIS AWS Foundations", "SOC2": "SOC 2"}
_FW = {"H": "HIPAA", "C": "CIS", "S": "SOC2"}


def _check(cid, name, severity, service, fw, why, fix):
    return {
        "id": cid,
        "name": name,
        "severity": severity,
        "service": service,
        "frameworks": [_FW[x] for x in fw],
        "why": why,
        "fix": fix.split("|"),
    }


CATALOG = [
    _check(1, "Root account MFA is off", "critical", "IAM", "HCS",
           "The root user has full control of the account. Without MFA, a stolen password gives an attacker everything.",
           "Sign in as the root user|Open Security credentials|Add an authenticator or hardware MFA device|Store root credentials offline"),
    _check(2, "IAM users without MFA", "high", "IAM", "HCS",
           "Console users without a second factor are exposed to password theft.",
           "Find users in the IAM credential report|Enforce MFA through a policy or move to SSO|Remove console access that is not needed"),
    _check(3, "Access keys older than 90 days", "medium", "IAM", "CS",
           "Old keys are more likely to have leaked and are rarely rotated.",
           "Create a new key|Update the application to use it|Disable the old key, then delete it after a check period"),
    _check(4, "Unused IAM users and roles", "medium", "IAM", "HS",
           "Dormant identities widen the attack surface and are rarely watched.",
           "Review last-used dates|Disable identities unused for 90 days|Delete them after confirmation"),
    _check(5, "Weak password policy", "medium", "IAM", "HC",
           "Short or non-expiring passwords are easier to guess or reuse.",
           "Set a minimum length of 14|Require mixed characters and symbols|Prevent reuse of the last 5 passwords"),
    _check(6, "Public S3 buckets", "critical", "S3", "HCS",
           "Public buckets are a leading cause of data exposure.",
           "Turn on Block Public Access at account level|Review bucket policies and ACLs|Serve intended public content through CloudFront"),
    _check(7, "S3 buckets without encryption", "high", "S3", "HS",
           "Unencrypted objects miss encryption-at-rest expectations.",
           "Enable default encryption with SSE-KMS|Re-encrypt existing objects where needed"),
    _check(8, "Security groups open to the internet on SSH or RDP", "high", "EC2", "CS",
           "Remote admin ports open to 0.0.0.0/0 invite brute-force attacks.",
           "Restrict the source to known IP ranges|Use Session Manager instead of open ports|Remove the 0.0.0.0/0 rule"),
    _check(9, "Unencrypted EBS volumes and databases", "high", "EBS/RDS", "HC",
           "Data at rest is readable if a disk or snapshot is exposed.",
           "Turn on EBS encryption by default|Copy unencrypted volumes to encrypted ones|Restore databases from encrypted snapshots"),
    _check(10, "CloudTrail is not enabled in all regions", "critical", "CloudTrail", "HCS",
           "Without full audit logs, activity cannot be traced after an incident.",
           "Create an organisation or multi-region trail|Send logs to a protected S3 bucket"),
    _check(11, "Publicly accessible databases", "critical", "RDS", "HS",
           "A database reachable from the internet is open to direct attack.",
           "Set the database to not publicly accessible|Move it into private subnets|Allow access only from application security groups"),
    _check(12, "Default VPC still in use", "low", "VPC", "C",
           "The default VPC has permissive defaults and is easy to misuse.",
           "Create purpose-built VPCs|Migrate workloads|Delete the default VPC once it is empty"),
    _check(13, "CloudTrail log file validation is off", "medium", "CloudTrail", "HC",
           "Without validation, tampering with logs is hard to detect.",
           "Enable log file validation on each trail"),
    _check(14, "KMS key rotation is disabled", "medium", "KMS", "HC",
           "Keys that never rotate increase the impact of a key compromise.",
           "Enable automatic rotation on customer managed keys"),
    _check(15, "VPC flow logs are disabled", "medium", "VPC", "HC",
           "Without network logs, suspicious traffic is hard to investigate.",
           "Enable flow logs to CloudWatch or S3|Set a retention period"),
    _check(16, "AWS Config is not enabled", "medium", "Config", "HCS",
           "Without configuration history, changes and drift go unnoticed.",
           "Turn on AWS Config in each region in use|Record all supported resource types"),
    _check(17, "S3 buckets accept non-HTTPS requests", "medium", "S3", "HS",
           "Data in transit can be intercepted over plain HTTP.",
           "Add a bucket policy that denies requests when aws:SecureTransport is false"),
    _check(18, "IAM policies with wildcard admin access", "high", "IAM", "HCS",
           "Full-access policies break least privilege and magnify any compromise.",
           "Find policies that allow all actions on all resources|Replace them with scoped permissions|Use IAM Access Analyzer to guide tightening"),
    _check(19, "Log retention is too short", "low", "CloudWatch", "HS",
           "Short retention can leave gaps for investigations and audits.",
           "Set log group retention to at least 365 days|Archive older logs to S3"),
    _check(20, "No budget alerts are set", "low", "Budgets", "S",
           "Missing alerts let spending anomalies run unnoticed.",
           "Create a monthly budget|Add alerts at 80 and 100 percent"),
]
CHECKS = {c["id"]: c for c in CATALOG}
GLOBAL_IDS = (1, 2, 3, 4, 5, 6, 7, 10, 13, 17, 18, 20)
REGIONAL_IDS = (8, 9, 11, 12, 14, 15, 16, 19)


# ---------------------------------------------------------------- helpers

def now_utc():
    return datetime.now(timezone.utc)


def parse_ts(value):
    if not value or value in ("N/A", "no_information", "not_supported"):
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def as_list(value):
    return [value] if isinstance(value, str) else (value or [])


def statements(doc):
    stmts = doc.get("Statement", [])
    return [stmts] if isinstance(stmts, dict) else stmts


_REGION_ID = re.compile(r"^[a-z]{2}(?:-[a-z]+)+-\d$")


def regions_of(resources):
    found = set()
    for item in resources:
        head = str(item).split(":", 1)[0]
        if _REGION_ID.match(head):
            found.add(head)
    return sorted(found)


def memo(fn):
    box = []

    def get():
        if not box:
            box.append(fn())
        return box[0]

    return get


def assume(sts, role_arn, external_id=None):
    kwargs = {"RoleArn": role_arn, "RoleSessionName": "security-scan", "DurationSeconds": 3600}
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


def run_checks(table):
    out, err = {}, {}
    for cid, fn in table.items():
        try:
            out[cid] = list(fn())
        except Exception as exc:  # one failing check must not stop the scan
            err[cid] = f"{type(exc).__name__}: {exc}"[:300]
    return out, err


# ---------------------------------------------------------------- account-level checks

def credential_report(iam):
    for _ in range(20):
        if iam.generate_credential_report()["State"] == "COMPLETE":
            break
        time.sleep(2)
    content = iam.get_credential_report()["Content"].decode("utf-8")
    return list(csv.DictReader(io.StringIO(content)))


def iam_checks(creds):
    iam = client(creds, "iam")
    cutoff = now_utc() - timedelta(days=90)
    report = memo(lambda: credential_report(iam))

    def users():
        return [r for r in report() if r["user"] != "<root_account>"]

    def root_mfa():
        summary = iam.get_account_summary()["SummaryMap"]
        return [] if summary.get("AccountMFAEnabled") == 1 else ["root account"]

    def no_mfa():
        return [u["user"] for u in users() if u["password_enabled"] == "true" and u["mfa_active"] == "false"]

    def old_keys():
        found = []
        for u in users():
            for k in ("1", "2"):
                if u[f"access_key_{k}_active"] == "true":
                    rotated = parse_ts(u[f"access_key_{k}_last_rotated"])
                    if rotated and rotated < cutoff:
                        found.append(f"{u['user']} (key {k})")
        return found

    def unused():
        found = []
        for u in users():
            seen = [parse_ts(u[c]) for c in ("password_last_used", "access_key_1_last_used_date", "access_key_2_last_used_date")]
            seen = [s for s in seen if s]
            last = max(seen) if seen else parse_ts(u["user_creation_time"])
            if last and last < cutoff:
                found.append(f"user/{u['user']}")
        checked = 0
        for page in iam.get_paginator("list_roles").paginate():
            for role in page["Roles"]:
                if role["Path"].startswith("/aws-service-role/"):
                    continue
                if checked >= 300:
                    return found
                checked += 1
                try:
                    detail = iam.get_role(RoleName=role["RoleName"])["Role"]
                except ClientError:
                    continue
                last = detail.get("RoleLastUsed", {}).get("LastUsedDate") or detail["CreateDate"]
                if last < cutoff:
                    found.append(f"role/{role['RoleName']}")
        return found

    def password_policy():
        try:
            p = iam.get_account_password_policy()["PasswordPolicy"]
        except ClientError as exc:
            if exc.response["Error"]["Code"] == "NoSuchEntity":
                return ["no password policy"]
            raise
        strong = (
            p.get("MinimumPasswordLength", 0) >= 14
            and all(p.get(k) for k in ("RequireUppercaseCharacters", "RequireLowercaseCharacters", "RequireNumbers", "RequireSymbols"))
            and p.get("PasswordReusePrevention", 0) >= 5
        )
        return [] if strong else ["password policy below baseline"]

    def wildcard():
        found = []
        for page in iam.get_paginator("list_policies").paginate(Scope="Local", OnlyAttached=True):
            for pol in page["Policies"]:
                doc = iam.get_policy_version(PolicyArn=pol["Arn"], VersionId=pol["DefaultVersionId"])["PolicyVersion"]["Document"]
                if any(
                    s.get("Effect") == "Allow" and "*" in as_list(s.get("Action")) and "*" in as_list(s.get("Resource"))
                    for s in statements(doc)
                ):
                    found.append(pol["PolicyName"])
        return found

    return run_checks({1: root_mfa, 2: no_mfa, 3: old_keys, 4: unused, 5: password_policy, 18: wildcard})


def s3_checks(creds):
    s3 = client(creds, "s3")
    names = memo(lambda: [b["Name"] for b in s3.list_buckets()["Buckets"]])

    def flagged(fn):
        with ThreadPoolExecutor(max_workers=8) as ex:
            flags = list(ex.map(fn, names()))
        return [n for n, f in zip(names(), flags) if f]

    def is_public(bucket):
        try:
            pab = s3.get_public_access_block(Bucket=bucket)["PublicAccessBlockConfiguration"]
            if all(pab.get(k) for k in ("BlockPublicAcls", "IgnorePublicAcls", "BlockPublicPolicy", "RestrictPublicBuckets")):
                return False
        except ClientError:
            pass
        try:
            if s3.get_bucket_policy_status(Bucket=bucket).get("PolicyStatus", {}).get("IsPublic"):
                return True
        except ClientError:
            pass
        try:
            for grant in s3.get_bucket_acl(Bucket=bucket)["Grants"]:
                uri = grant.get("Grantee", {}).get("URI", "")
                if uri.endswith("/global/AllUsers") or uri.endswith("/global/AuthenticatedUsers"):
                    return True
        except ClientError:
            pass
        return False

    def is_unencrypted(bucket):
        try:
            s3.get_bucket_encryption(Bucket=bucket)
            return False
        except ClientError as exc:
            return exc.response["Error"]["Code"] == "ServerSideEncryptionConfigurationNotFoundError"

    def allows_http(bucket):
        try:
            policy = json.loads(s3.get_bucket_policy(Bucket=bucket)["Policy"])
        except ClientError as exc:
            return exc.response["Error"]["Code"] == "NoSuchBucketPolicy"
        for stmt in statements(policy):
            cond = json.dumps(stmt.get("Condition", {})).lower()
            if stmt.get("Effect") == "Deny" and "aws:securetransport" in cond and "false" in cond:
                return False
        return True

    return run_checks({
        6: lambda: flagged(is_public),
        7: lambda: flagged(is_unencrypted),
        17: lambda: flagged(allows_http),
    })


def cloudtrail_checks(creds):
    trails = memo(lambda: client(creds, "cloudtrail", "us-east-1").describe_trails()["trailList"])

    def multi_region():
        for t in trails():
            if not t.get("IsMultiRegionTrail"):
                continue
            try:
                status = client(creds, "cloudtrail", t.get("HomeRegion")).get_trail_status(Name=t["TrailARN"])
                if status.get("IsLogging"):
                    return []
            except ClientError:
                if t.get("IsOrganizationTrail"):
                    return []
        return ["no active multi-region trail"]

    def validation():
        return [t["Name"] for t in trails() if not t.get("LogFileValidationEnabled")]

    return run_checks({10: multi_region, 13: validation})


def budget_checks(creds, account_id):
    def budgets():
        try:
            r = client(creds, "budgets", "us-east-1").describe_budgets(AccountId=account_id, MaxResults=1)
        except ClientError as exc:
            if exc.response["Error"]["Code"] == "NotFoundException":
                return ["no budgets defined"]
            raise
        return [] if r.get("Budgets") else ["no budgets defined"]

    return run_checks({20: budgets})


# ---------------------------------------------------------------- regional checks

def sg_open_to_world(sg):
    for p in sg.get("IpPermissions", []):
        world = any(r.get("CidrIp") == "0.0.0.0/0" for r in p.get("IpRanges", [])) or any(
            r.get("CidrIpv6") == "::/0" for r in p.get("Ipv6Ranges", [])
        )
        if not world:
            continue
        if p.get("IpProtocol") == "-1":
            return True
        lo, hi = p.get("FromPort"), p.get("ToPort")
        if p.get("IpProtocol") == "tcp" and lo is not None and any(lo <= port <= hi for port in (22, 3389)):
            return True
    return False


def region_checks(creds, region):
    ec2 = client(creds, "ec2", region)
    rds = client(creds, "rds", region)
    vpcs = memo(lambda: [v for page in ec2.get_paginator("describe_vpcs").paginate() for v in page["Vpcs"]])

    def open_sg():
        return [
            f"{region}:{sg['GroupId']}"
            for page in ec2.get_paginator("describe_security_groups").paginate()
            for sg in page["SecurityGroups"]
            if sg_open_to_world(sg)
        ]

    def unencrypted():
        found = []
        for page in ec2.get_paginator("describe_volumes").paginate(Filters=[{"Name": "encrypted", "Values": ["false"]}]):
            found += [f"{region}:{v['VolumeId']}" for v in page["Volumes"]]
        for page in rds.get_paginator("describe_db_instances").paginate():
            found += [f"{region}:{d['DBInstanceIdentifier']}" for d in page["DBInstances"] if not d.get("StorageEncrypted")]
        return found

    def public_db():
        return [
            f"{region}:{d['DBInstanceIdentifier']}"
            for page in rds.get_paginator("describe_db_instances").paginate()
            for d in page["DBInstances"]
            if d.get("PubliclyAccessible")
        ]

    def default_vpc():
        found = []
        for v in vpcs():
            if v.get("IsDefault"):
                nics = ec2.describe_network_interfaces(
                    Filters=[{"Name": "vpc-id", "Values": [v["VpcId"]]}], MaxResults=5
                )["NetworkInterfaces"]
                if nics:
                    found.append(f"{region}:{v['VpcId']}")
        return found

    def kms_rotation():
        kms = client(creds, "kms", region)
        found, checked = [], 0
        for page in kms.get_paginator("list_keys").paginate():
            for key in page["Keys"]:
                if checked >= 200:
                    return found
                checked += 1
                try:
                    meta = kms.describe_key(KeyId=key["KeyId"])["KeyMetadata"]
                    if (
                        meta["KeyManager"] == "CUSTOMER"
                        and meta["KeyState"] == "Enabled"
                        and meta.get("KeySpec") == "SYMMETRIC_DEFAULT"
                        and meta.get("Origin") == "AWS_KMS"
                        and not kms.get_key_rotation_status(KeyId=key["KeyId"])["KeyRotationEnabled"]
                    ):
                        found.append(f"{region}:{key['KeyId']}")
                except ClientError:
                    continue
        return found

    def flow_logs():
        covered = {
            fl["ResourceId"]
            for page in ec2.get_paginator("describe_flow_logs").paginate()
            for fl in page["FlowLogs"]
        }
        return [f"{region}:{v['VpcId']}" for v in vpcs() if v["VpcId"] not in covered]

    def config_recorder():
        status = client(creds, "config", region).describe_configuration_recorder_status()["ConfigurationRecordersStatus"]
        return [] if any(s.get("recording") for s in status) else [region]

    def log_retention():
        logs = client(creds, "logs", region)
        return [
            f"{region}:{g['logGroupName']}"
            for page in logs.get_paginator("describe_log_groups").paginate()
            for g in page["logGroups"]
            if g.get("retentionInDays") and g["retentionInDays"] < 365
        ]

    return run_checks({
        8: open_sg, 9: unencrypted, 11: public_db, 12: default_vpc,
        14: kms_rotation, 15: flow_logs, 16: config_recorder, 19: log_retention,
    })


# ---------------------------------------------------------------- account scan

def scan_account(sts, acct, regions_cfg, workers=6):
    try:
        creds = assume(sts, acct["role_arn"], acct.get("external_id"))
        regions = regions_cfg or [r["RegionName"] for r in client(creds, "ec2", "us-east-1").describe_regions()["Regions"]]
    except Exception as exc:
        msg = f"Could not assume role: {exc}"[:300]
        return {cid: {"status": "error", "count": 0, "resources": [], "error": msg} for cid in CHECKS}

    def task(job):
        kind, region = job
        try:
            if kind == "global":
                out, err = {}, {}
                for o, e in (iam_checks(creds), s3_checks(creds), cloudtrail_checks(creds), budget_checks(creds, acct["id"])):
                    out.update(o)
                    err.update(e)
                return job, out, err
            o, e = region_checks(creds, region)
            return job, o, e
        except Exception as exc:
            ids = GLOBAL_IDS if kind == "global" else REGIONAL_IDS
            return job, {}, {i: f"{type(exc).__name__}: {exc}"[:300] for i in ids}

    jobs = [("global", None)] + [("region", r) for r in regions]
    found = {cid: [] for cid in CHECKS}
    errors = {}
    with ThreadPoolExecutor(max_workers=workers) as ex:
        for job, out, err in ex.map(task, jobs):
            for cid, res in out.items():
                found[cid].extend(res)
            for cid, msg in err.items():
                errors.setdefault(cid, f"{job[1] or 'global'}: {msg}")
    results = {}
    for cid in CHECKS:
        if found[cid]:
            status = "fail"
        elif cid in errors:
            status = "error"
        else:
            status = "pass"
        results[cid] = {
            "status": status,
            "count": len(found[cid]),
            "resources": found[cid][:25],
            "error": errors.get(cid),
        }
    return results


# ---------------------------------------------------------------- report

def account_score(res, only=None):
    total = got = 0
    for cid, r in res.items():
        if r["status"] == "error" or (only and cid not in only):
            continue
        w = WEIGHT[CHECKS[cid]["severity"]]
        total += w
        got += w if r["status"] == "pass" else 0
    return round(100 * got / total) if total else None


def mean_score(values):
    values = [v for v in values if v is not None]
    return round(sum(values) / len(values)) if values else None


def build_report(customer, accounts, results, previous, today):
    today_s = today.isoformat()
    prev_open, prev_fixed = {}, []
    for f in (previous or {}).get("findings", []):
        if f["status"] == "open":
            prev_open[(f["check_id"], f["account_id"])] = f
        elif f["status"] == "fixed":
            prev_fixed.append(f)

    findings = []
    for acct in accounts:
        for cid, r in results[acct["id"]].items():
            key = (cid, acct["id"])
            if r["status"] == "fail":
                findings.append({
                    "check_id": cid, "account_id": acct["id"], "status": "open",
                    "resources": r["count"], "resource_ids": r["resources"][:10], "regions": regions_of(r["resources"]),
                    "first_seen": prev_open[key]["first_seen"] if key in prev_open else today_s,
                    "fixed_on": None,
                })
            elif r["status"] == "error" and key in prev_open:
                findings.append(prev_open[key])
            elif r["status"] == "pass" and key in prev_open:
                findings.append({**prev_open[key], "status": "fixed", "resources": 0, "resource_ids": [], "fixed_on": today_s})

    taken = {(f["check_id"], f["account_id"]) for f in findings}
    cutoff = (today - timedelta(days=30)).isoformat()
    for f in prev_fixed:
        if f.get("fixed_on") and f["fixed_on"] >= cutoff and (f["check_id"], f["account_id"]) not in taken:
            findings.append(f)
    findings.sort(key=lambda f: (f["status"] != "open", -WEIGHT[CHECKS[f["check_id"]]["severity"]], -f["resources"]))

    acct_rows = []
    for a in accounts:
        sev = {s: 0 for s in WEIGHT}
        mine = [f for f in findings if f["account_id"] == a["id"] and f["status"] == "open"]
        for f in mine:
            sev[CHECKS[f["check_id"]]["severity"]] += 1
        acct_rows.append({
            "id": a["id"], "name": a["name"],
            "score": account_score(results[a["id"]]), "open": len(mine), **sev,
        })

    fw_rows = []
    for key, name in FRAMEWORKS.items():
        ids = [c["id"] for c in CATALOG if key in c["frameworks"]]
        failing = []
        for cid in ids:
            n = sum(1 for a in accounts if results[a["id"]][cid]["status"] == "fail")
            if n:
                failing.append({"check_id": cid, "accounts": n})
        failing.sort(key=lambda x: -WEIGHT[CHECKS[x["check_id"]]["severity"]])
        fw_rows.append({
            "key": key, "name": name,
            "score": mean_score([account_score(results[a["id"]], set(ids)) for a in accounts]),
            "checks_total": len(ids), "checks_clean": len(ids) - len(failing), "failing": failing,
        })

    errors = [
        {"account_id": a["id"], "check_id": cid, "message": r["error"]}
        for a in accounts for cid, r in results[a["id"]].items() if r["status"] == "error"
    ]
    open_f = [f for f in findings if f["status"] == "open"]
    sev_count = {s: sum(1 for f in open_f if CHECKS[f["check_id"]]["severity"] == s) for s in WEIGHT}
    return {
        "schema": SCHEMA_VERSION,
        "generated_at": now_utc().isoformat(timespec="seconds"),
        "scan_date": today_s,
        "customer": customer,
        "summary": {
            "score": mean_score([r["score"] for r in acct_rows]),
            "open": len(open_f),
            **sev_count,
            "fixed_recent": sum(1 for f in findings if f["status"] == "fixed"),
            "checks_not_run": len(errors),
        },
        "frameworks": fw_rows,
        "accounts": acct_rows,
        "catalog": CATALOG,
        "findings": findings,
        "errors": errors[:50],
    }


def update_manifest(manifest, report, filename):
    m = manifest or {"schema": SCHEMA_VERSION, "customer": report["customer"], "scans": [], "history": []}
    d, s = report["scan_date"], report["summary"]
    m["source"] = "live"
    m["latest"] = filename
    m["updated_at"] = report["generated_at"]
    m["scans"] = sorted([x for x in m.get("scans", []) if x["date"] != d] + [{"date": d, "file": filename}], key=lambda x: x["date"])[-104:]
    m["history"] = sorted(
        [x for x in m.get("history", []) if x["date"] != d]
        + [{"date": d, "score": s["score"], "open": s["open"], "critical": s["critical"], "high": s["high"]}],
        key=lambda x: x["date"],
    )[-104:]
    return m


# ---------------------------------------------------------------- orchestration

def load_config():
    raw = os.environ.get("CONFIG_JSON")
    if raw:
        return json.loads(raw)
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "config.json")
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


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
        Bucket=bucket, Key=key, Body=json.dumps(obj, separators=(",", ":")).encode("utf-8"),
        ContentType="application/json", CacheControl="no-cache", **kwargs,
    )


def notify(cust, report):
    n = cust.get("notify")
    if not n:
        return
    s = report["summary"]
    boto3.client("ses", config=BOTO_CFG).send_email(
        Source=n["from"],
        Destination={"ToAddresses": n["to"]},
        Message={
            "Subject": {"Data": f"Security dashboard updated: score {s['score']}%"},
            "Body": {"Text": {"Data": (
                f"Your security dashboard has been updated.\n\nScore: {s['score']}%\n"
                f"Open findings: {s['open']} (critical {s['critical']}, high {s['high']})\n"
            )}},
        },
    )


def run_customer(cfg, cust):
    sts = boto3.client("sts", config=BOTO_CFG)
    acct = dict(cust["account"])
    accounts = [acct]
    regions = cust.get("regions") or []
    results = {acct["id"]: scan_account(sts, acct, regions, int(cfg.get("region_workers", 6)))}

    out = cust["output"]
    s3 = boto3.client("s3", config=BOTO_CFG)
    if out.get("role_arn"):
        s3 = client(assume(sts, out["role_arn"], out.get("external_id")), "s3")
    prefix = out.get("prefix", "data/security/")
    manifest = get_json(s3, out["bucket"], prefix + "security-manifest.json")
    previous = get_json(s3, out["bucket"], prefix + manifest["latest"]) if manifest and manifest.get("latest") else None

    today = datetime.now(timezone.utc).date()
    report = build_report(cust["name"], accounts, results, previous, today)
    filename = f"security-{today.isoformat()}.json"
    acl = out.get("acl")
    put_json(s3, out["bucket"], prefix + filename, report, acl)
    put_json(s3, out["bucket"], prefix + "security-manifest.json", update_manifest(manifest, report, filename), acl)
    try:
        notify(cust, report)
    except Exception as exc:
        print(f"Notification failed for {cust['name']}: {exc}")
    return {"customer": cust["name"], "file": filename, "score": report["summary"]["score"], "open": report["summary"]["open"]}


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
            print(f"Scan failed for {cust['name']}: {exc}")
            summary.append({"customer": cust["name"], "error": str(exc)[:300]})
    return summary


if __name__ == "__main__":
    print(json.dumps(lambda_handler({}, None), indent=2))
