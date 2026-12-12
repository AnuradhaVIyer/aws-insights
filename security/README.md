# AWS security and compliance scanner

Open-source security scanner that runs inside an organization's own AWS account, evaluates 31 configuration checks across a single account, and writes JSON into the account's dashboard S3 bucket. A single HTML page, using the same visual theme as the cost dashboard, reads that JSON and renders the results. Multi-account scanning is out of scope for this version.

Built as a transparent, self-hosted alternative for small teams and NGOs that want practical security checks without paid posture tools, seat licenses, or external vendors.


## Files

| File | Purpose |
|---|---|
| `lambda/lambda_function.py` | Scanner Lambda. Runs in the organization's AWS account using its execution role. |
| `lambda/config.example.json` | Example configuration structure (keep real settings outside Git). |
| `dashboard/security-dashboard.html` | Viewer page. Uploaded to the dashboard bucket. |
| `sample-data/` | Demo JSON copied into the demo repository by `scripts/build_demo.py`. |
| `tools/make_sample_data.py` | Generates demo JSON using the same report builder as the Lambda. |
| `data/security/security-manifest.json` | Stored in the dashboard bucket. Index of scans and score history, updated on each run. |
| `data/security/security-YYYY-MM-DD.json` | Stored in the dashboard bucket. Full results of a single scan. |

## Flow

1. EventBridge triggers the Lambda on its schedule (`rate(1 day)` in the setup template).
2. The Lambda uses its local execution role to inspect account and regional security configuration.
3. It evaluates the 31 checks, compares against the prior scan, and calculates scores.
4. It writes `security-YYYY-MM-DD.json`, updates `security-manifest.json`, and updates `summary.json` in `data/security/`.
5. It sends an optional "dashboard updated" email if configured.

All scoring happens in the Lambda; the dashboard HTML contains no scoring logic.

## Setup

### Execution role permissions

The scanner runs in your own AWS account and needs read access for security checks plus write access to `data/security/` in your dashboard bucket:

* **AWS managed policies:** `SecurityAudit`, `job-function/ViewOnlyAccess`, and `AWSLambdaBasicExecutionRole` (for CloudWatch Logs).
* **Dashboard bucket write policy:**

```json
{
  "Version": "2012-10-17",
  "Statement": [{
    "Effect": "Allow",
    "Action": ["s3:GetObject", "s3:PutObject"],
    "Resource": "arn:aws:s3:::BUCKET_NAME/data/security/*"
  }, {
    "Effect": "Allow",
    "Action": "s3:ListBucket",
    "Resource": "arn:aws:s3:::BUCKET_NAME"
  }]
}
```

`s3:ListBucket` lets the first run see that no earlier scan exists yet rather than failing with an access error. If you configure optional email notifications via SES, include `ses:SendEmail` as well.

You can provision the dashboard bucket, IAM role, Lambda function, and daily schedule together using the CloudFormation template (or create the resources directly in your account).

### Dashboard bucket and hosting

Create the dashboard bucket with block public access enabled, encryption enabled, and HTTPS enforced (`aws:SecureTransport`). Upload `security-dashboard.html` to the bucket root. The Lambda writes scan outputs under `data/security/`.

How your team serves `security-dashboard.html` (CloudFront, internal hosting, or another approved method) is up to you, as long as the HTML page and the `data/` folder are served from the same origin/location.

### Lambda configuration

| Setting | Value |
|---|---|
| Runtime | Python 3.12 |
| Handler | `lambda_function.lambda_handler` |
| Timeout | 300 seconds (adjust if scanning many regions) |
| Memory | 512 MB |
| Environment variable | `CONFIG_JSON` (or local `config.json` during testing; never commit real configs) |
| Package | `lambda_function.py` (packaged via `scripts/package_lambdas.py`; `boto3` is in the runtime) |

