<!-- docs/SOP-SEC-001-single-account-test.md -->
# SOP-SEC-001: Single-Account Test of the Security and Compliance Scanner

| Field | Value |
|---|---|
| Document ID | SOP-SEC-001 |
| Version | 1.2 |
| Date | 10 December 2026 |
| Owner | Anuradha Iyer |
| Applies to | `security/lambda/lambda_function.py`, `security/dashboard/security-dashboard.html` and `shared/cloudformation/setup.yaml` in the `aws-insights` repository (31 checks, scoring version 2) |

## 1. Purpose

Verify end to end, in a single AWS account, that the stack installs from `setup.yaml`, that the scanner runs with read-only permissions, evaluates the 31 checks, writes the JSON output to S3, detects fixed findings on a later run, and that the dashboard displays the results, including cost labels and optional services. This SOP covers the manual install. The guided install scripts are not covered here.


## 2. Scope

The scanner runs directly in the target AWS account using its execution role and writes output to the dashboard bucket in that account. The first release supports `us-east-1` only. The cost pillar is turned off for this test. This SOP covers the manual install. The guided install scripts are not covered here.

## 3. Prerequisites

| Item | Requirement |
|---|---|
| AWS account | A non-production account, or an account with no existing AWS Insights stack, because the role and function names are fixed |
| Permissions | Administrator access, or rights to do the following in `us-east-1`: create, update and delete CloudFormation stacks (with `CAPABILITY_NAMED_IAM`); create S3 buckets and bucket policies and upload objects; create IAM roles and policies, attach policies and pass the role to Lambda; create Lambda functions and invoke them; create EventBridge rules and targets; read and delete CloudWatch Logs groups; create and delete an EC2 security group and an EBS volume (Sections 7 and 8) |
| Tools | AWS CLI v2 (configured with `aws configure`), Python 3.9 or later with `pip`, Git, and Windows PowerShell for Windows OS and bash for Linux or MacOS. CloudShell is supported. |
| Files | The `aws-insights` repository. Run commands from the repository root unless noted otherwise. |
| Estimated time | 45 minutes |
| Estimated cost | Under USD 1. The test resources are deleted in Section 11. |

## 4. Resources created

| Resource | Name |
|---|---|
| CloudFormation stack | `aws-insights-sec-test` |
| Lambda artifacts bucket | `aws-insights-artifacts-<ACCOUNT_ID>` |
| Dashboard bucket | `aws-insights-sec-test-<ACCOUNT_ID>` |
| IAM role (Lambda execution) | `SecurityScannerLambdaRole` |
| Lambda function | `aws-insights-security-lambda` |
| Daily schedule | `aws-insights-security-lambda-schedule` |
| Test resources | One security group and one EBS volume, created in Section 7 and removed in Section 8 |

## 5. Procedure

The commands below are for Windows PowerShell. Bash and CloudShell equivalents are in Section 5.9.

### 5.1 Set variables

```powershell
$REGION = "us-east-1"
$ACCOUNT_ID = aws sts get-caller-identity --query Account --output text
$ARTIFACTS = "aws-insights-artifacts-$ACCOUNT_ID"
$DASH = "aws-insights-sec-test-$ACCOUNT_ID"
$STACK = "aws-insights-sec-test"
echo $ACCOUNT_ID $ARTIFACTS $DASH
```

### 5.2 Create the artifacts bucket and package the Lambda

```powershell
aws s3 mb s3://$ARTIFACTS --region $REGION
python scripts\package_lambdas.py
```

Expected: `dist\security-lambda.zip` and `dist\cost-lambda.zip` are created.

### 5.3 Upload the security package

Upload the package before the stack is created. Stack creation fails if the zip is missing.

```powershell
aws s3 cp dist\security-lambda.zip s3://$ARTIFACTS/aws-insights/security-lambda.zip
```

### 5.4 Deploy the stack

