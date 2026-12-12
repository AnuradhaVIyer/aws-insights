<!-- docs/SOP-COST-001-single-account-test.md -->
# SOP-COST-001: Single-Account Test of the Cost Data Builder

| Field | Value |
|---|---|
| Document ID | SOP-COST-001 |
| Version | 1.2 |
| Date | 10 December 2026 |
| Owner | Anuradha Iyer |
| Applies to | `cost/lambda/lambda_function.py`, `cost/dashboard/cost-dashboard.html` and `shared/cloudformation/setup.yaml` in the `aws-insights` repository (data schema 1.0) |

## 1. Purpose

Verify end to end, in a single AWS account, that the stack installs from `setup.yaml`, that the Lambda reads a FOCUS Data Export from S3, writes the JSON files for the dashboard, reads the credit balance, handles repeated runs, detects idle resources, and that the dashboard displays the result. This SOP covers the manual install. The guided install scripts are not covered here.

## 2. Scope

The Lambda runs directly in the target AWS account using its execution role, reads the export bucket and writes to the dashboard bucket in that account. The first release supports `us-east-1` only. The security pillar is turned off for this test.

| Part | Data | When |
|---|---|---|
| A | Synthetic FOCUS export generated locally | Immediately |
| B | Real Data Export from the account | After the first export delivery, up to 24 hours |

Part A must pass before Part B is started. The synthetic export tests the Lambda logic. The FOCUS 1.2 table is tested in Part B.

## 3. Prerequisites

| Item | Requirement |
|---|---|
| AWS account | A non-production account, or an account with no existing AWS Insights stack, because the role and function names are fixed. Part B needs a payer (management) account or a standalone account. |
| Permissions | Administrator access, or rights to do the following in `us-east-1`: create, update and delete CloudFormation stacks (with `CAPABILITY_NAMED_IAM`); create S3 buckets and bucket policies and upload objects; create IAM roles and policies, attach policies and pass the role to Lambda; create Lambda functions and invoke them; create EventBridge rules and targets; read and delete CloudWatch Logs groups; create and delete an EC2 volume and an Elastic IP (Section 7); create Billing and Cost Management Data Exports and read Cost Explorer (Part B) |
| Billing access | For Part B, if an IAM user or role opens Billing and Cost Management, the root user must first turn on "IAM user and role access to Billing information" in the account settings |
| Tools | AWS CLI v2 (configured with `aws configure`), Python 3.9 or later with `pip`, Git, and Windows PowerShell or a Bash shell (including CloudShell) |
| Files | The `aws-insights` repository. Run commands from the repository root unless noted otherwise. |
| Estimated time | 45 minutes for Part A, 30 minutes for Part B (plus the wait for the first export) |
| Estimated cost | Under USD 1. The test resources are deleted in Section 11. |

## 4. Resources created

| Resource | Name |
|---|---|
| CloudFormation stack | `aws-insights-cost-test` |
| Lambda artifacts bucket | `aws-insights-artifacts-<ACCOUNT_ID>` |
| Dashboard bucket | `aws-insights-cost-test-<ACCOUNT_ID>` |
| Export bucket | `aws-insights-export-<ACCOUNT_ID>` |
| IAM role (Lambda execution) | `CostMeterLambdaRole` |
| Lambda function | `aws-insights-cost-lambda` |
| Daily schedule | `aws-insights-cost-lambda-schedule` |
| Data Export (Part B) | `focus-daily` |
| Test resources | One EBS volume and one Elastic IP, created in Section 7 and removed in the same section |

## 5. Part A: Procedure with synthetic data

The commands below are for Windows PowerShell. Bash and CloudShell equivalents are in Section 5.12.

### 5.1 Set variables

