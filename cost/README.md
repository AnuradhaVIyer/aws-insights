# AWS Cost Meter: Lambda data builder

A scheduled Lambda function reads the customer's AWS Data Exports (FOCUS 1.0) from S3, builds the JSON files used by the dashboard, and writes them into the customer's dashboard bucket. The dashboard (`dashboard/cost-dashboard.html`) keeps the existing theme and layout.

## Files

| File | Purpose |
|---|---|
| `lambda/lambda_function.py` | Data builder. Runs in the provider account. |
| `lambda/config.example.json` | Customer settings. |
| `dashboard/cost-dashboard.html` | Dashboard. Placed once in the customer's bucket. The same page serves demo and live data. |
| `sample-data/` | Demo data (`"source": "demo"`). Copied into the demo repository by `scripts/build_demo.py`. |
| `tools/make_sample_focus_export.py` | Creates a synthetic FOCUS export for testing the Lambda. Contains no real data. |
| `tools/make_sample_data.py` | Rebuilds the 27 demo month files (July 2024 to September 2026) in `sample-data/` and updates `first_month`, `regions`, and `tags` in its manifest. Some demo cost is untagged for `env` only, for `cost-center` only, and for both. |
| `../docs/SOP-COST-001-single-account-test.md` | Test procedure for one account. |

## Flow

1. EventBridge starts the Lambda once a day.
2. The Lambda lists the billing periods in the customer's export folder and selects new periods plus the latest two.
3. It reads the FOCUS files from S3 and aggregates cost by day, service, region, and tag values.
4. It writes `cost-data-YYYY-MM.json`, `resource-splits.json`, `idle-resources.json` (optional scan), and `manifest.json` into the customer's bucket.
5. It sends an optional "dashboard updated" email.

Cost data is read from S3 only. No Cost Explorer API is called, so no per-request API charges apply. No AI calls are made.

## Changes to the demo dashboard

The page is the existing demo page with six small changes. With demo data it behaves as before.

| Change | Reason |
|---|---|
| Region and tag filters are filled from `manifest.regions` and `manifest.tags` when present | Live accounts have their own regions and tags |
| The tag filter always offers an `(untagged)` option for every tag key | Shows cost that carries no value for that tag |
| Source pill shows "live · FOCUS" when `manifest.source` is not `demo` | Source label |
| Amounts show cents for live data | Live values are not whole dollars |
| Page title drops "Demo" for live data | Branding |
| Availability note refers to the cost data export | Wording |

## Customer setup

The dashboard bucket and all roles in this section can be created with the CloudFormation template in `shared/cloudformation/customer-setup.yaml`. The Data Export itself is created in the console (step 1).
### 1. Create the Data Export

In the payer (management) account, open Billing and Cost Management, then Data Exports, and create a standard export with these settings:

| Setting | Value |
|---|---|
| Table | FOCUS 1.0 with AWS columns |
| Time granularity | Daily |
| Format and compression | Text or CSV, GZIP (Parquet is also supported, see Provider setup) |
| File versioning | Overwrite existing data export file |
| S3 bucket, prefix, and export name | As agreed, for example `customer-cost-exports`, `cost-exports`, `focus-daily` |

The export in the payer account covers all linked accounts. Data starts from the day the export is created, and the first delivery can take up to 24 hours.

AWS requires a bucket policy that allows the export service to write. The console offers to apply it when the bucket is chosen. Template:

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

Tags appear in the data only after they are activated as cost allocation tags in Billing and Cost Management.

### 2. Access for the provider Lambda to the export bucket

Choose one method.

**Option A: role.** Create `CostMeterReader` with the trust policy below and this permission policy:

```json
{
  "Version": "2012-10-17",
  "Statement": [
    { "Effect": "Allow", "Action": "s3:GetObject", "Resource": "arn:aws:s3:::EXPORT_BUCKET/cost-exports/*" },
    { "Effect": "Allow", "Action": "s3:ListBucket", "Resource": "arn:aws:s3:::EXPORT_BUCKET" }
  ]
}
```

Trust policy (used for every role in this guide):

```json
{
  "Version": "2012-10-17",
  "Statement": [{
    "Effect": "Allow",
    "Principal": { "AWS": "arn:aws:iam::PROVIDER_ACCOUNT_ID:role/CostMeterLambdaRole" },
    "Action": "sts:AssumeRole",
    "Condition": { "StringEquals": { "sts:ExternalId": "CUSTOMER_EXTERNAL_ID" } }
  }]
}
```

**Option B: bucket policy.** Grant the provider's Lambda role the same two permissions on the export bucket.

### 3. Dashboard bucket

Create the bucket using the agreed name pattern and choose one method for the Lambda to write to it.

**Option A: role.** Create `CostMeterOutputWriter` with the trust policy above and this permission policy:

```json
{
  "Version": "2012-10-17",
  "Statement": [
    { "Effect": "Allow", "Action": ["s3:GetObject", "s3:PutObject"], "Resource": "arn:aws:s3:::DASHBOARD_BUCKET/data/*" },
    { "Effect": "Allow", "Action": "s3:ListBucket", "Resource": "arn:aws:s3:::DASHBOARD_BUCKET" }
  ]
}
```

**Option B: bucket policy.** Grant the provider's Lambda role the same permissions.

`s3:ListBucket` lets the first run see that no earlier files exist. Without it, S3 returns an access error instead of "not found".

For buckets with ACLs enabled, add `"acl": "bucket-owner-full-control"` to the `output` block and include `s3:PutObjectAcl`. New buckets do not need this.

Upload `cost-dashboard.html` to the bucket root. The Lambda writes its files to `data/cost/`. How the team opens the page is the customer's choice, provided the page and the `data/` folder are served from the same location.

### 4. Optional: idle resource scan

Create `CostMeterReadOnly` in each account to scan, with the trust policy above and the AWS managed policy `ViewOnlyAccess`. Add the accounts to the `idle_scan` block. Omit the block to skip the scan.

## Provider setup

### Lambda execution role: `CostMeterLambdaRole`

```json
{
  "Version": "2012-10-17",
  "Statement": [
    { "Effect": "Allow", "Action": "sts:AssumeRole", "Resource": "arn:aws:iam::*:role/CostMeter*" },
    { "Effect": "Allow", "Action": ["logs:CreateLogGroup", "logs:CreateLogStream", "logs:PutLogEvents"], "Resource": "*" },
    { "Effect": "Allow", "Action": "ses:SendEmail", "Resource": "*" }
  ]
}
```

Add direct S3 permissions on a bucket only when it is in the same account as the Lambda or accessed through a bucket policy.

### Function

| Setting | Value |
|---|---|
| Runtime | Python 3.12 |
| Handler | `lambda_function.lambda_handler` |
| Timeout | 900 seconds |
| Memory | 1024 MB for CSV, 2048 MB for Parquet |
| Environment variable | `CONFIG_JSON` containing the contents of the config file |
| Package | `lambda_function.py`. `boto3` is included in the runtime. |
| Parquet only | Add the AWS-managed layer `AWSSDKPandas-Python312`, which provides `pyarrow` |

Schedule: EventBridge rule `cron(0 6 * * ? *)`. AWS refreshes the export up to three times a day, so one daily run is sufficient. To run one customer, invoke with `{"customers": ["Example Company"]}`.

Deploy the Lambda in a region close to the customers' buckets to avoid cross-region transfer charges.

## Configuration reference

| Key | Default | Meaning |
|---|---|---|
| `name` | required | Customer name |
| `budget_monthly` | 0 | Monthly budget shown on the meter |
| `tag_keys` | `[]` | Up to 5 cost allocation tag keys for filters and breakdowns |
| `refresh_months` | 2 | Latest billing periods re-read on every run |
| `max_months` | 13 | Upper limit of periods processed in one run |
| `include_today` | false | Include the current, incomplete day |
| `exclude_charge_categories` | `[]` | For example `["Tax", "Credit"]` to leave these out of totals |
| `export` | required | `bucket`, `prefix`, `name`, and optional `role_arn`, `external_id` |
| `output` | required | `bucket`, `prefix` (default `data/cost/`), optional `role_arn`, `external_id`, `acl` |
| `idle_scan` | omitted | `accounts` (each with `name`, `role_arn`, `external_id`) and optional `regions` |
| `notify` | omitted | `from` and `to` for the SES email |

## Output files

| File | Content |
|---|---|
| `manifest.json` | `source`, `first_month`, `last_available_date`, `budget_monthly`, `generated_at`, plus `months`, `regions`, and `tags` used by the filters |
| `cost-data-YYYY-MM.json` | One object per day, with services and a `breakdown` of region and tag cells holding `BilledCost` |
| `resource-splits.json` | Share of each service's cost by usage type, from the last 30 days |
| `idle-resources.json` | Unattached EBS volumes, unassociated Elastic IPs, and load balancers without healthy targets |

The field names match the existing demo files.

## Behaviour notes

- Cost is `BilledCost` from the export, rounded to cents. Totals therefore include any tax and credits unless excluded in the configuration.
- The current day is excluded by default because it is incomplete. `last_available_date` is normally yesterday.
- Rows without a tag value appear as `(untagged)`, and the tag filter always offers that option for every tag key, even when no untagged cost exists yet. Tag keys are matched ignoring case, `user_` prefixes, and the difference between `-` and `_`.
- Service names are shortened for common services (for example EC2, RDS, S3). Other services use the AWS name without the "Amazon" or "AWS" prefix.
- Resource splits are derived from usage types or charge descriptions and are approximate.
- Idle resource costs are estimates based on list prices. EBS uses per-GB list prices by volume type, Elastic IPs use $3.60 per month, and load balancers use $16.20 per month. The days shown count from the first scan that detected the resource.
- If the export delivers several versions of a period, the newest version is used.