```powershell
aws cloudformation deploy `
  --template-file shared\cloudformation\setup.yaml `
  --stack-name $STACK `
  --capabilities CAPABILITY_NAMED_IAM `
  --region $REGION `
  --parameter-overrides `
    OrganizationName=Test-Account `
    DashboardBucketName=$DASH `
    LambdaCodeBucket=$ARTIFACTS `
    LambdaCodeKeyPrefix=aws-insights `
    EnableSecurity=true `
    EnableCost=false
```

Expected: the command ends with "Successfully created/updated stack".

### 5.5 Upload the pages

```powershell
aws s3 cp security\dashboard\security-dashboard.html s3://$DASH/security-dashboard.html
aws s3 cp overview\index.html s3://$DASH/index.html
```

### 5.6 Run the first scan

```powershell
aws lambda invoke --function-name aws-insights-security-lambda --region $REGION `
  --cli-read-timeout 0 --cli-binary-format raw-in-base64-out --payload "{}" security-out.json
Get-Content security-out.json
aws logs tail /aws/lambda/aws-insights-security-lambda --since 15m --region $REGION
```

Expected: a summary payload containing `file`, `score` and `open`, without an `error` key. Record the `Duration` and `Max Memory Used` values from the `REPORT` line of the log.

Reference result: 12.3 seconds and 253 MB used of 512 MB (9 December 2026, single test account, default settings).

### 5.7 Verify the output files

```powershell
aws s3 ls s3://$DASH/data/security/
```

Expected: `summary.json`, `security-manifest.json` and `security-<date>.json`.

### 5.8 View the pages locally

```powershell
mkdir preview
copy security\dashboard\security-dashboard.html preview\
copy overview\index.html preview\
aws s3 sync s3://$DASH/data preview\data
cd preview
python -m http.server 8000
```

Open `http://localhost:8000/index.html` and `http://localhost:8000/security-dashboard.html`. Do not open the files directly from disk. Press Ctrl+C to stop the server and run `cd ..` to return to the repository root.

### 5.9 Bash and CloudShell commands

These commands replace steps 5.1 to 5.8, 7, 8 and 11 for Bash. In CloudShell, the AWS CLI is already installed. Clone the repository first (`git clone https://github.com/AnuradhaVIyer/aws-insights.git`), change into it, and confirm Python is 3.9 or later with `python3 --version`. Run the commands from the repository root.

Sections 6, 9 and 10 contain no commands and apply to both shells.

**Variables (5.1)**

```bash
export REGION=us-east-1
export ACCOUNT_ID=$(aws sts get-caller-identity --query Account --output text)
export ARTIFACTS=aws-insights-artifacts-$ACCOUNT_ID
export DASH=aws-insights-sec-test-$ACCOUNT_ID
export STACK=aws-insights-sec-test
echo $ACCOUNT_ID $ARTIFACTS $DASH
```

**Package and upload (5.2 and 5.3)**

```bash
aws s3 mb s3://$ARTIFACTS --region $REGION
python3 scripts/package_lambdas.py
aws s3 cp dist/security-lambda.zip s3://$ARTIFACTS/aws-insights/security-lambda.zip
```

**Deploy the stack (5.4)**

```bash
aws cloudformation deploy \
  --template-file shared/cloudformation/setup.yaml \
  --stack-name $STACK \
  --capabilities CAPABILITY_NAMED_IAM \
  --region $REGION \
  --parameter-overrides \
    OrganizationName=Test-Account \
    DashboardBucketName=$DASH \
    LambdaCodeBucket=$ARTIFACTS \
    LambdaCodeKeyPrefix=aws-insights \
    EnableSecurity=true \
    EnableCost=false
```

**Upload the pages (5.5)**

```bash
aws s3 cp security/dashboard/security-dashboard.html s3://$DASH/security-dashboard.html
aws s3 cp overview/index.html s3://$DASH/index.html
```

**Run the scan and list the output (5.6 and 5.7)**

```bash
aws lambda invoke --function-name aws-insights-security-lambda --region $REGION \
  --cli-read-timeout 0 --cli-binary-format raw-in-base64-out --payload '{}' security-out.json
cat security-out.json
aws logs tail /aws/lambda/aws-insights-security-lambda --since 15m --region $REGION
aws s3 ls s3://$DASH/data/security/
```

