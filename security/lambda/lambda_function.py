"""Security and compliance scanner.

Runs in the organization's AWS account using its Lambda execution role, evaluates
31 configuration checks, and writes JSON for the dashboard into the account's S3
bucket. It reads configuration settings only, never stored data, and makes no AI calls.
"""
import csv
import io
import json
import os
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError

SCHEMA_VERSION = "1.0"
SCORING_VERSION = 3
BOTO_CFG = Config(retries={"max_attempts": 6, "mode": "standard"}, user_agent_extra="security-scanner/1.0")
WEIGHT = {"critical": 5, "high": 3, "medium": 2, "low": 1}
FRAMEWORKS = {"HIPAA": "HIPAA-aligned technical checks", "CIS": "CIS AWS Foundations", "SOC2": "SOC 2"}
_FW = {"H": "HIPAA", "C": "CIS", "S": "SOC2"}

REVIEWED = "2026-12-08"
OPTIONAL_IDS = {28, 30}   # GuardDuty, Security Hub: shown as findings, left out of the score while off
DROP_WHEN_NA = {29}       # an old open finding is dropped (not marked fixed) when the service is off
_P = "https://aws.amazon.com/"


def _cost(label, level, note, url):
    return {"label": label, "level": level, "note": note, "url": url, "reviewed": REVIEWED}


COSTS = {
    1: _cost("Free", 0, "No AWS charge to turn on MFA.", _P + "iam/pricing/"),
    2: _cost("Free", 0, "No AWS charge to enforce MFA.", _P + "iam/pricing/"),
    3: _cost("Free", 0, "No AWS charge to rotate keys.", _P + "iam/pricing/"),
    4: _cost("Free", 0, "No AWS charge to remove unused identities.", _P + "iam/pricing/"),
    5: _cost("Free", 0, "No AWS charge to set a password policy.", _P + "iam/pricing/"),
    6: _cost("Free", 0, "Block Public Access has no charge.", _P + "s3/pricing/"),
    7: _cost("$", 1, "SSE-S3 is free. SSE-KMS adds key and request charges.", _P + "s3/pricing/"),
    8: _cost("Free", 0, "Changing security group rules has no charge.", _P + "ec2/pricing/"),
    9: _cost("$", 1, "Encryption is free. A KMS key, if used, has a small monthly charge.", _P + "ebs/pricing/"),
    10: _cost("$", 1, "The first copy of management events is free. Extra trails, data events and log storage are charged.", _P + "cloudtrail/pricing/"),
    11: _cost("Free", 0, "Changing the setting has no charge.", _P + "rds/pricing/"),
    12: _cost("Free", 0, "VPCs have no charge.", _P + "vpc/pricing/"),
    13: _cost("Free", 0, "Log file validation has no charge.", _P + "cloudtrail/pricing/"),
    14: _cost("$", 1, "Customer managed keys have a small monthly charge.", _P + "kms/pricing/"),
    15: _cost("$$", 2, "Flow logs are charged for log delivery and storage, so busy networks cost more.", _P + "vpc/pricing/"),
    16: _cost("$$", 2, "AWS Config is charged per item recorded and per rule evaluation.", _P + "config/pricing/"),
    17: _cost("Free", 0, "A bucket policy has no charge.", _P + "s3/pricing/"),
    18: _cost("Free", 0, "Editing IAM policies has no charge.", _P + "iam/pricing/"),
    19: _cost("$", 1, "Setting retention has no charge. Longer retention increases log storage charges, and archiving to S3 adds storage cost.", _P + "cloudwatch/pricing/"),
    20: _cost("Free", 0, "The first budgets are free. Extra budgets have a small daily charge.", _P + "aws-cost-management/aws-budgets/pricing/"),
    21: _cost("Free", 0, "Deleting keys has no charge.", _P + "iam/pricing/"),
    22: _cost("Free", 0, "Requiring IMDSv2 has no charge.", _P + "ec2/pricing/"),
    23: _cost("Free", 0, "Instance roles have no charge.", _P + "iam/pricing/"),
    24: _cost("$", 1, "Point-in-time recovery is charged per GB of table size per month.", _P + "dynamodb/pricing/"),
    25: _cost("Free", 0, "Editing IAM policies has no charge.", _P + "lambda/pricing/"),
    26: _cost("Free", 0, "Changing the URL auth type has no charge.", _P + "lambda/pricing/"),
    27: _cost("$ to $$$", 3, "Recording more resource types raises AWS Config charges.", _P + "config/pricing/"),
    28: _cost("$$", 2, "GuardDuty is a paid service with a free trial.", _P + "guardduty/pricing/"),
    29: _cost("$$", 2, "Needs GuardDuty, which is a paid service.", _P + "guardduty/pricing/"),
    30: _cost("$$", 2, "Security Hub is a paid service and also relies on AWS Config.", _P + "security-hub/pricing/"),
    31: _cost("$$", 2, "WAF is charged per web ACL, per rule and per request.", _P + "waf/pricing/"),
}


