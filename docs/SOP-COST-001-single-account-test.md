# SOP-COST-001: Single-Account Test of the AWS Cost Meter Data Builder

| Field | Value |
|---|---|
| Document ID | SOP-COST-001 |
| Version | 1.0 |
| Date | 06 October 2026 |
| Owner | Anuradha Iyer |
| Applies to | `cost/lambda/lambda_function.py` and `cost/dashboard/cost-dashboard.html` in the `aws-insights` repository (schema 1.0) |

## 1. Purpose

Verify end to end, in one AWS account, that the Lambda reads a FOCUS 1.0 Data Export from S3, writes the JSON files for the dashboard, handles repeated runs, detects idle resources, and that the dashboard displays the result.

## 2. Scope

The test account plays both roles: provider (runs the Lambda) and customer (owns the export bucket and the dashboard bucket).

| Part | Data | When |
|---|---|---|
| A | Synthetic FOCUS export generated locally | Immediately |
| B | Real Data Export from the account | After the first export delivery, up to 24 hours |

Part A must pass before Part B is started.

## 3. Prerequisites

| Item | Requirement |
|---|---|
| AWS account | A non-production account, or a payer account for Part B |
| Permissions | Administrator access, or rights to manage IAM, Lambda, S3, EC2, CloudWatch Logs, and Billing and Cost Management |
| Tools | AWS CLI v2, Python 3.12, and a Bash shell (WSL2 or CloudShell) |
| Files | The `aws-insights` repository. Run all commands from the `cost/lambda` folder. |
| Estimated time | 45 minutes for Part A, 30 minutes for Part B |
| Estimated cost | Under USD 1. Test resources in Section 7 are deleted within the hour. |

## 4. Resources created

| Resource | Name |
|---|---|
| Export bucket | `costmeter-export-test-<ACCOUNT_ID>` |
| Dashboard bucket | `costmeter-dash-test-<ACCOUNT_ID>` |
| IAM role (Lambda execution) | `CostMeterLambdaRole` |
| IAM role (idle scan) | `CostMeterReadOnly` |
| Lambda function | `CostMeterBuilder` |
| Data Export (Part B) | `focus-daily` |

## 5. Part A: Procedure with synthetic data

### 5.1 Set variables

```bash
export REGION=ap-south-1
export ACCOUNT_ID=$(aws sts get-caller-identity --query Account --output text)
export EXPORT_BUCKET=costmeter-export-test-$ACCOUNT_ID
export DASH_BUCKET=costmeter-dash-test-$ACCOUNT_ID
export EXTERNAL_ID=$(openssl rand -hex 16)
echo $ACCOUNT_ID $EXPORT_BUCKET $DASH_BUCKET $EXTERNAL_ID
```

Record the external ID. It is required again in step 5.5.

### 5.2 Create the buckets

```bash
for B in $EXPORT_BUCKET $DASH_BUCKET; do
  aws s3api create-bucket --bucket $B --region $REGION \
    --create-bucket-configuration LocationConstraint=$REGION
  aws s3api put-public-access-block --bucket $B \
    --public-access-block-configuration BlockPublicAcls=true,IgnorePublicAcls=true,BlockPublicPolicy=true,RestrictPublicBuckets=true
done
```

For `us-east-1`, omit the `--create-bucket-configuration` option.

### 5.3 Create the Lambda execution role