**View the pages locally (5.8)**

```bash
mkdir -p preview
cp security/dashboard/security-dashboard.html overview/index.html preview/
aws s3 sync s3://$DASH/data preview/data
cd preview && python3 -m http.server 8000
```

A browser cannot reach `localhost` inside CloudShell. In CloudShell, run the preview on a local computer instead, or deploy with `EnableCloudFront=true` and open the CloudFront address from the stack outputs.

**Detection test (Section 7)**

```bash
VPC=$(aws ec2 describe-vpcs --filters Name=isDefault,Values=true --query "Vpcs[0].VpcId" --output text --region $REGION)
SG=$(aws ec2 create-security-group --group-name scan-test-open-ssh --description "scanner test" --vpc-id $VPC --query GroupId --output text --region $REGION)
aws ec2 authorize-security-group-ingress --group-id $SG --protocol tcp --port 22 --cidr 0.0.0.0/0 --region $REGION
VOL=$(aws ec2 create-volume --availability-zone ${REGION}a --size 1 --no-encrypted --query VolumeId --output text --region $REGION)
echo $SG $VOL
```

**Fixed-finding test (Section 8)**

```bash
aws ec2 delete-security-group --group-id $SG --region $REGION
aws ec2 delete-volume --volume-id $VOL --region $REGION
```

**Cleanup (Section 11)**

```bash
aws cloudformation delete-stack --stack-name $STACK --region $REGION
aws cloudformation wait stack-delete-complete --stack-name $STACK --region $REGION
aws s3 rm s3://$DASH --recursive
aws s3api delete-bucket --bucket $DASH --region $REGION
aws s3 rm s3://$ARTIFACTS --recursive
aws s3api delete-bucket --bucket $ARTIFACTS --region $REGION
aws logs delete-log-group --log-group-name /aws/lambda/aws-insights-security-lambda --region $REGION
rm -rf preview dist security-out.json
```

## 6. Verification checklist (first scan)

| # | Check | Expected result |
|---|---|---|
| 1 | Lambda invocation | Returns `file` and `score`, no `error` key |
| 2 | Output files | Manifest, summary and dated JSON exist in `data/security/` |
| 3 | Score gauge and severity counts | Score, open findings and counts by severity are displayed |
| 4 | "Could not run" notice | Absent, or lists only checks that need permissions not granted. A service that is not enabled is not listed here. |
| 5 | Optional services | Checks 28 (GuardDuty) and 30 (Security Hub) show the Optional chip and are excluded from the score when the service is off. Check 29 shows as not applicable when GuardDuty is off. |
| 6 | Cost labels | Each finding shows a cost chip (Free, $, $$ or $$$) with a tooltip. The finding details show a "Cost to fix" callout with a pricing link. |
| 7 | Findings section | Each finding expands to explanation, fix steps and affected resources |
| 8 | Filters | Severity, service, region, framework and status filters change the list. The status filter includes "All". |
| 9 | Compliance frameworks | HIPAA-aligned, CIS and SOC 2 percentages are displayed, with failing checks on expand |
| 10 | Header | Shows the organization name and account ID under the page title |
| 11 | Source pill | Shows "live" |
| 12 | Trend chart | Shows "appears after the second scan" until a second scan exists |
| 13 | Overview page | The Security card shows the score and "as of" date. The Cost card shows "Not enabled". The header shows the organization name and account ID.|
| 14 | Scan duration | Recorded from the log |

## 7. Detection test

Create two known findings, then scan again.

```powershell
$VPC = aws ec2 describe-vpcs --filters Name=isDefault,Values=true --query "Vpcs[0].VpcId" --output text --region $REGION
$SG = aws ec2 create-security-group --group-name scan-test-open-ssh --description "scanner test" --vpc-id $VPC --query GroupId --output text --region $REGION
aws ec2 authorize-security-group-ingress --group-id $SG --protocol tcp --port 22 --cidr 0.0.0.0/0 --region $REGION
$VOL = aws ec2 create-volume --availability-zone "${REGION}a" --size 1 --no-encrypted --query VolumeId --output text --region $REGION
echo $SG $VOL
```