def _check(cid, name, severity, service, fw, why, fix):
    return {
        "id": cid,
        "name": name,
        "severity": severity,
        "service": service,
        "frameworks": [_FW[x] for x in fw],
        "why": why,
        "fix": fix.split("|"),
        "cost": COSTS[cid],
        "optional": cid in OPTIONAL_IDS,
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
           "Create an organization or multi-region trail|Send logs to a protected S3 bucket"),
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
    _check(18, "IAM access that is too broad", "high", "IAM", "HCS",
           "Full access, to everything or to a whole service, magnifies any compromise.",
            "Remove full access|Grant only what is needed|Keep one admin with MFA"),
    _check(19, "Log retention is too short", "low", "CloudWatch", "HS",
           "Log groups kept for less than the required minimum (90 days, or 365 days when HIPAA is in scope) leave gaps for investigations and audits.",
           "Set log group retention to at least 90 days, or 365 days when HIPAA is in scope|Archive older logs to S3"),
    _check(20, "No budget alerts are set", "low", "Budgets", "S",
           "Missing alerts let spending anomalies run unnoticed.",
           "Create a monthly budget|Add alerts at 80 and 100 percent"),
    _check(21, "Root account has access keys", "critical", "IAM", "HCS",
           "Access keys for the root user give unrestricted, long-lived access to the whole account.",
           "Sign in as the root user|Delete every root access key|Use IAM roles or SSO for programmatic access"),
    _check(22, "EC2 instances do not require IMDSv2", "high", "EC2", "CS",
           "Instances that still allow IMDSv1 can have their role credentials stolen through server-side request forgery.",
           "Set the instance metadata option HttpTokens to required|Set the account default to require IMDSv2|Check that applications use IMDSv2 first"),
    _check(23, "EC2 instances without an IAM role", "low", "EC2", "CS",
           "Instances without a role tend to use stored access keys, which are harder to protect and rotate.",
           "Create a role with only the permissions the workload needs|Attach it as the instance profile|Remove any access keys stored on the instance"),
    _check(24, "DynamoDB tables without point-in-time recovery", "medium", "DynamoDB", "HS",
           "Without point-in-time recovery, an accidental delete or bad write cannot be rolled back.",
           "Turn on point-in-time recovery for each table|Set a backup plan for tables that need longer retention"),
    _check(25, "Lambda functions with wildcard permissions", "high", "Lambda", "HS",
           "A function role that can do everything turns any code flaw into full account access.",
           "Find the function's execution role|Replace administrator or wildcard policies with scoped permissions|Use IAM Access Analyzer to see which actions are actually used"),
    _check(26, "Lambda function URLs without authentication", "high", "Lambda", "HS",
           "A function URL with no authentication can be called by anyone on the internet.",
           "Switch the URL auth type to AWS_IAM|Or put the function behind API Gateway with an authorizer|Delete URLs that are no longer needed"),
    _check(27, "AWS Config does not record all resource types", "medium", "Config", "HCS",
           "A recorder that skips resource types leaves blind spots in change history and compliance checks.",
           "Edit the recorder|Choose to record all supported resource types"),
    _check(28, "GuardDuty not enabled", "medium", "GuardDuty", "HS",
           "Without GuardDuty, suspicious activity such as credential misuse or crypto mining is not detected.",
           "Enable GuardDuty in each region in use|Send findings to an alert channel"),
    _check(29, "GuardDuty has open high-severity findings", "high", "GuardDuty", "HS",
           "Unresolved high-severity findings indicate active or likely compromise.",
           "Open each finding in the GuardDuty console|Investigate and contain the affected resource|Archive the finding once resolved"),
    _check(30, "Security Hub not enabled", "medium", "Security Hub", "HS",
           "Security Hub gathers findings from several services and runs ongoing standards checks in one place.",
           "Enable Security Hub in each region in use|Choose the standards that apply"),
    _check(31, "Public entry points without a web application firewall", "medium", "WAF", "HS",
           "Internet-facing load balancers and CloudFront distributions without WAF are exposed to common web attacks.",
           "Create a web ACL with the AWS managed rule groups|Associate it with each public load balancer or distribution|Start in count mode to check for false positives"),
]
CHECKS = {c["id"]: c for c in CATALOG}
GLOBAL_IDS = (1, 2, 3, 4, 5, 6, 7, 10, 13, 17, 18, 20, 21, 31)
REGIONAL_IDS = (8, 9, 11, 12, 14, 15, 16, 19, 22, 23, 24, 25, 26, 27, 28, 29, 30, 31)
# Checks that report "not applicable" (excluded from the score) when no relevant resource exists
NA_CAPABLE = {22, 23, 24, 25, 26, 27, 29, 31}