```powershell
$REGION = "us-east-1"
$ACCOUNT_ID = aws sts get-caller-identity --query Account --output text
$ARTIFACTS = "aws-insights-artifacts-$ACCOUNT_ID"
$DASH = "aws-insights-cost-test-$ACCOUNT_ID"
$EXPORT = "aws-insights-export-$ACCOUNT_ID"
$STACK = "aws-insights-cost-test"
$COMMON = @("OrganizationName=Test-Account", "DashboardBucketName=$DASH", "ExportBucketName=$EXPORT", "CreateExportBucket=true", "EnableIdleScan=true", "LambdaCodeBucket=$ARTIFACTS", "LambdaCodeKeyPrefix=aws-insights", "EnableSecurity=false", "EnableCost=true")
echo $ACCOUNT_ID $ARTIFACTS $DASH $EXPORT
```

### 5.2 Create the artifacts bucket and package the Lambda

```powershell
aws s3 mb s3://$ARTIFACTS --region $REGION
python scripts\package_lambdas.py
```

Expected: `dist\cost-lambda.zip` is created at about 18 MB, and the output states the `boto3` version that was bundled. The cost package bundles the latest `boto3`, because the credits call is newer than the `boto3` in the Lambda runtime.

### 5.3 Upload the cost package

Upload the package before the stack is created. Stack creation fails if the zip is missing.

```powershell
aws s3 cp dist\cost-lambda.zip s3://$ARTIFACTS/aws-insights/cost-lambda.zip
```

### 5.4 Deploy the stack

```powershell
aws cloudformation deploy `
  --template-file shared\cloudformation\setup.yaml `
  --stack-name $STACK `
  --capabilities CAPABILITY_NAMED_IAM `
  --region $REGION `
  --parameter-overrides $COMMON MonthlyBudget=12000 ExportPrefix=cost-exports CreateCostExport=false
```

Expected: the command ends with "Successfully created/updated stack". The stack creates the dashboard bucket, the export bucket, the role, the function and the daily schedule.

### 5.5 Generate and upload the synthetic export

```powershell
python cost\tools\make_sample_focus_export.py --out sample-export
aws s3 sync sample-export\cost-exports s3://$EXPORT/cost-exports
aws s3 ls s3://$EXPORT/cost-exports/focus-daily/data/
```

Expected: two `BILLING_PERIOD=YYYY-MM/` folders, for the previous and the current month.

### 5.6 Upload the pages

```powershell
aws s3 cp cost\dashboard\cost-dashboard.html s3://$DASH/cost-dashboard.html
aws s3 cp overview\index.html s3://$DASH/index.html
```

### 5.7 Run the function

```powershell
aws lambda invoke --function-name aws-insights-cost-lambda --region $REGION `
  --cli-read-timeout 0 --cli-binary-format raw-in-base64-out --payload "{}" cost-out.json
Get-Content cost-out.json
aws logs tail /aws/lambda/aws-insights-cost-lambda --since 15m --region $REGION
```

Expected: a summary payload with `months_written` for both periods, a `last_available_date` and an `idle_resources` count, without an `error` key. Record the `Duration` and `Max Memory Used` values from the `REPORT` line of the log.

Reference result: 0.5 to 1.5 seconds and 90 MB used of 512 MB, for a small real export with the idle scan off (9 December 2026).

### 5.8 Verify the output files

```powershell
aws s3 ls s3://$DASH/data/cost/
```

Expected: `summary.json`, `manifest.json`, `resource-splits.json`, `idle-resources.json`, `credits.json` and one `cost-data-YYYY-MM.json` per period.

### 5.9 View the pages locally

```powershell
mkdir preview
copy cost\dashboard\cost-dashboard.html preview\
copy overview\index.html preview\
aws s3 sync s3://$DASH/data preview\data
cd preview
python -m http.server 8000
```

Open `http://localhost:8000/index.html` and `http://localhost:8000/cost-dashboard.html`. Do not open the files directly from disk. Press Ctrl+C to stop the server and run `cd ..` to return to the repository root.

### 5.10 Turn on tag keys (optional)

The stack configuration has no tag keys, so the tag filter and the tag coverage part of the score are absent until tag keys are added. To test tags, write a configuration that includes them and apply it to the function:

```powershell
python -c "import json;c={'name':'Test-Account','export':{'bucket':'$EXPORT','prefix':'cost-exports','name':'focus-daily'},'output':{'bucket':'$DASH','prefix':'data/cost/'},'budget_monthly':12000,'tag_keys':['env','cost-center'],'idle_scan':{'regions':[]}};json.dump({'Variables':{'CONFIG_JSON':json.dumps(c)}},open('env.json','w'))"
aws lambda update-function-configuration --function-name aws-insights-cost-lambda --environment file://env.json --region $REGION
```

Run step 5.7 again and refresh the preview data. A later stack update restores the stack configuration and removes the tag keys.

### 5.11 Repeat run

Run step 5.7 again. Expected: the same result with no errors, and no duplicated or changed totals in the dashboard.

### 5.12 Bash and CloudShell commands

These commands replace the PowerShell commands in steps 5.1 to 5.11, Section 7, Part B and Section 11. In CloudShell, the AWS CLI is already installed. Clone the repository first (`git clone https://github.com/AnuradhaVIyer/aws-insights.git`), change into it, and confirm Python is 3.9 or later with `python3 --version`. Sections 6, 9 and 10 contain no commands and apply to both shells.

**Variables (5.1)**

```bash
export REGION=us-east-1
export ACCOUNT_ID=$(aws sts get-caller-identity --query Account --output text)
export ARTIFACTS=aws-insights-artifacts-$ACCOUNT_ID
export DASH=aws-insights-cost-test-$ACCOUNT_ID
export EXPORT=aws-insights-export-$ACCOUNT_ID
export STACK=aws-insights-cost-test
COMMON=("OrganizationName=Test-Account" "DashboardBucketName=$DASH" "ExportBucketName=$EXPORT" "CreateExportBucket=true" "EnableIdleScan=true" "LambdaCodeBucket=$ARTIFACTS" "LambdaCodeKeyPrefix=aws-insights" "EnableSecurity=false" "EnableCost=true")
echo $ACCOUNT_ID $ARTIFACTS $DASH $EXPORT
```

**Package, upload and deploy (5.2 to 5.4)**

```bash
aws s3 mb s3://$ARTIFACTS --region $REGION
python3 scripts/package_lambdas.py
aws s3 cp dist/cost-lambda.zip s3://$ARTIFACTS/aws-insights/cost-lambda.zip
aws cloudformation deploy \
  --template-file shared/cloudformation/setup.yaml \
  --stack-name $STACK \
  --capabilities CAPABILITY_NAMED_IAM \
  --region $REGION \
  --parameter-overrides "${COMMON[@]}" MonthlyBudget=12000 ExportPrefix=cost-exports CreateCostExport=false
```

**Synthetic export and pages (5.5 and 5.6)**

```bash
python3 cost/tools/make_sample_focus_export.py --out sample-export
aws s3 sync sample-export/cost-exports s3://$EXPORT/cost-exports
aws s3 ls s3://$EXPORT/cost-exports/focus-daily/data/
aws s3 cp cost/dashboard/cost-dashboard.html s3://$DASH/cost-dashboard.html
aws s3 cp overview/index.html s3://$DASH/index.html
```

**Run and verify (5.7 and 5.8)**

```bash
aws lambda invoke --function-name aws-insights-cost-lambda --region $REGION \
  --cli-read-timeout 0 --cli-binary-format raw-in-base64-out --payload '{}' cost-out.json
cat cost-out.json
aws logs tail /aws/lambda/aws-insights-cost-lambda --since 15m --region $REGION
aws s3 ls s3://$DASH/data/cost/
```

**View the pages locally (5.9)**

```bash
mkdir -p preview
cp cost/dashboard/cost-dashboard.html overview/index.html preview/
aws s3 sync s3://$DASH/data preview/data
cd preview && python3 -m http.server 8000
```

