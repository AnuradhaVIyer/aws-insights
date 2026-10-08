# SOP-SEC-001: Single-Account Test of the Security and Compliance Scanner

| Field | Value |
|---|---|
| Document ID | SOP-SEC-001 |
| Version | 1.0 |
| Date | 06 October 2026 |
| Owner | Anuradha Iyer |
| Applies to | `security/lambda/lambda_function.py` and `security/dashboard/security-dashboard.html` in the `aws-insights` repository (schema 1.0) |

## 1. Purpose

Verify end to end, in one AWS account, that the scanner assumes its read-only role, evaluates the 20 checks, writes the JSON output to S3, detects fixed findings on a later run, and that the dashboard displays the results.

## 2. Scope

The test account plays both roles: provider (runs the Lambda) and customer (owns the scanned resources and the output bucket). A second account is not required. The scanner covers one account per customer.

## 3. Prerequisites

| Item | Requirement |
|---|---|
| AWS account | A non-production account |
| Permissions | Administrator access, or rights to manage IAM, Lambda, S3, EC2, and CloudWatch Logs |
| Tools | AWS CLI v2, Python 3.12, and a Bash shell (WSL2 or CloudShell) |
| Files | The `aws-insights` repository. Run all commands from the `security/lambda` folder. |
| Estimated time | 45 minutes |
| Estimated cost | Under USD 1. The test volume is deleted within the hour. |

## 4. Resources created

| Resource | Name |
|---|---|
| S3 bucket | `securitymeter-test-<ACCOUNT_ID>` |
| IAM role (Lambda execution) | `SecurityScannerLambdaRole` |
| IAM role (read-only scan) | `SecurityScanReadOnly` |
| Lambda function | `SecurityScanner` |
| Test resources | One security group and one EBS volume, created in Section 7 and removed in Section 8 |

## 5. Procedure

### 5.1 Set variables

```bash
export REGION=ap-south-1
export ACCOUNT_ID=$(aws sts get-caller-identity --query Account --output text)
export BUCKET=securitymeter-test-$ACCOUNT_ID
export EXTERNAL_ID=$(openssl rand -hex 16)
echo $ACCOUNT_ID $BUCKET $EXTERNAL_ID
```

Record the external ID. It is required again in step 5.5.

### 5.2 Create the output bucket

```bash
aws s3api create-bucket --bucket $BUCKET --region $REGION \
  --create-bucket-configuration LocationConstraint=$REGION
aws s3api put-public-access-block --bucket $BUCKET \
  --public-access-block-configuration BlockPublicAcls=true,IgnorePublicAcls=true,BlockPublicPolicy=true,RestrictPublicBuckets=true
```

For `us-east-1`, omit the `--create-bucket-configuration` option.

### 5.3 Create the Lambda execution role

```bash
cat > lambda-trust.json <<EOF
{"Version":"2012-10-17","Statement":[{"Effect":"Allow","Principal":{"Service":"lambda.amazonaws.com"},"Action":"sts:AssumeRole"}]}
EOF

aws iam create-role --role-name SecurityScannerLambdaRole \
  --assume-role-policy-document file://lambda-trust.json

cat > lambda-policy.json <<EOF
{"Version":"2012-10-17","Statement":[
 {"Effect":"Allow","Action":"sts:AssumeRole","Resource":"arn:aws:iam::$ACCOUNT_ID:role/SecurityScanReadOnly"},
 {"Effect":"Allow","Action":["logs:CreateLogGroup","logs:CreateLogStream","logs:PutLogEvents"],"Resource":"*"},
 {"Effect":"Allow","Action":["s3:GetObject","s3:PutObject"],"Resource":"arn:aws:s3:::$BUCKET/data/*"},
 {"Effect":"Allow","Action":"s3:ListBucket","Resource":"arn:aws:s3:::$BUCKET"}
]}
EOF

aws iam put-role-policy --role-name SecurityScannerLambdaRole \
  --policy-name SecurityScannerAccess --policy-document file://lambda-policy.json
```