class Result(list):
    """Failing resources for a check, plus whether the check applied to anything at all."""

    def __init__(self, items=(), applicable=True):
        super().__init__(items)
        self.applicable = applicable


def _is_subscription_required(exc):
    return isinstance(exc, ClientError) and exc.response.get("Error", {}).get("Code") == "SubscriptionRequiredException"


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


def doc_allows_all(doc):
    return any(
        s.get("Effect") == "Allow" and "*" in as_list(s.get("Action")) and "*" in as_list(s.get("Resource"))
        for s in statements(doc)
    )


def role_is_admin(iam, role_name, cache, lock=None):
    if lock:
        with lock:
            if role_name in cache:
                return cache[role_name]
    elif role_name in cache:
        return cache[role_name]
    admin = False
    try:
        for page in iam.get_paginator("list_attached_role_policies").paginate(RoleName=role_name):
            for att in page["AttachedPolicies"]:
                if att["PolicyArn"].endswith("/AdministratorAccess"):
                    admin = True
                    continue
                pol = iam.get_policy(PolicyArn=att["PolicyArn"])["Policy"]
                doc = iam.get_policy_version(PolicyArn=att["PolicyArn"], VersionId=pol["DefaultVersionId"])["PolicyVersion"]["Document"]
                admin = admin or doc_allows_all(doc)
        for page in iam.get_paginator("list_role_policies").paginate(RoleName=role_name):
            for name in page["PolicyNames"]:
                doc = iam.get_role_policy(RoleName=role_name, PolicyName=name)["PolicyDocument"]
                admin = admin or doc_allows_all(doc)
    except ClientError as exc:
        if exc.response["Error"]["Code"] != "NoSuchEntity":
            raise
    if lock:
        with lock:
            cache[role_name] = admin
    else:
        cache[role_name] = admin
    return admin


def memo(fn):
    box = []

    def get():
        if not box:
            box.append(fn())
        return box[0]

    return get


def client(creds, service, region=None):
    return boto3.session.Session(**(creds or {})).client(service, region_name=region, config=BOTO_CFG)


