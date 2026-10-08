# AWS security and compliance scanner

A scheduled Lambda function scans one customer AWS account through a read-only role, evaluates 20 configuration checks, and writes JSON into the customer's S3 bucket. A single HTML page, in the same theme as the cost dashboard, reads that JSON and displays the results. This version covers a single account per customer.

## Files

| File | Purpose |
|---|---|
| `lambda/lambda_function.py` | Scanner. Runs in the provider account. |
| `lambda/config.example.json` | Customer and account settings. |
| `dashboard/security-dashboard.html` | Viewer. Placed once in the customer's bucket. |
| `sample-data/` | Demo JSON, copied into the demo repository by `scripts/build_demo.py`. |
| `tools/make_sample_data.py` | Builds the demo JSON using the same report builder as the Lambda. |
| `data/security/security-manifest.json` | In the customer's bucket. Index of scans and score history. Updated on every run. |
| `data/security/security-YYYY-MM-DD.json` | In the customer's bucket. Full results of one scan. |

## Flow

1. EventBridge starts the Lambda on a schedule (weekly by default).
2. The Lambda assumes `SecurityScanReadOnly` in each customer account.
3. It evaluates the checks, compares with the previous scan, and computes scores.
4. It writes `security-YYYY-MM-DD.json` and updates `security-manifest.json` in the customer's bucket.
5. It sends an optional "dashboard updated" email.

The dashboard contains no scoring logic. All calculations are done in the Lambda.

## Customer setup

### 1. Read-only role in each scanned account

Name: `SecurityScanReadOnly`

Managed policies: `SecurityAudit` and `ViewOnlyAccess`

Trust policy:

```json
{
  "Version": "2012-10-17",
  "Statement": [{
    "Effect": "Allow",
    "Principal": { "AWS": "arn:aws:iam::PROVIDER_ACCOUNT_ID:role/SecurityScannerLambdaRole" },
    "Action": "sts:AssumeRole",
    "Condition": { "StringEquals": { "sts:ExternalId": "CUSTOMER_EXTERNAL_ID" } }
  }]
}
```

The role, the dashboard bucket, and the output role can also be created with the CloudFormation template in `shared/cloudformation/customer-setup.yaml`.

### 2. Dashboard bucket

Create a bucket using the name pattern provided, then choose one access method for the provider's Lambda.

**Option A: role.** Create `SecurityScanOutputWriter` with the trust policy above and this permission policy:

```json
{
  "Version": "2012-10-17",
  "Statement": [{
    "Effect": "Allow",
    "Action": ["s3:GetObject", "s3:PutObject"],
    "Resource": "arn:aws:s3:::BUCKET_NAME/data/*"
  }, {
    "Effect": "Allow",
    "Action": "s3:ListBucket",
    "Resource": "arn:aws:s3:::BUCKET_NAME"
  }]
}
```

`s3:ListBucket` lets the first run see that no earlier scan exists. Without it, S3 returns an access error instead of "not found".

**Option B: bucket policy.** Grant the provider's Lambda role the same permissions on the bucket and `BUCKET_NAME/data/*`.

For buckets with ACLs enabled, add `"acl": "bucket-owner-full-control"` to the customer's `output` block and include `s3:PutObjectAcl` in the permissions. New buckets do not need this.

Upload `security-dashboard.html` to the bucket root. The scanner writes its files to `data/security/`. How the team opens the page (CloudFront, presigned link, internal site) is the customer's choice, provided the HTML and the `data/` folder are served from the same location.

## Provider setup

### Lambda execution role: `SecurityScannerLambdaRole`

```json
{
  "Version": "2012-10-17",
  "Statement": [
    { "Effect": "Allow", "Action": "sts:AssumeRole", "Resource": "arn:aws:iam::*:role/SecurityScan*" },
    { "Effect": "Allow", "Action": ["logs:CreateLogGroup", "logs:CreateLogStream", "logs:PutLogEvents"], "Resource": "*" },
    { "Effect": "Allow", "Action": "ses:SendEmail", "Resource": "*" }
  ]
}
```

