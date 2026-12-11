# IAM policy templates

Replace the capitalised placeholders before use. These templates are reference examples for running AWS Insights directly inside an organization's own AWS account using each Lambda's execution role. The CloudFormation template `shared/cloudformation/setup.yaml` already includes the equivalent permissions, so these files are needed only for manual setups, except `installer-policy.json`, which the install scripts use.

| File | Used for |
|---|---|
| `output-writer-policy.json` | Lets the Lambdas write dashboard JSON under `data/` in the organization's dashboard bucket (covers cost and security). |
| `export-reader-policy.json` | Lets the cost Lambda read FOCUS Data Export files from the export bucket (cost only). If `EXPORT_PREFIX` is empty and files sit at the bucket root, use `arn:aws:s3:::EXPORT_BUCKET/*`. |
| `data-exports-bucket-policy.json` | Bucket policy allowing AWS Data Exports to deliver files to the export bucket (cost only). |
| `bcm-data-exports-policy.json` | Permissions to manage AWS Data Exports and read Cost Explorer billing data (cost only). |
| `cloudfront-s3-oac-policy.json` | Bucket policy allowing a CloudFront distribution to read the private dashboard bucket through Origin Access Control. |
| `installer-policy.json` | Minimum permissions for the temporary installer user created by `scripts/install.ps1` and `scripts/install.sh`. The scripts replace `ACCOUNT_ID` automatically. |

Read-only security checks use `SecurityAudit` and `job-function/ViewOnlyAccess` (plus `AWSLambdaBasicExecutionRole` for Lambda logs). Cost idle-resource checks use read-only EC2 and ELB describe permissions (`ViewOnlyAccess` or scoped describe actions).