def run_checks(table):
    out, err = {}, {}
    for cid, fn in table.items():
        try:
            res = fn()
            out[cid] = res if isinstance(res, Result) else Result(res)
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
        pages = list(iam.get_paginator("get_account_authorization_details").paginate())

        def access(doc):
            if doc_allows_all(doc):
                return {"full access"}
            return {a.split(":")[0].lower()
                    for s in statements(doc)
                    if s.get("Effect") == "Allow" and "*" in as_list(s.get("Resource"))
                    for a in as_list(s.get("Action")) if a.endswith(":*")}

        managed = {pol["Arn"]: access(ver["Document"])
                   for page in pages for pol in page["Policies"]
                   for ver in pol["PolicyVersionList"] if ver["IsDefaultVersion"]}
        kinds = (
            ("user", "UserDetailList", "UserName", "UserPolicyList"),
            ("group", "GroupDetailList", "GroupName", "GroupPolicyList"),
            ("role", "RoleDetailList", "RoleName", "RolePolicyList"),
        )
        found = []
        for page in pages:
            for kind, items, name_key, inline_key in kinds:
                for item in page[items]:
                    if item.get("Path", "").startswith("/aws-service-role/"):
                        continue
                    wide = set()
                    for p in item.get("AttachedManagedPolicies", []):
                        wide |= managed.get(p["PolicyArn"], set())
                    for p in item.get(inline_key, []):
                        wide |= access(p["PolicyDocument"])
                    if wide:
                        shown = ["full access"] if "full access" in wide else sorted(wide)
                        found.append(f"{kind} {item[name_key]} ({', '.join(shown)})")
        return found

    def root_keys():
        summary = iam.get_account_summary()["SummaryMap"]
        return [] if summary.get("AccountAccessKeysPresent", 0) == 0 else ["root access key present"]

    return run_checks({1: root_mfa, 2: no_mfa, 3: old_keys, 4: unused, 5: password_policy, 18: wildcard, 21: root_keys})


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


def cloudfront_checks(creds):
    def waf_cloudfront():
        cf = client(creds, "cloudfront")
        dists = [
            d for page in cf.get_paginator("list_distributions").paginate()
            for d in (page.get("DistributionList", {}).get("Items") or [])
        ]
        return Result([f"cloudfront:{d['Id']}" for d in dists if not d.get("WebACLId")], applicable=bool(dists))

    return run_checks({31: waf_cloudfront})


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