```bash
cat > lambda-trust.json <<EOF
{"Version":"2012-10-17","Statement":[{"Effect":"Allow","Principal":{"Service":"lambda.amazonaws.com"},"Action":"sts:AssumeRole"}]}
EOF

aws iam create-role --role-name CostMeterLambdaRole \
  --assume-role-policy-document file://lambda-trust.json

cat > lambda-policy.json <<EOF
{"Version":"2012-10-17","Statement":[
 {"Effect":"Allow","Action":["logs:CreateLogGroup","logs:CreateLogStream","logs:PutLogEvents"],"Resource":"*"},
 {"Effect":"Allow","Action":"s3:GetObject","Resource":"arn:aws:s3:::$EXPORT_BUCKET/*"},
 {"Effect":"Allow","Action":"s3:ListBucket","Resource":"arn:aws:s3:::$EXPORT_BUCKET"},
 {"Effect":"Allow","Action":["s3:GetObject","s3:PutObject"],"Resource":"arn:aws:s3:::$DASH_BUCKET/*"},
 {"Effect":"Allow","Action":"s3:ListBucket","Resource":"arn:aws:s3:::$DASH_BUCKET"},
 {"Effect":"Allow","Action":"sts:AssumeRole","Resource":"arn:aws:iam::$ACCOUNT_ID:role/CostMeterReadOnly"}
]}
EOF

aws iam put-role-policy --role-name CostMeterLambdaRole \
  --policy-name CostMeterAccess --policy-document file://lambda-policy.json
```

### 5.4 Create the idle scan role

```bash
cat > scan-trust.json <<EOF
{"Version":"2012-10-17","Statement":[{"Effect":"Allow",
 "Principal":{"AWS":"arn:aws:iam::$ACCOUNT_ID:role/CostMeterLambdaRole"},
 "Action":"sts:AssumeRole",
 "Condition":{"StringEquals":{"sts:ExternalId":"$EXTERNAL_ID"}}}]}
EOF

aws iam create-role --role-name CostMeterReadOnly \
  --assume-role-policy-document file://scan-trust.json
aws iam attach-role-policy --role-name CostMeterReadOnly \
  --policy-arn arn:aws:iam::aws:policy/job-function/ViewOnlyAccess
```

Wait 15 seconds for the roles to propagate before the next step.

### 5.5 Generate and upload the synthetic export

```bash
python3 ../tools/make_sample_focus_export.py --out sample-export
aws s3 sync sample-export/cost-exports s3://$EXPORT_BUCKET/cost-exports
aws s3 ls s3://$EXPORT_BUCKET/cost-exports/focus-daily/data/ 
```

Expected: two `BILLING_PERIOD=YYYY-MM/` folders, for the previous and the current month.

### 5.6 Create the configuration file

```bash
cat > config.json <<EOF
{"customers":[{
  "name":"Test Account",
  "budget_monthly":12000,
  "tag_keys":["env","cost-center"],
  "export":{"bucket":"$EXPORT_BUCKET","prefix":"cost-exports","name":"focus-daily"},
  "output":{"bucket":"$DASH_BUCKET","prefix":"data/cost/"},
  "idle_scan":{"regions":["$REGION","us-east-1"],"accounts":[{
    "name":"test-account",
    "role_arn":"arn:aws:iam::$ACCOUNT_ID:role/CostMeterReadOnly",
    "external_id":"$EXTERNAL_ID"}]}
}]}
EOF
```

### 5.7 Package and create the Lambda function

```bash
python3 -m zipfile -c function.zip lambda_function.py config.json

aws lambda create-function --function-name CostMeterBuilder \
  --runtime python3.12 --handler lambda_function.lambda_handler \
  --role arn:aws:iam::$ACCOUNT_ID:role/CostMeterLambdaRole \
  --zip-file fileb://function.zip --timeout 900 --memory-size 1024 \
  --region $REGION
```

For this test the configuration file is packaged with the function. For customer deployments, supply the configuration through the `CONFIG_JSON` environment variable.

### 5.8 Run the function

```bash
aws lambda invoke --function-name CostMeterBuilder --region $REGION \
  --cli-binary-format raw-in-base64-out --payload '{}' out.json
cat out.json
aws logs tail /aws/lambda/CostMeterBuilder --since 15m --region $REGION
```

Expected output: a list with `months_written` for both periods, a `last_available_date`, and an `idle_resources` count. No `error` key.

### 5.9 Verify the output files

```bash
aws s3 ls s3://$DASH_BUCKET/data/cost/
```

Expected: `manifest.json`, `resource-splits.json`, `idle-resources.json`, and one `cost-data-YYYY-MM.json` per period.

