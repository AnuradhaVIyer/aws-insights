# IAM policy templates

Replace the capitalised placeholders before use.

| File | Used for |
|---|---|
| `trust-policy.json` | Trust policy for every role the provider's Lambda assumes in a customer account. Includes the external ID condition. |
| `output-writer-policy.json` | Permission policy for a role (or bucket policy) that lets the Lambda write to the customer's dashboard bucket under `data/`. Covers cost and security. |
| `export-reader-policy.json` | Permission policy that lets the Lambda read the customer's Data Export (cost only). |
| `data-exports-bucket-policy.json` | Bucket policy that lets AWS Data Exports deliver files to the export bucket (cost only). |
| `provider-lambda-execution-policy.json` | Inline policy for the provider's Lambda execution role. |

Read-only scan roles use the AWS managed policies `SecurityAudit` and `job-function/ViewOnlyAccess`. The cost idle-resource scan role uses `ViewOnlyAccess`.