def region_checks(creds, region, retention_days=90, role_cache=None, role_lock=None):
    role_cache = role_cache if role_cache is not None else {}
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
            if g.get("retentionInDays") and g["retentionInDays"] < retention_days
        ]

    instances = memo(lambda: [
        i for page in ec2.get_paginator("describe_instances").paginate()
        for r in page["Reservations"] for i in r["Instances"]
        if i["State"]["Name"] not in ("terminated", "shutting-down")
    ])

    def imds_v2():
        inst = instances()
        return Result([f"{region}:{i['InstanceId']}" for i in inst
                       if i.get("MetadataOptions", {}).get("HttpTokens") != "required"], applicable=bool(inst))

    def no_instance_role():
        inst = instances()
        return Result([f"{region}:{i['InstanceId']}" for i in inst if not i.get("IamInstanceProfile")], applicable=bool(inst))

    def dynamodb_pitr():
        ddb = client(creds, "dynamodb", region)
        tables = [t for page in ddb.get_paginator("list_tables").paginate() for t in page["TableNames"]][:200]
        bad = []
        for t in tables:
            desc = ddb.describe_continuous_backups(TableName=t)["ContinuousBackupsDescription"]
            if desc.get("PointInTimeRecoveryDescription", {}).get("PointInTimeRecoveryStatus") != "ENABLED":
                bad.append(f"{region}:{t}")
        return Result(bad, applicable=bool(tables))

    lam = client(creds, "lambda", region)
    functions = memo(lambda: [f for page in lam.get_paginator("list_functions").paginate() for f in page["Functions"]][:300])

    def lambda_wildcard_roles():
        iam = client(creds, "iam")
        fns = functions()
        bad = [f"{region}:{f['FunctionName']}" for f in fns if role_is_admin(iam, f["Role"].split("/")[-1], role_cache, role_lock)]
        return Result(bad, applicable=bool(fns))

    def lambda_open_urls():
        fns = functions()
        bad = []
        for f in fns:
            try:
                cfgs = lam.list_function_url_configs(FunctionName=f["FunctionName"])["FunctionUrlConfigs"]
            except ClientError as exc:
                if exc.response["Error"]["Code"] == "ResourceNotFoundException":
                    continue
                raise
            if any(c.get("AuthType") == "NONE" for c in cfgs):
                bad.append(f"{region}:{f['FunctionName']}")
        return Result(bad, applicable=bool(fns))

    def config_all_types():
        recorders = client(creds, "config", region).describe_configuration_recorders()["ConfigurationRecorders"]
        incomplete = recorders and not all(r.get("recordingGroup", {}).get("allSupported") for r in recorders)
        return Result([region] if incomplete else [], applicable=bool(recorders))

    gd = client(creds, "guardduty", region)

    def _detectors():
        try:
            return gd.list_detectors()["DetectorIds"]
        except ClientError as exc:
            if _is_subscription_required(exc):
                return []
            raise

    detectors = memo(_detectors)

    def guardduty_enabled():
        on = any(gd.get_detector(DetectorId=d).get("Status") == "ENABLED" for d in detectors())
        return [] if on else [region]

    def guardduty_open_findings():
        ids = detectors()
        found = []
        for d in ids:
            criteria = {"Criterion": {"severity": {"Gte": 7}, "service.archived": {"Eq": ["false"]}}}
            count, token = 0, None
            while True:
                kwargs = {"DetectorId": d, "FindingCriteria": criteria, "MaxResults": 50}
                if token:
                    kwargs["NextToken"] = token
                page = gd.list_findings(**kwargs)
                count += len(page["FindingIds"])
                token = page.get("NextToken")
                if not token or count >= 1000:
                    break
            if count:
                found.append(f"{region}: {count} open high-severity findings")
        return Result(found, applicable=bool(ids))

    def security_hub_enabled():
        try:
            client(creds, "securityhub", region).describe_hub()
            return []
        except ClientError as exc:
            code = exc.response.get("Error", {}).get("Code")
            if code in ("InvalidAccessException", "ResourceNotFoundException") or _is_subscription_required(exc):
                return [region]
            raise

    def waf_on_load_balancers():
        elb = client(creds, "elbv2", region)
        waf = client(creds, "wafv2", region)
        public = [
            lb for page in elb.get_paginator("describe_load_balancers").paginate() for lb in page["LoadBalancers"]
            if lb.get("Type") == "application" and lb.get("Scheme") == "internet-facing"
        ]
        bad = []
        for lb in public:
            if not waf.get_web_acl_for_resource(ResourceArn=lb["LoadBalancerArn"]).get("WebACL"):
                bad.append(f"{region}:{lb['LoadBalancerName']}")
        return Result(bad, applicable=bool(public))

    return run_checks({
        8: open_sg, 9: unencrypted, 11: public_db, 12: default_vpc,
        14: kms_rotation, 15: flow_logs, 16: config_recorder, 19: log_retention,
        22: imds_v2, 23: no_instance_role, 24: dynamodb_pitr, 25: lambda_wildcard_roles, 26: lambda_open_urls,
        27: config_all_types, 28: guardduty_enabled, 29: guardduty_open_findings, 30: security_hub_enabled,
        31: waf_on_load_balancers,
    })


# ---------------------------------------------------------------- account scan