Add S3 permissions on the customer bucket only when using Option B.

### Function

| Setting | Value |
|---|---|
| Runtime | Python 3.12 |
| Handler | `lambda_function.lambda_handler` |
| Timeout | 900 seconds |
| Memory | 1024 MB |
| Environment variable | `CONFIG_JSON` containing the contents of the config file |
| Package | `lambda_function.py` only. `boto3` is included in the runtime. |

Schedule: EventBridge rule `cron(0 2 ? * MON *)` for weekly runs. To scan one customer, invoke with `{"customers": ["Example Company"]}`.

Deploy the Lambda in a region close to the customers' buckets. Scans read configuration through free read APIs and need no paid cost API.

## Checks

| # | Check | Severity | How it is evaluated |
|---|---|---|---|
| 1 | Root account MFA | Critical | Account summary shows MFA enabled |
| 2 | IAM users without MFA | High | Credential report: console password enabled and no MFA |
| 3 | Access keys older than 90 days | Medium | Credential report: active key last rotated over 90 days ago |
| 4 | Unused IAM users and roles | Medium | No password or key use in 90 days; roles by last-used date (first 300, service-linked roles excluded) |
| 5 | Weak password policy | Medium | Length below 14, missing character classes, or reuse prevention below 5 |
| 6 | Public S3 buckets | Critical | Public access block not fully on, and a public policy or public ACL grant |
| 7 | S3 buckets without encryption | High | No default encryption configuration |
| 8 | Security groups open on SSH or RDP | High | Ports 22 or 3389 (or all traffic) open to `0.0.0.0/0` or `::/0` |
| 9 | Unencrypted EBS volumes and databases | High | Volumes and RDS instances without encryption |
| 10 | CloudTrail not in all regions | Critical | No logging multi-region trail |
| 11 | Publicly accessible databases | Critical | RDS instances flagged publicly accessible |
| 12 | Default VPC in use | Low | Default VPC contains network interfaces |
| 13 | CloudTrail log file validation off | Medium | Any trail without validation |
| 14 | KMS key rotation disabled | Medium | Customer managed symmetric keys without rotation (first 200 per region) |
| 15 | VPC flow logs disabled | Medium | VPC without a flow log |
| 16 | AWS Config not enabled | Medium | Region without an active configuration recorder |
| 17 | S3 buckets accept non-HTTPS requests | Medium | No bucket policy denying requests without secure transport |
| 18 | Wildcard admin IAM policies | High | Attached customer managed policy allowing all actions on all resources |
| 19 | Log retention too short | Low | Log group with retention under 365 days |
| 20 | No budget alerts | Low | No budgets defined |

Scores are weighted by severity (critical 5, high 3, medium 2, low 1). A check that cannot run, for example because of missing permissions, is excluded from the score and listed in the "checks that could not run" section of the dashboard.

## Data format

`security-manifest.json`

```json
{
  "schema": "1.0",
  "customer": "Sample Company",
  "source": "demo",
  "latest": "security-2026-10-04.json",
  "updated_at": "2026-10-04T02:00:00+00:00",
  "scans": [{ "date": "2026-10-04", "file": "security-2026-10-04.json" }],
  "history": [{ "date": "2026-10-04", "score": 69, "open": 8, "critical": 1, "high": 1 }]
}
```

`security-YYYY-MM-DD.json` contains these sections: `summary`, `frameworks`, `accounts` (the scanned account), `catalog` (check names, severities, explanations, fix steps, framework tags), `findings` (open and recently fixed, with affected resource identifiers and the regions they are in), and `errors`.

## Local preview

```
python tools/make_sample_data.py
python -m http.server 8000
```

Open `http://localhost:8000/security-dashboard.html`. The page must be served over HTTP; opening the file directly from disk blocks the data request.

The dashboard header and footer settings (`DATA_BASE`, `LINKEDIN_URL`, `GITHUB_URL`) are at the top of the script block in `security-dashboard.html`.

## Scope notes

HIPAA-aligned results cover technical safeguards only and are not a certification of compliance. The scanner never reads object contents or database records.