### 5.4 Create the read-only scan role

```bash
cat > scan-trust.json <<EOF
{"Version":"2012-10-17","Statement":[{"Effect":"Allow",
 "Principal":{"AWS":"arn:aws:iam::$ACCOUNT_ID:role/SecurityScannerLambdaRole"},
 "Action":"sts:AssumeRole",
 "Condition":{"StringEquals":{"sts:ExternalId":"$EXTERNAL_ID"}}}]}
EOF

aws iam create-role --role-name SecurityScanReadOnly \
  --assume-role-policy-document file://scan-trust.json
aws iam attach-role-policy --role-name SecurityScanReadOnly \
  --policy-arn arn:aws:iam::aws:policy/SecurityAudit
aws iam attach-role-policy --role-name SecurityScanReadOnly \
  --policy-arn arn:aws:iam::aws:policy/job-function/ViewOnlyAccess
```

Wait 15 seconds for the roles to propagate before the next step.

### 5.5 Create the configuration file

```bash
cat > config.json <<EOF
{"customers":[{
  "name":"Test Account",
  "output":{"bucket":"$BUCKET","prefix":"data/security/"},
  "regions":["$REGION","us-east-1"],
  "account":{
    "id":"$ACCOUNT_ID","name":"test-account",
    "role_arn":"arn:aws:iam::$ACCOUNT_ID:role/SecurityScanReadOnly",
    "external_id":"$EXTERNAL_ID"}
}]}
EOF
```

The `regions` list limits the scan to two regions for the test. An empty list scans all enabled regions.

### 5.6 Package and create the Lambda function

```bash
python3 -m zipfile -c function.zip lambda_function.py config.json

aws lambda create-function --function-name SecurityScanner \
  --runtime python3.12 --handler lambda_function.lambda_handler \
  --role arn:aws:iam::$ACCOUNT_ID:role/SecurityScannerLambdaRole \
  --zip-file fileb://function.zip --timeout 900 --memory-size 1024 \
  --region $REGION
```

For this test the configuration file is packaged with the function. For customer deployments, supply the configuration through the `CONFIG_JSON` environment variable.

### 5.7 Run the first scan

```bash
aws lambda invoke --function-name SecurityScanner --region $REGION \
  --cli-binary-format raw-in-base64-out --payload '{}' out.json
cat out.json
aws logs tail /aws/lambda/SecurityScanner --since 15m --region $REGION
```

Expected output: a JSON list containing `customer`, `file`, `score`, and `open`.

### 5.8 Verify the output files

```bash
aws s3 ls s3://$BUCKET/data/security/
```

Expected: `security-manifest.json` and `security-<date>.json`.

### 5.9 View the dashboard locally

```bash
mkdir preview && cd preview
cp ../../dashboard/security-dashboard.html .
aws s3 sync s3://$BUCKET/data ./data
python3 -m http.server 8000
```

Open `http://localhost:8000/security-dashboard.html`. Do not open the file directly from disk.

## 6. Verification checklist (first scan)

| # | Check | Expected result |
|---|---|---|
| 1 | Lambda invocation | Returns `file` and `score`, no `error` key |
| 2 | Output files | Manifest and dated JSON exist in `data/security/` |
| 3 | Score gauge and severity counts | Score, open findings, and counts by severity are displayed |
| 4 | "Could not run" notice | Absent, or lists only checks that need permissions not granted |
| 5 | Findings section | Each finding expands to explanation, fix steps, and affected resources |
| 6 | Filters | Severity, service, region, framework, and status filters change the list |
| 7 | Compliance frameworks | HIPAA-aligned, CIS, and SOC 2 percentages are displayed, with failing checks on expand |
| 8 | Header | Shows the test account name and ID above the severity counts |
| 9 | Source pill | Shows "live" |
| 10 | Trend chart | Shows "appears after the second scan" until a second scan exists |

