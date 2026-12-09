# AWS Cost Compliance: Lambda data builder

Open-source Cost Compliance data builder that runs inside an organization's own AWS account, reads AWS Data Exports (FOCUS) from S3, builds the JSON files used by the dashboard, and writes them into the account's dashboard bucket. The dashboard (`dashboard/cost-dashboard.html`) keeps the existing theme and layout.

Built as a self-hosted option for small teams and NGOs that want daily cost visibility, budget pacing, tag coverage, and idle-resource checks without paid FinOps tools, seat licenses, or external provider hops.

## Files

| File | Purpose |
|---|---|
| `lambda/lambda_function.py` | Data builder Lambda. Runs in the organization's AWS account using its execution role. |
| `lambda/config.example.json` | Example configuration structure (keep real settings outside Git). |
| `dashboard/cost-dashboard.html` | Dashboard viewer. Uploaded to the dashboard bucket; the same page serves demo and live data. |
| `sample-data/` | Demo data (`"source": "demo"`). Copied into the demo repository by `scripts/build_demo.py`. |
| `tools/make_sample_focus_export.py` | Creates a synthetic FOCUS export for testing the Lambda. Contains no real data. |
| `tools/make_sample_data.py` | Rebuilds the demo month files in `sample-data/` and updates `first_month`, `regions`, and `tags` in its manifest. Some demo cost is untagged for `env` only, for `cost-center` only, and for both. |
| `../docs/SOP-COST-001-single-account-test.md` | Single-account test procedure. |

## Flow

1. EventBridge triggers the Lambda on a daily schedule (`rate(1 day)` in the setup template).
2. The Lambda lists billing periods in the export bucket and selects new periods plus the latest `refresh_months` periods (up to `max_months`).
3. It reads the FOCUS export files from S3 using local execution credentials and aggregates charges, credits, and net cost by day, service, region, and tag values.
4. It writes `cost-data-YYYY-MM.json`, `resource-splits.json`, `idle-resources.json` (when enabled), `credits.json`, `summary.json`, and `manifest.json` into `data/cost/` in the dashboard bucket.
5. It sends an optional "dashboard updated" email via SES if configured.

Cost data is read from S3 only. No Cost Explorer API is called, so no per-request Cost Explorer API charges apply, and no AI calls are made. Credit balances are read from the AWS Billing API (`billing:GetCredits`).

Credit balances are read from the AWS Billing API (`billing:GetCredits`), which carries no per-request charge.

## Changes to the demo dashboard

The dashboard page is the demo page with six adjustments; when viewing demo data it behaves as before.

| Change | Reason |
|---|---|
| Region and tag filters are filled from `manifest.regions` and `manifest.tags` when present | Live accounts have their own regions and tags |
| The tag filter always offers an `(untagged)` option for every tag key | Shows cost that carries no value for that tag |
| Source pill shows "live · FOCUS" when `manifest.source` is not `demo` | Source label |
| Amounts show cents for live data | Live values are not whole dollars |
| Page title drops "Demo" for live data | Branding |
| Availability note refers to the cost data export | Wording |

## Setup

You can provision the dashboard bucket, IAM role, Lambda function, daily schedule, and optional export bucket together using the CloudFormation setup template (or configure resources directly in your account). The Data Export itself is created in the console (step 1).

### 1. Create the Data Export

In the payer (management) account, open Billing and Cost Management, then Data Exports, and create a standard export with these settings:

| Setting | Value |
|---|---|
| Table | FOCUS 1.0 with AWS columns |
| Time granularity | Daily |
| Format and compression | Text or CSV, GZIP (Parquet is also supported, see Lambda configuration) |
| File versioning | Overwrite existing data export file |
| S3 bucket, prefix, and export name | As agreed, for example `org-cost-exports`, `cost-exports`, `focus-daily` |

An export in the payer account covers linked accounts when configured there. Data starts from export creation, and initial delivery can take up to 24 hours.

AWS requires a bucket policy allowing the export service to write. Template:

```json
{
  "Version": "2012-10-17",
  "Statement": [{
    "Sid": "EnableAWSDataExportsToWriteToS3AndCheckPolicy",
    "Effect": "Allow",
    "Principal": { "Service": ["bcm-data-exports.amazonaws.com", "billingreports.amazonaws.com"] },
    "Action": ["s3:PutObject", "s3:GetBucketPolicy"],
    "Resource": ["arn:aws:s3:::EXPORT_BUCKET", "arn:aws:s3:::EXPORT_BUCKET/*"],
    "Condition": {
      "StringLike": {
        "aws:SourceAccount": "PAYER_ACCOUNT_ID",
        "aws:SourceArn": [
          "arn:aws:cur:us-east-1:PAYER_ACCOUNT_ID:definition/*",
          "arn:aws:bcm-data-exports:us-east-1:PAYER_ACCOUNT_ID:export/*"
        ]
      }
    }
  }]
}
```

Tags appear in exported rows only after they are activated as cost allocation tags in Billing and Cost Management.

### 2. Export bucket read access

Grant the cost Lambda execution role read access to the export bucket and prefix:

```json
{
  "Version": "2012-10-17",
  "Statement": [
    { "Effect": "Allow", "Action": "s3:GetObject", "Resource": "arn:aws:s3:::EXPORT_BUCKET/EXPORT_PREFIX/*" },
    { "Effect": "Allow", "Action": "s3:ListBucket", "Resource": "arn:aws:s3:::EXPORT_BUCKET" }
  ]
}
```