### 5.10 View the dashboard locally

```bash
mkdir preview && cd preview
cp ../../dashboard/cost-dashboard.html .
aws s3 sync s3://$DASH_BUCKET/data ./data
python3 -m http.server 8000
```

Open `http://localhost:8000/cost-dashboard.html`. Do not open the file directly from disk.

### 5.11 Repeat run

Run step 5.8 again. Expected: the same result with no errors, and no duplicated or changed totals in the dashboard.

## 6. Part A verification checklist

| # | Check | Expected result |
|---|---|---|
| 1 | Source pill | Shows "live · FOCUS" |
| 2 | "As of" date | Yesterday's date (the current day is excluded) |
| 3 | Region filter | Lists `ap-south-1`, `eu-central-1`, `us-east-1` |
| 4 | Tag filter | Lists `env` and `cost-center` values, including `(untagged)` |
| 5 | Service cards | Eight services with amounts that include cents |
| 6 | Service drill-down | Region, env, and cost-center rows add up to the card amount |
| 7 | Resource split | Expanding a region or tag row shows usage-based splits |
| 8 | Region and tag filters together | Totals fall when both are applied |
| 9 | Month-end forecast | Both methods show a value |
| 10 | Budget meter | Shows spend against the prorated 12,000 budget |
| 11 | Idle resources panel | Empty or lists items detected in Section 7 |
| 12 | Repeat run | Identical figures after the second invocation |

## 7. Idle resource detection test

```bash
VOL=$(aws ec2 create-volume --availability-zone ${REGION}a --size 1 --volume-type gp3 \
  --query VolumeId --output text --region $REGION)
EIP=$(aws ec2 allocate-address --domain vpc --query AllocationId --output text --region $REGION)
echo $VOL $EIP
```

Run step 5.8 and refresh the preview data (`aws s3 sync s3://$DASH_BUCKET/data ./data`, then reload the page).

| Check | Expected result |
|---|---|
| Idle resources panel | Lists the volume (EBS Volume) and the address (Elastic IP) with monthly cost estimates |
| Detail text | "first detected today" for the volume |

Remove the test resources, run the function again, refresh, and confirm that both items no longer appear.

```bash
aws ec2 delete-volume --volume-id $VOL --region $REGION
aws ec2 release-address --allocation-id $EIP --region $REGION
```

## 8. Part B: Procedure with the real export

### 8.1 Create the Data Export

In the console, switch to the `us-east-1` region and open Billing and Cost Management, then Data Exports. Create a standard export:

| Setting | Value |
|---|---|
| Name | `focus-daily` |
| Table | FOCUS 1.0 with AWS columns |
| Time granularity | Daily |
| Format and compression | Text or CSV, GZIP |
| File versioning | Overwrite existing data export file |
| S3 bucket | `costmeter-export-test-<ACCOUNT_ID>` |
| S3 path prefix | `real-export` |

Accept the bucket policy the console offers, or apply the template in `README.md`.

### 8.2 Activate cost allocation tags

In Billing and Cost Management, open Cost allocation tags and activate the tag keys to be shown, for example `env`. Tags appear in exports only after activation and only for usage after that point.

### 8.3 Wait for the first delivery

Check for files, normally within 24 hours:

```bash
aws s3 ls s3://$EXPORT_BUCKET/real-export/focus-daily/data/ --recursive
```

### 8.4 Point the function at the real export

Create a separate test configuration so the synthetic test remains available:

```bash
cat > config.json <<EOF
{"customers":[{
  "name":"Test Account (real data)",
  "budget_monthly":100,
  "tag_keys":["env"],
  "export":{"bucket":"$EXPORT_BUCKET","prefix":"real-export","name":"focus-daily"},
  "output":{"bucket":"$DASH_BUCKET","prefix":"data/cost-real/"}
}]}
EOF
python3 -m zipfile -c function.zip lambda_function.py config.json
aws lambda update-function-code --function-name CostMeterBuilder \
  --zip-file fileb://function.zip --region $REGION
aws lambda invoke --function-name CostMeterBuilder --region $REGION \
  --cli-binary-format raw-in-base64-out --payload '{}' out.json && cat out.json
```