def scan_account(acct_id, regions_cfg, workers=6, retention_days=90):
    creds = {}
    try:
        regions = regions_cfg or [r["RegionName"] for r in client(creds, "ec2", "us-east-1").describe_regions()["Regions"]]
    except Exception as exc:
        msg = f"Could not list regions: {exc}"[:300]
        return {cid: {"status": "error", "count": 0, "resources": [], "error": msg} for cid in CHECKS}

    role_cache = {}
    role_lock = threading.Lock()

    def task(job):
        kind, region = job
        try:
            if kind == "global":
                out, err = {}, {}
                for o, e in (
                    iam_checks(creds),
                    s3_checks(creds),
                    cloudtrail_checks(creds),
                    cloudfront_checks(creds),
                    budget_checks(creds, acct_id),
                ):
                    out.update(o)
                    err.update(e)
                return job, out, err
            o, e = region_checks(creds, region, retention_days, role_cache, role_lock)
            return job, o, e
        except Exception as exc:
            ids = GLOBAL_IDS if kind == "global" else REGIONAL_IDS
            return job, {}, {i: f"{type(exc).__name__}: {exc}"[:300] for i in ids}

    jobs = [("global", None)] + [("region", r) for r in regions]
    found = {cid: [] for cid in CHECKS}
    applicable = {cid: False for cid in CHECKS}
    errors = {}
    with ThreadPoolExecutor(max_workers=workers) as ex:
        for job, out, err in ex.map(task, jobs):
            for cid, res in out.items():
                found[cid].extend(res)
                applicable[cid] = applicable[cid] or getattr(res, "applicable", True)
            for cid, msg in err.items():
                errors.setdefault(cid, f"{job[1] or 'global'}: {msg}")
    results = {}
    for cid in CHECKS:
        if found[cid]:
            status = "fail"
        elif cid in errors:
            status = "error"
        elif cid in NA_CAPABLE and not applicable[cid]:
            status = "na"
        else:
            status = "pass"
        results[cid] = {
            "status": status,
            "count": len(found[cid]),
            "resources": found[cid],
            "error": errors.get(cid),
        }
    return results


# ---------------------------------------------------------------- report

def score_counts(res, only=None):
    """Returns (applicable, passed). Each check is worth one mark, whatever its severity.
    Checks that could not run, are not applicable, or are optional and failing (service off) are left out."""
    applicable = passed = 0
    for cid, r in res.items():
        if r["status"] in ("error", "na") or (only and cid not in only):
            continue
        if cid in OPTIONAL_IDS and r["status"] == "fail":
            continue
        applicable += 1
        passed += 1 if r["status"] == "pass" else 0
    return applicable, passed


def account_score(res, only=None):
    applicable, passed = score_counts(res, only)
    return round(100 * passed / applicable) if applicable else None


def mean_score(values):
    values = [v for v in values if v is not None]
    return round(sum(values) / len(values)) if values else None


def resource_key(cid, label):
    # checks 18 and 29 add details that can change between scans
    if cid == 18:
        return label.split(" (")[0]
    if cid == 29:
        return label.split(":")[0]
    return label