If `EXPORT_PREFIX` is empty and export files sit at the bucket root, use `arn:aws:s3:::EXPORT_BUCKET/*` for `s3:GetObject`.

### 3. Dashboard bucket

Create the dashboard bucket with block public access enabled, encryption enabled, and HTTPS enforced (`aws:SecureTransport`), and grant the cost Lambda execution role write access under `data/cost/`:

```json
{
  "Version": "2012-10-17",
  "Statement": [
    { "Effect": "Allow", "Action": ["s3:GetObject", "s3:PutObject"], "Resource": "arn:aws:s3:::DASHBOARD_BUCKET/data/cost/*" },
    { "Effect": "Allow", "Action": "s3:ListBucket", "Resource": "arn:aws:s3:::DASHBOARD_BUCKET" }
  ]
}
```

`s3:ListBucket` lets the first run see that no earlier files exist yet instead of failing with an access error. For buckets with ACLs enabled, add `"acl": "bucket-owner-full-control"` to the `output` block and include `s3:PutObjectAcl` (new buckets do not need this).

Upload `cost-dashboard.html` to the bucket root. The Lambda writes its files under `data/cost/`. How your team serves the page is up to you, provided the HTML page and the `data/` folder are served from the same origin/location.

### 4. Optional: idle resource scan

Enable `idle_scan` in configuration and grant read-only EC2 and ELB describe permissions (`ViewOnlyAccess` or scoped describe actions) to the cost Lambda execution role to scan for unattached EBS volumes, unassociated Elastic IPs, and load balancers with no healthy targets. Omit `idle_scan` to skip the scan.

### Lambda execution role and configuration

Alongside the S3 read/write policies above (and optional idle-scan read permissions), the execution role needs CloudWatch Logs permissions (`logs:CreateLogGroup`, `logs:CreateLogStream`, `logs:PutLogEvents`) and `ses:SendEmail` if email notifications are enabled.

| Setting | Value |
|---|---|
| Runtime | Python 3.12 |
| Handler | `lambda_function.lambda_handler` |
| Timeout | 300 seconds (adjust for large exports or many regions) |
| Memory | 512 MB–1024 MB for CSV (2048 MB if reading large Parquet exports) |
| Environment variable | `CONFIG_JSON` (or local `config.json` during testing; never commit real configs) |
| Package | `lambda_function.py` (packaged via `scripts/package_lambdas.py`; `boto3` is in the runtime) |
| Parquet only | Attach the AWS-managed layer `AWSSDKPandas-Python312` if reading `.parquet` exports |

Schedule: EventBridge daily schedule (`rate(1 day)` in the setup template). To run only specific entries in your config, invoke with `{"organizations": ["Org Name"]}`. Deploy in a region close to your export and dashboard buckets to avoid cross-region data transfer charges.

## Configuration reference

| Key | Default | Meaning |
|---|---|---|
| `name` | required | Organization or target name |
| `budget_monthly` | 0 | Monthly budget shown on the meter and used in budget pace scoring |
| `tag_keys` | `[]` | Up to 5 cost allocation tag keys for filters, breakdowns, and tag coverage |
| `refresh_months` | 2 | Latest billing periods re-read on every run |
| `max_months` | 13 | Upper limit of periods processed in one run |
| `include_today` | false | Include the current, incomplete day |
| `exclude_charge_categories` | `[]` | For example `["Tax", "Credit"]` to omit those charge categories from totals |
| `export` | required | `bucket`, `prefix`, and `name` |
| `output` | required | `bucket`, `prefix` (default `data/cost/`), and optional `acl` |
| `idle_scan` | omitted | Optional boolean or object with optional `regions` and `account_name` |
| `notify` | omitted | `from` and `to` for optional SES notifications |

## Output files

| File | Content |
|---|---|
| `summary.json` | Cost score (0 to 100), headline, key metrics, and score breakdown for the overview page (`index.html`). Budget pace 40, idle waste 30, tag coverage 30 (rescaled when parts are unmeasured) |
| `manifest.json` | `source`, `first_month`, `last_available_date`, `budget_monthly`, `generated_at`, plus `months`, `regions`, and `tags` used by the filters |
| `cost-data-YYYY-MM.json` | One object per day, with services and a `breakdown` of region and tag cells holding `BilledCost` |
| `resource-splits.json` | Share of each service's cost by usage type over the last 30 days |
| `idle-resources.json` | Unattached EBS volumes, unassociated Elastic IPs, and load balancers without healthy targets |

Field names match the existing demo files.

## Behaviour notes

- Cost uses `BilledCost` from the export, rounded to cents, so totals include taxes and credits unless excluded via `exclude_charge_categories`.
- The current day is excluded by default because it is incomplete; `last_available_date` is typically yesterday.
- Missing tag values become `(untagged)`, and the tag filter always offers `(untagged)` for every configured tag key. Tag keys normalize case, `user_` / `user:` prefixes, and `-` vs `_`.
- Common services use short labels (such as EC2, RDS, S3); other services strip leading `Amazon` or `AWS` prefixes.
- Resource splits are derived from usage types or charge descriptions and are approximate.
- Idle resource estimates use list prices: per-GB list prices by EBS volume type, `$3.60`/month for Elastic IPs, and `$16.20`/month for load balancers. Age counts from the first scan that detected the resource.
- When multiple export versions exist for a billing period, the newest version is used.