A browser cannot reach `localhost` inside CloudShell. In CloudShell, run the preview on a local computer instead, or deploy with `EnableCloudFront=true` and open the CloudFront address from the stack outputs.

**Tag keys (5.10)**

```bash
python3 -c "import json;c={'name':'Test-Account','export':{'bucket':'$EXPORT','prefix':'cost-exports','name':'focus-daily'},'output':{'bucket':'$DASH','prefix':'data/cost/'},'budget_monthly':12000,'tag_keys':['env','cost-center'],'idle_scan':{'regions':[]}};json.dump({'Variables':{'CONFIG_JSON':json.dumps(c)}},open('env.json','w'))"
aws lambda update-function-configuration --function-name aws-insights-cost-lambda --environment file://env.json --region $REGION
```

Run the `aws lambda invoke` command from "Run and verify" again, then refresh the preview data (`aws s3 sync s3://$DASH/data preview/data`). A later stack update restores the stack configuration and removes the tag keys.

**Repeat run (5.11)**

Run the `aws lambda invoke` command from "Run and verify" again. Expected: the same result with no errors.

**Idle resource test (Section 7)**

**Idle resource test (Section 7)**

Create the test resources:

```bash
VOL=$(aws ec2 create-volume --availability-zone ${REGION}a --size 1 --volume-type gp3 --query VolumeId --output text --region $REGION)
EIP=$(aws ec2 allocate-address --domain vpc --query AllocationId --output text --region $REGION)
echo $VOL $EIP
```

Run the function again and check the results as in Section 7. Then remove the test resources:

```bash
aws ec2 delete-volume --volume-id $VOL --region $REGION
aws ec2 release-address --allocation-id $EIP --region $REGION
```

**Part B (Section 8)**

```bash
aws s3 rm s3://$DASH/data/cost/ --recursive
aws cloudformation deploy \
  --template-file shared/cloudformation/setup.yaml \
  --stack-name $STACK \
  --capabilities CAPABILITY_NAMED_IAM \
  --region $REGION \
  --parameter-overrides "${COMMON[@]}" MonthlyBudget=100 ExportPrefix=real-export CreateCostExport=true
aws s3 ls s3://$EXPORT/real-export/focus-daily/data/ --recursive
```

Then run the `aws lambda invoke` command from "Run and verify", clear the old preview data (`rm -rf preview/data`), and sync again as in "View the pages locally" (8.4).

**Cleanup (Section 11)**

```bash
aws cloudformation delete-stack --stack-name $STACK --region $REGION
aws cloudformation wait stack-delete-complete --stack-name $STACK --region $REGION
aws s3 rm s3://$DASH --recursive
aws s3api delete-bucket --bucket $DASH --region $REGION
aws s3 rm s3://$EXPORT --recursive
aws s3api delete-bucket --bucket $EXPORT --region $REGION
aws s3 rm s3://$ARTIFACTS --recursive
aws s3api delete-bucket --bucket $ARTIFACTS --region $REGION
aws logs delete-log-group --log-group-name /aws/lambda/aws-insights-cost-lambda --region $REGION
rm -rf preview sample-export dist cost-out.json env.json
```

## 6. Part A verification checklist

| # | Check | Expected result |
|---|---|---|
| 1 | Source pill and header | Shows "live · FOCUS", and the organization name and account ID under the title |
| 2 | "As of" date | Yesterday's date (the current day is excluded) |
| 3 | Region filter | Lists `ap-south-1`, `eu-central-1` and `us-east-1` |
| 4 | Tag filter | After step 5.10: lists `env` and `cost-center` values, including `(untagged)`. Before step 5.10: no tag values are listed. |
| 5 | Service cards | Eight services, with amounts that include cents |
| 6 | Service drill-down | Region, env and cost-center rows add up to the card amount |
| 7 | Resource split | Expanding a region or tag row shows usage-based splits |
| 8 | Region and tag filters together | After step 5.10: totals fall when both are applied |
| 9 | Month-end forecast | Both methods show a value |
| 10 | Budget meter | Shows spend against the budget prorated by each month's actual days |
| 11 | Small amounts | Amounts under USD 1 show cents, and no amount displays as `$-0` |
| 12 | Overview Cost card | Shows a score. The breakdown lists Budget pace and Idle waste, and Tag coverage after step 5.10. The header shows the organization name and account ID.|
| 13 | Overview Security card | Shows "Not enabled" |
| 14 | Idle resources panel | Empty, or lists the items created in Section 7 |
| 15 | Repeat run | Identical figures after the second invocation |
| 16 | Run duration | Recorded from the log |