The security group is not attached to any instance. If EBS encryption by default is on, the volume is created encrypted and the volume finding will not appear. This is expected.

Run the scan again (step 5.6), refresh the preview data (`aws s3 sync s3://$DASH/data preview\data`, then reload the page), and confirm:

| Check | Expected result |
|---|---|
| Security groups open to the internet on SSH or RDP | Lists the test security group |
| Unencrypted EBS volumes and databases | Lists the test volume |

## 8. Fixed-finding test

```powershell
aws ec2 delete-security-group --group-id $SG --region $REGION
aws ec2 delete-volume --volume-id $VOL --region $REGION
```

Run the scan again and refresh the preview data. Expected: both findings appear with the status filter set to Fixed, and the trend chart shows two points.

## 9. Acceptance criteria

The test passes when all of the following are true:

1. The stack deploys without errors (step 5.4).
2. Sections 6 and 7 pass.
3. Section 8 shows both findings as Fixed.
4. No scan ends with an unhandled error in CloudWatch Logs.
5. Scan duration with default settings is under 3 minutes.

## 10. Troubleshooting

| Symptom | Likely cause | Action |
|---|---|---|
| Stack creation fails because a role or function already exists | Another AWS Insights stack is in the account, and the names are fixed | Delete the other stack, use another account, or change `SecurityLambdaRoleName` |
| Stack creation fails with an S3 error for the zip | The zip is missing or the bucket is in a different region | Repeat step 5.3 and confirm the artifacts bucket is in `us-east-1` |
| Stack creation fails with `AccessDenied` | The deploying user lacks a permission listed in Section 3 | Add the missing permission, or deploy with an administrator user, then repeat step 5.4 |
| Lambda returns an `error` with `AccessDenied` on S3 | Bucket permissions missing from the role | Confirm the stack completed and `SecurityScannerLambdaRole` has the dashboard write policy |
| One check listed under "could not run" | Missing read permission for that service | Read the message shown, then verify `SecurityAudit` and `ViewOnlyAccess` are attached to `SecurityScannerLambdaRole` |
| Lambda times out | Very large account | Reduce the `regions` list by editing the `CONFIG_JSON` environment variable of the function. A stack parameter for regions is on the Roadmap. The function timeout is 900 seconds.
| Dashboard shows "could not be loaded" | Opened from disk, or `data/` folder not beside the page | Serve over HTTP and confirm the folder layout |
| Cost chips or the Optional chip are missing | Older Lambda package or older page in use | Repackage and upload the zip, update the function, upload the page again and press Ctrl+F5 |
| Trend chart is blank | Chart library blocked or no internet | Check network access to `cdnjs.cloudflare.com` |

## 11. Cleanup

The dashboard bucket is kept when the stack is deleted, so it is removed separately.

```powershell
aws cloudformation delete-stack --stack-name $STACK --region $REGION
aws cloudformation wait stack-delete-complete --stack-name $STACK --region $REGION
aws s3 rm s3://$DASH --recursive
aws s3api delete-bucket --bucket $DASH --region $REGION
aws s3 rm s3://$ARTIFACTS --recursive
aws s3api delete-bucket --bucket $ARTIFACTS --region $REGION
aws logs delete-log-group --log-group-name /aws/lambda/aws-insights-security-lambda --region $REGION
Remove-Item -Recurse -Force preview, dist, security-out.json
```

Confirm in the console that the security group and volume from Section 7 no longer exist.

## 12. Revision history

| Version | Date | Change |
|---|---|---|
| 1.0 | 06 October 2026 | Initial release |
| 1.1 | 28 November 2026 | Updated for single-account, self-hosted execution via `CONFIG_JSON` |
| 1.2 | 10 December 2026 | Install through `setup.yaml`, PowerShell commands, cost labels and optional services added to the checklist, measured scan duration added |
| 1.3 | 12 December 2026 | Added a note on how to change the scanned regions; added a scope note on the guided install scripts and a note on sections without commands |