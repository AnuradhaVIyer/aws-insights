# Customer setup template

`customer-setup.yaml` creates everything the customer needs in their AWS account:

| Resource | Created when | Purpose |
|---|---|---|
| Dashboard bucket | Always | Holds the dashboard HTML and the `data/` folder. Private, encrypted, public access blocked, HTTPS only. Retained if the stack is deleted. |
| `SecurityScanReadOnly` role | `EnableSecurity` | Read-only access (`SecurityAudit`, `ViewOnlyAccess`) for the scan |
| `SecurityScanOutputWriter` role | `EnableSecurity` | Writes results to `data/security/` |
| `CostMeterReader` role | `EnableCost` | Reads the Data Export files |
| `CostMeterOutputWriter` role | `EnableCost` | Writes results to `data/cost/` |
| `CostMeterReadOnly` role | `EnableCost` and `EnableIdleScan` | Read-only access (`ViewOnlyAccess`) for the idle-resource scan |
| Export bucket and policy | `EnableCost` and `CreateExportBucket` | Bucket that AWS Data Exports can deliver to |

Every role trusts only the provider's Lambda execution role, and only when the external ID is supplied.

The template does not create the Data Export itself. Create it in the console as described in `cost/README.md`, choosing the export bucket and prefix.

## Before deploying

The provider's Lambda execution roles (`SecurityScannerLambdaRole`, `CostMeterLambdaRole`) must exist, because IAM checks that the trusted roles exist. Role names are fixed, so deploy the template once per account.

## Deploy

```
aws cloudformation deploy \
  --template-file customer-setup.yaml \
  --stack-name aws-insights-setup \
  --capabilities CAPABILITY_NAMED_IAM \
  --parameter-overrides \
    ProviderAccountId=111122223333 \
    ExternalId=replace-with-a-random-16-to-64-character-value \
    DashboardBucketName=yourbrand-insights-customer \
    EnableSecurity=true \
    EnableCost=true \
    ExportBucketName=customer-cost-exports \
    CreateExportBucket=true
```

Run it in the payer account when `CreateExportBucket` is `true`, because the Data Export is created there. For a cost-only or security-only setup, set the other `Enable` parameter to `false`.

## Parameters

| Parameter | Default | Meaning |
|---|---|---|
| `ProviderAccountId` | required | Provider's 12-digit account ID |
| `ExternalId` | required | Shared secret, 16 to 64 characters |
| `DashboardBucketName` | required | Globally unique bucket name |
| `EnableSecurity` | `true` | Create the security roles |
| `SecurityLambdaRoleName` | `SecurityScannerLambdaRole` | Provider's security Lambda role name |
| `EnableCost` | `true` | Create the cost roles |
| `CostLambdaRoleName` | `CostMeterLambdaRole` | Provider's cost Lambda role name |
| `ExportBucketName` | `none` | Required when `EnableCost` is `true` |
| `ExportPrefix` | `cost-exports` | Prefix configured in the Data Export |
| `CreateExportBucket` | `false` | Create the export bucket and delivery policy |
| `EnableIdleScan` | `false` | Create the idle-resource scan role |

## After deploying

Send the provider the stack outputs (account ID and role ARNs) for the Lambda configuration, and upload the dashboard HTML files to the root of the dashboard bucket.

## Single-account test

In a single-account test, set `ProviderAccountId` to the same account and create the Lambda execution roles first. This template can replace the manual bucket and role steps in the SOPs.