## 7. Idle resource detection test

Create one unattached volume and one unassociated Elastic IP, then scan again.

```powershell
$VOL = aws ec2 create-volume --availability-zone "${REGION}a" --size 1 --volume-type gp3 --query VolumeId --output text --region $REGION
$EIP = aws ec2 allocate-address --domain vpc --query AllocationId --output text --region $REGION
echo $VOL $EIP
```

Run step 5.7, refresh the preview data (`aws s3 sync s3://$DASH/data preview\data`) and reload the page.

| Check | Expected result |
|---|---|
| Idle resources panel | Lists the volume (EBS Volume) and the address (Elastic IP) with monthly cost estimates of about USD 0.08 and USD 3.60 |
| Detail text | "first detected today" for the volume |
| Overview Cost card | Idle waste appears in the score breakdown |

Remove the test resources, run step 5.7 again, refresh, and confirm that both items no longer appear.

```powershell
aws ec2 delete-volume --volume-id $VOL --region $REGION
aws ec2 release-address --allocation-id $EIP --region $REGION
```

## 8. Part B: Procedure with the real export

### 8.1 Clear the synthetic output

```powershell
aws s3 rm s3://$DASH/data/cost/ --recursive
```

### 8.2 Create the real Data Export through the stack

Update the stack so that it creates a daily FOCUS 1.2 Data Export into the export bucket under the prefix `real-export`. Run this in the payer (management) account or a standalone account.

```powershell
aws cloudformation deploy `
  --template-file shared\cloudformation\setup.yaml `
  --stack-name $STACK `
  --capabilities CAPABILITY_NAMED_IAM `
  --region $REGION `
  --parameter-overrides $COMMON MonthlyBudget=100 ExportPrefix=real-export CreateCostExport=true