## 7. Detection test

Create two known findings, then scan again.

```bash
VPC=$(aws ec2 describe-vpcs --filters Name=isDefault,Values=true \
  --query "Vpcs[0].VpcId" --output text --region $REGION)
SG=$(aws ec2 create-security-group --group-name scan-test-open-ssh \
  --description "scanner test" --vpc-id $VPC --query GroupId --output text --region $REGION)
aws ec2 authorize-security-group-ingress --group-id $SG --protocol tcp \
  --port 22 --cidr 0.0.0.0/0 --region $REGION
VOL=$(aws ec2 create-volume --availability-zone ${REGION}a --size 1 --no-encrypted \
  --query VolumeId --output text --region $REGION)
echo $SG $VOL
```

The security group is not attached to any instance. If EBS encryption by default is on, the volume is created encrypted and the volume finding will not appear; this is expected.

Run the scan again (step 5.7), refresh the preview data (step 5.9), and confirm:

| Check | Expected result |
|---|---|
| Security groups open to the internet on SSH or RDP | Lists the test security group |
| Unencrypted EBS volumes and databases | Lists the test volume |

## 8. Fixed-finding test

```bash
aws ec2 delete-security-group --group-id $SG --region $REGION
aws ec2 delete-volume --volume-id $VOL --region $REGION
```

Run the scan again and refresh the preview data. Expected: both findings appear under Findings with the status filter set to Fixed, and the trend chart shows two points.

## 9. Acceptance criteria

The test passes when all of the following are true:

1. Sections 6 and 7 pass.
2. Section 8 shows both findings as Fixed.
3. No scan ends with an unhandled error in CloudWatch Logs.
4. Scan duration for the two test regions is under 3 minutes.

## 10. Troubleshooting

| Symptom | Likely cause | Action |
|---|---|---|
| "Could not assume role" in the Overview notice | Role name, trust policy, or external ID mismatch | Compare the external ID in `config.json` with the role's trust policy |
| Lambda returns an `error` with `AccessDenied` on S3 | Missing bucket permissions | Confirm the policy in step 5.3 includes `s3:ListBucket` on the bucket |
| One check listed under "could not run" | Missing read permission for that service | Read the message shown, then add the permission to `SecurityScanReadOnly` |
| Lambda times out | Too many regions or very large account | Reduce the `regions` list |
| Dashboard shows "could not be loaded" | Opened from disk, or `data/` folder not beside the page | Serve over HTTP and confirm the folder layout |
| Trend chart is blank | Chart library blocked or no internet | Check network access to `cdnjs.cloudflare.com` |
| Role creation fails with "Invalid principal" | Lambda role not yet propagated | Wait 15 seconds and repeat |

## 11. Cleanup

```bash
aws lambda delete-function --function-name SecurityScanner --region $REGION
aws logs delete-log-group --log-group-name /aws/lambda/SecurityScanner --region $REGION
aws iam delete-role-policy --role-name SecurityScannerLambdaRole --policy-name SecurityScannerAccess
aws iam delete-role --role-name SecurityScannerLambdaRole
aws iam detach-role-policy --role-name SecurityScanReadOnly --policy-arn arn:aws:iam::aws:policy/SecurityAudit
aws iam detach-role-policy --role-name SecurityScanReadOnly --policy-arn arn:aws:iam::aws:policy/job-function/ViewOnlyAccess
aws iam delete-role --role-name SecurityScanReadOnly
aws s3 rm s3://$BUCKET --recursive
aws s3api delete-bucket --bucket $BUCKET --region $REGION
rm -rf preview function.zip config.json out.json lambda-trust.json lambda-policy.json scan-trust.json
```

Confirm in the console that the security group and volume from Section 7 no longer exist.

## 12. Revision history

| Version | Date | Change |
|---|---|---|
| 1.0 | 06 October 2026 | Initial release |
