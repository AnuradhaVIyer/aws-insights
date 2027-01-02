# AWS security and compliance scanner

**[View the security demo](https://anuradhaviyer.github.io/aws-insights-demo/security-dashboard.html)** (sample data)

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
| `data/security/history.json` | Stored in the dashboard bucket. Failing resources and the fixed history. |

## Flow

1. EventBridge triggers the Lambda on its schedule (`rate(1 day)` in the setup template).
2. The Lambda uses its local execution role to inspect account and regional security configuration.
3. It evaluates the 31 checks, compares against the prior scan, and calculates scores.
4. It writes `security-YYYY-MM-DD.json`, updates `security-manifest.json`, and updates `summary.json` and `history.json` in `data/security/`.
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
| 18 | IAM access that is too broad | High | A user, group or role allowed all actions, or every action of a service such as `s3:*`, on all resources |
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

### Framework tags

Each check carries tags for the frameworks it relates to: HIPAA-aligned, CIS and SOC 2. The CIS tags follow the CIS AWS Foundations Benchmark. The HIPAA and SOC 2 tags are this project's own mapping and are not an official mapping. A tag means the check relates to that framework. It does not mean an account complies with it, and the HIPAA-aligned view is not a certification of HIPAA compliance.

## How the score is calculated

Each check is worth one mark. A check either passes (1 mark) or fails (0 marks), and its severity does not change that.

```
score = checks passed ÷ checks that apply × 100
```

The score is rounded to the nearest whole number. Severity is shown as a label and a filter, and the dashboard lists open critical and high findings separately, so a high score does not hide a serious finding.

A check is left out of both numbers when it is:

- **Not applicable.** There is nothing in the account to examine, for example no DynamoDB tables.
- **Could not run.** A permission is missing or the service returned an error. It is listed under "Checks that could not run".
- **Optional and switched off.** GuardDuty (check 28) and Security Hub (check 30) are optional. While the service is off, the check appears as an open finding marked Optional and is not scored. Once the service is enabled in every scanned region, the check passes and is scored.

Example from the demo data: 31 checks, 1 optional check switched off, leaves 30 that apply. 18 pass and 12 fail, so the score is 18 ÷ 30 × 100 = 60. Each failed check costs the same, 1 ÷ 30 of the score, which is about 3.3 points.

The overview page and the dashboard use the same figure.


## Not applicable checks and scoring version

Checks 22 to 27, 29, and 31 report "not applicable" when there are no matching resources in the account (for example, no DynamoDB tables). Check 29 also reports "not applicable" when GuardDuty is not enabled in any scanned region. Those checks are excluded from the score rather than counted as passes, and their count is shown in the dashboard.

Each report and each history entry includes `scoring_version` / `v`. The current scoring version is 3, in which every check counts equally. Version 2 weighted checks by severity. When the check catalog or scoring changes, the dashboard flags the date under the trend chart so earlier scores are not compared directly as if identical.

The framework cards use the same rule as the main score: passed checks divided by checks that apply, for the checks carrying that framework's tag. Checks that are not applicable, checks that could not run, and optional services that are switched off are left out of both numbers. Optional findings are listed separately as "not scored".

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

## Counts and passed checks

Under the score, the dashboard shows how it was reached, for example "15 passed · 11 failed · 2 optional (off) · 3 not applicable", which add up to the 31 checks. Optional (off) means GuardDuty or Security Hub is switched off. Optional checks, checks that are not applicable and checks that could not run are not scored. These figures are written to the report as `summary.passed`, `summary.failed` and `summary.not_applicable`.

Each finding lists its affected resources. The first 10 are shown, "and N more" expands the rest, and "Copy list" copies all the names.

The "Show passed checks" button opens a table of all 31 checks with their result: passed, not applicable, or optional and switched off. A passed check is one where the problem named in its title was not found. Checks fixed in the last 30 days are marked with the fix date. The per-check results are written to the report as `check_status`, with one entry per check and a status of `pass`, `fail`, `optional`, `na` or `error`.

## Fixed history

Each scan is compared with the previous one. A resource that is no longer failing is added to `history.json` with the date it was first seen failing and the date it was found fixed. Entries are kept permanently and shown under "Show fixed history". A deleted resource is also listed as fixed. A resource that fails again is removed from the fixed history. Nothing is marked as fixed for a check that reported an error. Account-wide checks (1, 5, 10, 20 and 21) show no resource name.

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