```

Set `MonthlyBudget` to a value suited to the account.

### 8.3 Wait for the first delivery

Check for files, normally within 24 hours:

```powershell
aws s3 ls s3://$EXPORT/real-export/focus-daily/data/ --recursive
```

### 8.4 Run the function and view the result

Run step 5.7, then view the pages as in step 5.9 (clear `preview\data` first and sync again).

### 8.5 Reconcile with Cost Explorer and Billing

In Cost Explorer, select the same date range, daily granularity, and group by Service. In Billing and Cost Management, open Credits.

| Check | Expected result |
|---|---|
| Month total | Within 1 percent of Cost Explorer after matching charge types |
| Service ranking | Same top services |
| Credits card | Balance and next expiry match the Credits page. The estimated run-out shows "Not enough data" until about three daily snapshots exist. |
| Account with no spend | The Overview Cost card shows "No score" with "Not enough data yet", and the cost page shows USD 0 |
| Tag filter (optional) | After activating cost allocation tags in Billing and Cost Management and repeating step 5.10 with the prefix `real-export`, totals for the tag match Cost Explorer filtered by that tag |

Differences usually come from tax, credits, refunds and support charges, which Cost Explorer's default view may handle differently. Compare like with like.

## 9. Acceptance criteria

The test passes when all of the following are true:

1. The stack deploys without errors (step 5.4).
2. Part A checks 1 to 16 pass.
3. Section 7 shows both test resources, and they disappear after removal.
4. Part B totals reconcile within 1 percent, and the credits card matches the Credits page.
5. No run ends with an unhandled error in CloudWatch Logs.
6. A run for two months of data completes in under 3 minutes.

## 10. Troubleshooting

| Symptom | Likely cause | Action |
|---|---|---|
| Stack creation fails because a role or function already exists | Another AWS Insights stack is in the account, and the names are fixed | Delete the other stack, use another account, or change `CostLambdaRoleName` |
| Stack creation fails with an S3 error for the zip | The zip is missing or the bucket is in a different region | Repeat step 5.3 and confirm the artifacts bucket is in `us-east-1` |
| Stack creation fails with `AccessDenied` | The deploying user lacks a permission listed in Section 3 | Add the missing permission, or deploy with an administrator user, then repeat step 5.4 |
| `No BILLING_PERIOD folders found` | Wrong `ExportPrefix` or export name, or the export has not delivered yet | List the export bucket and compare the path with the stack parameters |
| `Not a FOCUS export, missing columns` | Wrong table selected in the export | Recreate the export from the stack with `CreateCostExport=true` |
| Lambda returns `AccessDenied` on S3 | Bucket permissions missing from the role | Confirm the stack completed and `CostMeterLambdaRole` has the export read and dashboard write policy |
| Log shows `Credits not read` with `AttributeError ... get_credits` | The package uses an older `boto3` | Repackage with `scripts/package_lambdas.py`, upload the zip and update the function |
| Log shows `Credits not read` with `AccessDeniedException` | The deployed role does not have `billing:GetCredits` | Update the stack from the current `setup.yaml` |
| Cost page shows USD 0 for every day | The export contains no cost rows yet, or the account has no spend | Download the export file and sum `BilledCost`. A zero total is correct for an account with no spend. |
| Dashboard shows "Couldn't load data" | Opened from disk, or `data/` not beside the page | Serve over HTTP and check the folder layout |
| Tag filter missing or shows only `(untagged)` | No tag keys in the configuration, tags not activated, or key spelling differs | Apply step 5.10, activate the tags in Billing and Cost Management, and compare key spelling |
| Totals differ from Cost Explorer | Tax, credits, refunds, support charges | Compare like with like using charge types |
| Idle panel always empty | `EnableIdleScan` is false, or the scan timed out | Redeploy with `EnableIdleScan=true`, and check the log for a timeout |
| Lambda times out | Very large export or many regions | Increase `Timeout` and `MemorySize` for `CostMeterFunction` in `setup.yaml` and update the stack |

## 11. Cleanup

The dashboard bucket and the export bucket are kept when the stack is deleted, so they are removed separately. The Data Export created by the stack is deleted with the stack.

```powershell
aws cloudformation delete-stack --stack-name $STACK --region $REGION
aws cloudformation wait stack-delete-complete --stack-name $STACK --region $REGION
aws s3 rm s3://$DASH --recursive
aws s3api delete-bucket --bucket $DASH --region $REGION
aws s3 rm s3://$EXPORT --recursive
aws s3api delete-bucket --bucket $EXPORT --region $REGION
aws s3 rm s3://$ARTIFACTS --recursive
aws s3api delete-bucket --bucket $ARTIFACTS --region $REGION
aws logs delete-log-group --log-group-name /aws/lambda/aws-insights-cost-lambda --region $REGION
Remove-Item -Recurse -Force preview, sample-export, dist, cost-out.json, env.json
```

Confirm in the console that the test volume and Elastic IP from Section 7 no longer exist.

## 12. Revision history

| Version | Date | Change |
|---|---|---|
| 1.0 | 06 October 2026 | Initial release |
| 1.1 | 28 November 2026 | Updated for single-account, self-hosted execution via `CONFIG_JSON` |
| 1.2 | 10 December 2026 | Install through `setup.yaml`, FOCUS 1.2, PowerShell and Bash commands in one document, credits, no-spend and small-amount checks added |
| 1.3 | 12 December 2026 | Clarified the data schema and FOCUS version references; added Bash steps for the idle resource test, repeat run and Part B; added a scope note on the guided install scripts and a note on sections without commands |