Set `budget_monthly` to a value suited to the account. Output goes to the `data/cost-real/` folder, so the synthetic files are not overwritten.

View the result with the same method as step 5.10, using the `data/cost-real/` folder:

```bash
rm -rf preview/data/cost && aws s3 sync s3://$DASH_BUCKET/data/cost-real preview/data/cost
cd preview && python3 -m http.server 8000
```

### 8.5 Reconcile with Cost Explorer

In Cost Explorer, select the same date range, daily granularity, and group by Service. Compare the monthly total with the dashboard.

| Check | Expected result |
|---|---|
| Month total | Within 1 percent of Cost Explorer after matching charge types |
| Service ranking | Same top services |
| Tag filter | Totals for the activated tag match Cost Explorer filtered by that tag |

Differences usually come from tax, credits, refunds, and support charges. Cost Explorer's default view may exclude some of these. Use `exclude_charge_categories` to match the view being compared.

## 9. Acceptance criteria

The test passes when all of the following are true:

1. Part A checks 1 to 12 pass.
2. Section 7 shows both test resources, and they disappear after removal.
3. Part B totals reconcile within 1 percent.
4. No run ends with an unhandled error in CloudWatch Logs.
5. A run for two months of data completes in under 3 minutes.

## 10. Troubleshooting

| Symptom | Likely cause | Action |
|---|---|---|
| `No BILLING_PERIOD folders found` | Wrong `prefix` or `name`, or the export has not delivered yet | List the bucket and compare the path with the configuration |
| `Not a FOCUS export, missing columns` | Wrong table selected in the export | Recreate the export with FOCUS 1.0 with AWS columns |
| Lambda returns `AccessDenied` on S3 | Missing bucket permissions | Check the policy in step 5.3, including `s3:ListBucket` on each bucket |
| Dashboard shows "Couldn't load data" | Opened from disk, or `data/` not beside the page | Serve over HTTP and check the folder layout |
| Tag filter shows only `(untagged)` | Tags not activated, or `tag_keys` do not match | Activate the tags and compare key spelling |
| Totals differ from Cost Explorer | Tax, credits, or refunds | Use `exclude_charge_categories` and compare like with like |
| `ModuleNotFoundError: pyarrow` | Parquet export without the layer | Add the `AWSSDKPandas-Python312` layer, or switch the export to CSV |
| Lambda times out | Very large export | Increase memory, or lower `max_months` |
| Idle panel always empty | `idle_scan` omitted, or role cannot be assumed | Check the external ID and the role trust policy |

## 11. Cleanup

```bash
aws lambda delete-function --function-name CostMeterBuilder --region $REGION
aws logs delete-log-group --log-group-name /aws/lambda/CostMeterBuilder --region $REGION
aws iam delete-role-policy --role-name CostMeterLambdaRole --policy-name CostMeterAccess
aws iam delete-role --role-name CostMeterLambdaRole
aws iam detach-role-policy --role-name CostMeterReadOnly --policy-arn arn:aws:iam::aws:policy/job-function/ViewOnlyAccess
aws iam delete-role --role-name CostMeterReadOnly
aws s3 rm s3://$EXPORT_BUCKET --recursive
aws s3 rm s3://$DASH_BUCKET --recursive
aws s3api delete-bucket --bucket $EXPORT_BUCKET --region $REGION
aws s3api delete-bucket --bucket $DASH_BUCKET --region $REGION
rm -rf preview sample-export function.zip config.json out.json lambda-trust.json lambda-policy.json scan-trust.json
```

Delete the Data Export in Billing and Cost Management if it is no longer needed. Confirm in the console that the test volume and Elastic IP from Section 7 no longer exist.

## 12. Revision history

| Version | Date | Change |
|---|---|---|
| 1.0 | 06 October 2026 | Initial release |