def update_history(history, previous, results, today_s):
    if history is None:
        history = {"open": {}, "fixed": []}
        for f in (previous or {}).get("findings", []):
            if f["status"] == "open":
                history["open"][f"{f['check_id']}|{f['account_id']}"] = {
                    resource_key(f["check_id"], r): [r, f["first_seen"]] for r in f["resource_ids"]
                }
    for acct_id, checks in results.items():
        for cid, r in checks.items():
            slot = f"{cid}|{acct_id}"
            before = history["open"].get(slot, {})
            now = {}
            for label in r["resources"]:
                k = resource_key(cid, label)
                now[k] = [label, before.get(k, [label, today_s])[1]]
            if r.get("error"):
                history["open"][slot] = {**before, **now}
                continue
            if not (r["status"] == "na" and cid in DROP_WHEN_NA):
                history["fixed"] += [
                    {"check_id": cid, "account_id": acct_id, "resource": label,
                     "open_since": since, "fixed_on": today_s}
                    for k, (label, since) in before.items() if k not in now
                ]
            history["open"][slot] = now
            history["fixed"] = [x for x in history["fixed"]
                                if not (x["check_id"] == cid and x["account_id"] == acct_id
                                        and resource_key(cid, x["resource"]) in now)]
    return history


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
                    "resources": r["count"], "resource_ids": r["resources"], "regions": regions_of(r["resources"]),
                    "first_seen": prev_open[key]["first_seen"] if key in prev_open else today_s,
                    "fixed_on": None,
                })
            elif r["status"] == "error" and key in prev_open:
                findings.append(prev_open[key])
            elif r["status"] == "na" and cid in DROP_WHEN_NA:
                continue
            elif r["status"] in ("pass", "na") and key in prev_open:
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
        failing, optional, clean = [], [], 0
        for cid in ids:
            states = [results[a["id"]][cid]["status"] for a in accounts]
            n = states.count("fail")
            if n:
                (optional if cid in OPTIONAL_IDS else failing).append({"check_id": cid, "accounts": n})
            elif "pass" in states:
                clean += 1
        failing.sort(key=lambda x: -WEIGHT[CHECKS[x["check_id"]]["severity"]])
        fw_rows.append({
            "key": key, "name": name,
            "score": mean_score([account_score(results[a["id"]], set(ids)) for a in accounts]),
            "checks_total": clean + len(failing), "checks_clean": clean,
            "failing": failing, "optional": optional,
        })

    errors = [
        {"account_id": a["id"], "check_id": cid, "message": r["error"]}
        for a in accounts for cid, r in results[a["id"]].items() if r["status"] == "error"
    ]
    open_f = [f for f in findings if f["status"] == "open"]
    sev_count = {s: sum(1 for f in open_f if CHECKS[f["check_id"]]["severity"] == s) for s in WEIGHT}
    check_rows = []
    for c in CATALOG:
        states = [results[a["id"]][c["id"]]["status"] for a in accounts]
        if "fail" in states:
            st = "optional" if c["id"] in OPTIONAL_IDS else "fail"
        elif "error" in states:
            st = "error"
        elif all(x == "na" for x in states):
            st = "na"
        else:
            st = "pass"
        check_rows.append({"check_id": c["id"], "status": st})
        
    counts = [score_counts(results[a["id"]]) for a in accounts]
    applicable_n = sum(c[0] for c in counts)
    passed_n = sum(c[1] for c in counts)
    return {
        "schema": SCHEMA_VERSION,
        "scoring_version": SCORING_VERSION,
        "generated_at": now_utc().isoformat(timespec="seconds"),
        "scan_date": today_s,
        "organization": customer,
        "summary": {
            "score": mean_score([r["score"] for r in acct_rows]),
            "open": len(open_f),
            **sev_count,
            "fixed_recent": sum(1 for f in findings if f["status"] == "fixed"),
            "checks_not_run": len(errors),
            "not_applicable": sum(1 for a in accounts for r in results[a["id"]].values() if r["status"] == "na"),
            "applicable": applicable_n,
            "passed": passed_n,
            "failed": applicable_n - passed_n,
        },
        "frameworks": fw_rows,
        "accounts": acct_rows,
        "catalog": CATALOG,
        "check_status": check_rows,
        "findings": findings,
        "errors": errors[:50],
    }


def update_manifest(manifest, report, filename):
    m = manifest or {"schema": SCHEMA_VERSION, "organization": report["organization"], "scans": [], "history": []}
    d, s = report["scan_date"], report["summary"]
    m["source"] = "live"
    m["latest"] = filename
    m["updated_at"] = report["generated_at"]
    m["scans"] = sorted([x for x in m.get("scans", []) if x["date"] != d] + [{"date": d, "file": filename}], key=lambda x: x["date"])[-104:]
    m["history"] = sorted(
        [x for x in m.get("history", []) if x["date"] != d]
        + [{"date": d, "score": s["score"], "open": s["open"], "critical": s["critical"], "high": s["high"], "v": SCORING_VERSION}],
        key=lambda x: x["date"],
    )[-104:]
    return m