To run only for specific entries in your config, invoke with `{"accounts": ["Org Name"]}`. Scans read configuration through standard AWS read APIs and make no AI calls.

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
| 19 | Log retention too short | Low | Log group retention under 90 days, or under 365 days when `hipaa_in_scope` is `true` in configuration |
| 20 | No budget alerts | Low | No budgets defined |
| 21 | Root account access keys | Critical | Account summary shows a root access key |
| 22 | EC2 instances not requiring IMDSv2 | High | Instance metadata option `HttpTokens` is not `required` |
| 23 | EC2 instances without an IAM role | Low | No instance profile attached |
| 24 | DynamoDB tables without point-in-time recovery | Medium | Recovery status is not enabled (first 200 tables per region) |
| 25 | Lambda functions with wildcard permissions | High | Execution role has AdministratorAccess or a policy allowing all actions on all resources (first 300 functions per region) |
| 26 | Lambda function URLs without authentication | High | A function URL has auth type `NONE` |
| 27 | AWS Config not recording all resource types | Medium | A recorder exists but does not record all supported types |
| 28 | GuardDuty not enabled | Medium | No enabled detector in the region. Optional service |
| 29 | GuardDuty open high-severity findings | High | Unarchived findings with severity 7 or higher. Only the count per region is stored. Not applicable when GuardDuty is not enabled |
| 30 | Security Hub not enabled | Medium | No hub in the region. Optional service |
| 31 | Public entry points without WAF | Medium | Internet-facing Application Load Balancers and CloudFront distributions without a web ACL |

Scores are severity-weighted (critical 5, high 3, medium 2, low 1; total weight 82 when all 31 checks apply). A check that cannot run due to missing permissions is left out of the score and listed under checks that could not run in the dashboard. Optional checks (28 and 30) are left out of the score while they report a finding.

## Not applicable checks and scoring version

Checks 22 to 27, 29, and 31 report "not applicable" when there are no matching resources in the account (for example, no DynamoDB tables). Check 29 also reports "not applicable" when GuardDuty is not enabled in any scanned region. Those checks are excluded from the score rather than counted as passes, and their count is shown in the dashboard.

Each report and each history entry includes `scoring_version` / `v`. When the check catalog or scoring changes, the dashboard flags the date under the trend chart so earlier scores are not compared directly as if identical.

The framework cards count only checks that ran. Checks that are not applicable, checks that could not run, and optional services that are switched off are left out of both numbers. Optional findings are listed separately as "not scored".

## Optional services and cost to fix

GuardDuty (check 28) and Security Hub (check 30) are optional paid services. When a service is not enabled in a region, the check appears as a regular open regional finding, marked **Optional**, and is excluded from the score. Once the service is enabled in every scanned region, the check passes and is included in the score. A service that is not enabled is not reported as a check that could not run. Errors such as missing permissions continue to be reported as checks that could not run, and the previous finding for that check is kept.

An open finding for check 29 is removed from the report when GuardDuty is no longer enabled. It is not marked as fixed.

Every check in the catalog carries a `cost` object and an `optional` flag:

| Field | Meaning |
|---|---|
| `cost.label` | `Free`, `$`, `$$`, `$$$`, or `$ to $$$` |
| `cost.level` | 0 to 3, used for the chip color |
| `cost.note` | Short description of what the fix costs |
| `cost.url` | AWS pricing page for the service |
| `cost.reviewed` | Date the note was last reviewed |
| `optional` | `true` for checks that depend on an optional paid service |

The dashboard shows a cost chip beside each finding and a "Cost to fix" panel in the finding details. Cost notes are indicative for a small account. Current prices are on the linked AWS pricing pages.

## Demo-only data

Demo scan files can include a `series` section mapping checks to weeks of a 12-week series and listing topic `gaps` where checks are not yet implemented. The Lambda does not write `series`, and `security-dashboard.html` only links to `series.html` when that section is present.

## Overview summary

After each scan, the Lambda writes `data/security/summary.json` with the overall security score, headline, key metrics, and framework scores for the top-level overview page (`index.html`).

## Data format

`security-manifest.json`

```json
{
  "schema": "1.0",
  "organization": "Sample Organization",
  "source": "demo",
  "latest": "security-2026-10-04.json",
  "updated_at": "2026-10-04T02:00:00+00:00",
  "scans": [{ "date": "2026-10-04", "file": "security-2026-10-04.json" }],
  "history": [{ "date": "2026-10-04", "score": 69, "open": 8, "critical": 1, "high": 1 }]
}
```

`security-YYYY-MM-DD.json` contains `summary`, `frameworks`, `accounts` (the scanned account), `catalog` (check metadata, remediation steps, cost to fix, and the optional flag), `findings` (open and recently fixed items with affected resource IDs and regions), and `errors`.

## Local preview

```bash
python tools/make_sample_data.py
python -m http.server 8000
```

Open `http://localhost:8000/security-dashboard.html` over HTTP (opening the file directly from disk blocks `fetch` requests to local JSON). Header and footer links/settings (`DATA_BASE`, `LINKEDIN_URL`, `GITHUB_URL`) sit near the top of the script block in `security-dashboard.html`.

## Scope notes

HIPAA-aligned checks reflect technical safeguards only and are not a certification of compliance. The scanner reads configuration metadata and never inspects object contents or database records.