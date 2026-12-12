# Setup template

`cloudformation/setup.yaml` creates the storage, IAM roles, Lambda functions, and daily schedules needed to run AWS Insights inside an organization's own AWS account. 

| Resource | Created when | Purpose |
|---|---|---|
| Dashboard bucket | Always | Holds the dashboard HTML files and `data/`. Private, encrypted, public access blocked, HTTPS only, and retained if the stack is deleted. |
| Security Lambda, role, and daily schedule | `EnableSecurity` is `true` | Runs `lambda_function.py` on a `rate(1 day)` schedule with read-only audit/view permissions and writes results to `data/security/`. |
| Cost Lambda, role, and daily schedule | `EnableCost` is `true` | Runs `lambda_function.py` on a `rate(1 day)` schedule to read FOCUS Data Export files and write results to `data/cost/`. |
| Idle-scan permissions | `EnableCost` and `EnableIdleScan` are `true` | Adds read-only EC2 and ELB inspection permissions to the cost Lambda role for unattached volumes, unused Elastic IPs, and idle load balancers. |
| Export bucket and policy | `EnableCost` and `CreateExportBucket` are `true` | Creates the S3 bucket and delivery policy for AWS Data Exports. Deploy in the payer account. |

The template does not create the AWS Data Export itself. Create the FOCUS export in the console as described in `cost/README.md`, pointing it at your export bucket and prefix.

## Before deploying

* Package and upload `security-lambda.zip` and `cost-lambda.zip` to the S3 bucket named in `LambdaCodeBucket` (in the same region where you deploy the stack).
* Keep sensitive or account-specific configuration outside Git; pass `LambdaConfigJson` securely via `CONFIG_JSON` (or local `config.json` during testing).

## Deploy

```bash
aws cloudformation deploy \
  --template-file cloudformation/setup.yaml \
  --stack-name aws-insights \
  --capabilities CAPABILITY_NAMED_IAM \
  --parameter-overrides \
    DashboardBucketName=aws-insights-dashboard-<ACCOUNT_ID> \
    LambdaCodeBucket=aws-insights-artifacts-<ACCOUNT_ID> \
    EnableSecurity=true \
    EnableCost=true \
    ExportBucketName=aws-insights-export-<ACCOUNT_ID> \
    CreateExportBucket=true