def build_summary(report, link="security-dashboard.html", source="live"):
    """Small file read by the overview page. Written next to the scan results."""
    s = report["summary"]
    if s["critical"] or s["high"]:
        headline = f"{s['critical']} critical and {s['high']} high findings open"
    else:
        headline = "No critical or high findings open"
    not_scored = len(report["catalog"]) - s["applicable"]
    breakdown = [{"label": "Checks passed", "value": f"{s['passed']} of {s['applicable']}"}]
    breakdown += [{"label": f["name"], "value": "n/a" if f["score"] is None else f"{f['score']}%"} for f in report["frameworks"]]
    return {
        "schema": SCHEMA_VERSION, "pillar": "security", "title": "Security", "organization": report["organization"],
        "account_id": (report.get("accounts") or [{}])[0].get("id"),
        "score": s["score"], "as_of": report["scan_date"], "source": source, "headline": headline,
        "metrics": [
            {"label": "Passed", "value": str(s["passed"])},
            {"label": "Failed", "value": str(s["failed"])},
            {"label": "Optional (off)", "value": str(not_scored - s.get("not_applicable", 0) - s["checks_not_run"])},
            {"label": "Not applicable", "value": str(s.get("not_applicable", 0))},
            {"label": "Critical", "value": str(s["critical"])},
            {"label": "High", "value": str(s["high"])},
        ],
        "breakdown": breakdown, "link": link,
    }


# ---------------------------------------------------------------- orchestration

def load_config():
    raw = os.environ.get("CONFIG_JSON")
    if raw and raw.strip():
        return json.loads(raw)
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "config.json")
    if os.path.exists(path):
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    return {}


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


def _caller_account_id():
    return boto3.client("sts", config=BOTO_CFG).get_caller_identity()["Account"]


def normalize_targets(cfg):
    if cfg.get("organizations"):
        return cfg["organizations"]
    acct_cfg = dict(cfg.get("account") or {})
    acct_id = acct_cfg.get("id") or _caller_account_id()
    return [{
        "name": cfg.get("name") or f"account-{acct_id}",
        "account": {"id": acct_id, "name": acct_cfg.get("name") or acct_id},
        "regions": cfg.get("regions") or [],
        "hipaa_in_scope": cfg.get("hipaa_in_scope", False),
        "output": cfg.get("output") or {},
        "notify": cfg.get("notify"),
    }]


def run_customer(cfg, cust):
    acct = dict(cust["account"])
    acct_id = acct.get("id") or _caller_account_id()
    acct["id"] = acct_id
    acct.setdefault("name", acct_id)
    accounts = [acct]
    regions = cust.get("regions") or []
    retention = 365 if cust.get("hipaa_in_scope") else 90
    results = {acct_id: scan_account(acct_id, regions, int(cfg.get("region_workers", 6)), retention)}

    out = cust["output"]
    s3 = boto3.client("s3", config=BOTO_CFG)
    prefix = out.get("prefix", "data/security/")
    if prefix and not prefix.endswith("/"):
        prefix += "/"
    manifest = get_json(s3, out["bucket"], prefix + "security-manifest.json")
    previous = get_json(s3, out["bucket"], prefix + manifest["latest"]) if manifest and manifest.get("latest") else None

    today = datetime.now(timezone.utc).date()
    report = build_report(cust["name"], accounts, results, previous, today)
    report["settings"] = {"log_retention_days": retention}
    history = update_history(get_json(s3, out["bucket"], prefix + "history.json"), previous, results, report["scan_date"])
    put_json(s3, out["bucket"], prefix + "history.json", history, out.get("acl"))
    filename = f"security-{today.isoformat()}.json"
    acl = out.get("acl")
    put_json(s3, out["bucket"], prefix + filename, report, acl)
    put_json(s3, out["bucket"], prefix + "security-manifest.json", update_manifest(manifest, report, filename), acl)
    put_json(s3, out["bucket"], prefix + "summary.json", build_summary(report), acl)
    try:
        notify(cust, report)
    except Exception as exc:
        print(f"Notification failed for {cust['name']}: {exc}")
    return {"organization": cust["name"], "file": filename, "score": report["summary"]["score"], "open": report["summary"]["open"]}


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
            print(f"Scan failed for {cust['name']}: {exc}")
            summary.append({"organization": cust["name"], "error": str(exc)[:300]})
    return summary


if __name__ == "__main__":
    print(json.dumps(lambda_handler({}, None), indent=2))