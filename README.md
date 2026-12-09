# AWS Insights

Open-source Well-Architected security, cost, and audit dashboards for an AWS account, organised around the six pillars of the AWS Well-Architected Framework. Cost Optimization and Security are built and live; Reliability, Operational Excellence, Performance Efficiency, and Sustainability are planned and will be added incrementally where practical, verifiable checks make sense.

Built as a zero-seat-license, self-hosted alternative for small organizations, NGOs, and resource-constrained teams that want transparent configuration and cost checks without paying for expensive security reviews, enterprise posture tools, or seat-based analytics. Scheduled Lambdas run directly inside your own AWS account with least-privilege permissions, write JSON into your own S3 bucket, and static HTML dashboards display it. No data ever leaves your AWS account.

The code, including the Lambda scanners, is open source, and the public demo repository is generated from this codebase.

AWS Insights is an independent tool and is not provided or endorsed by AWS.

## Architecture
![Architecture Diagram](assets/AWS-Insights-Architecture-Diagram.png)
- **Region & Stack (`us-east-1`):** CloudFormation (`setup.yaml`) provisions the daily EventBridge schedules, Cost and Security Lambda functions, IAM roles, the dashboard S3 bucket (`<org>-insights-dashboard`), and—when enabled—the cost export S3 bucket (`<org>-insights-exports`).
- **Lambda Artifacts Bucket (`<org>-lambda-artifacts`):** Created ahead of stack deployment so CloudFormation can pull `cost-lambda.zip` and `security-lambda.zip` during function creation.
- **AWS Billing & Cost Management Data Exports (FOCUS 1.2):** Generates FOCUS 1.2 export files and writes them into `<org>-insights-exports` (typically configured in the payer/management or standalone account).
- **EventBridge & Lambda Scanners:** Daily triggers invoke the Cost and Security Lambdas inside your AWS account using least-privilege permissions and `CONFIG_JSON`. The Cost Lambda reads FOCUS 1.2 files from `<org>-insights-exports` and writes `data/cost/` JSON reports; the Security Lambda audits account posture and writes `data/security/` JSON reports.
- **Dashboard Bucket (`<org>-insights-dashboard`) & Optional CloudFront:** Holds static HTML dashboards (`index.html`, `cost-dashboard.html`, `security-dashboard.html`) alongside `data/cost/` and `data/security/` JSON outputs, optionally served over HTTPS via CloudFront.

## Layout

```text
aws-insights/
├── README.md
├── CONTRIBUTING.md
├── CODE_OF_CONDUCT.md
├── SECURITY.md
├── LICENSE
├── docs/                         SOPs
├── assets/                       architecture diagrams
├── overview/                     index.html (roll-up page, shown in demo and live)
├── cost/
│   ├── lambda/                   lambda_function.py, config.example.json
│   ├── dashboard/                cost-dashboard.html
│   ├── sample-data/              demo data ("source": "demo")
│   ├── tools/                    sample data and synthetic export generators
│   └── README.md
├── security/
│   ├── lambda/                   lambda_function.py, config.example.json
│   ├── dashboard/                security-dashboard.html
│   ├── sample-data/
│   ├── tools/
│   └── README.md
├── shared/
│   ├── iam-policies/             output, export, and data-export bucket policy templates
│   └── cloudformation/           setup.yaml and README.md
├── demo/                         series.html (demo only) and README for the demo repository
└── scripts/                      build_demo.py, package_lambdas.py
```

## Target bucket layout

```text
dashboard-bucket/
├── index.html                  roll-up page (overall score and one card per pillar)
├── cost-dashboard.html
├── security-dashboard.html
└── data/
    ├── cost/        summary.json, manifest.json, cost-data-YYYY-MM.json, resource-splits.json, idle-resources.json
    └── security/    summary.json, security-manifest.json, security-YYYY-MM-DD.json
```

The demo repository adds `series.html`, a companion page for the 12-week security series, and uses the exact same folder layout so the dashboards behave identically in demo and live deployments.

Each pillar is a self-contained module with its own Lambda and dashboard, following the same folder layout, JSON conventions, and theme. Both existing modules cover a single AWS account per deployment. Multi-account support is out of scope for this version.

## Pillar summary files

Each enabled pillar writes `data/<pillar>/summary.json`. The overview page (`index.html`) shows a pillar as enabled only when this file exists, so the same page serves both demo and live deployments. A built pillar without a summary shows "Not enabled"; a pillar that is not built shows "Planned".

| Field | Meaning |
|---|---|
| `pillar`, `title` | Pillar id and display name |
| `score` | 0 to 100, or `null` when it cannot be measured |
| `as_of` | Date of the data. In live use, data older than 14 days is flagged as stale |
| `source` | `demo` or `live` |
| `headline` | One line summary shown on the card |
| `metrics` | List of `label` and `value` pairs shown when the card is opened |
| `breakdown` | List of `label`, `value`, and optional `note` rows showing how the score is made up |
| `link` | Dashboard page to open |

The overall score on the overview page is the simple average of the enabled pillars. Status labels: 80 and above Good, 60 to 79 Fair, below 60 Needs attention.

The cost score is out of 100: budget pace 40 (full marks at or under budget, zero at 130 percent of budget), idle waste 30 (full marks at 1 percent of spend or less, zero at 10 percent or more), and tag coverage 30 (full marks at 95 percent of spend fully tagged, zero at 50 percent or less). A part that cannot be measured is left out and the rest is rescaled. The security score is the severity-weighted share of passing checks.

## End-to-end deployment

CloudFormation provisions the dashboard bucket, optional cost export bucket, IAM execution roles, Lambda functions, and daily EventBridge schedules—but it does **not** create the Lambda artifact bucket or upload local files from disk. Follow this order:

### 1. (Optional) Generate and validate demo files

If you are updating or publishing the standalone demo site:

```bash
python3 cost/tools/make_sample_data.py
python3 security/tools/make_sample_data.py
python3 scripts/build_demo.py --check
python3 scripts/build_demo.py --out ../aws-insights-demo
```

`build_demo.py` copies `index.html`, both dashboards, both `sample-data/` trees, `series.html`, and `demo/README.md`, and fails validation if any real 12-digit account ID, ARN, or email address is detected.

### 2. Package the Lambda functions

```bash
python3 scripts/package_lambdas.py
```

This creates `dist/cost-lambda.zip` and `dist/security-lambda.zip` containing only `lambda_function.py`. Keep `dist/` in `.gitignore`.

### 3. Create the Lambda artifact bucket and upload the zips

Create (or choose) an S3 bucket in the **same AWS region** where you will deploy the CloudFormation stack, and upload both zip archives **before** running CloudFormation (stack creation fails if the zip keys are missing):

```bash
aws s3 mb s3://your-org-lambda-artifacts --region us-east-1
aws s3 cp dist/cost-lambda.zip s3://your-org-lambda-artifacts/aws-insights/cost-lambda.zip
aws s3 cp dist/security-lambda.zip s3://your-org-lambda-artifacts/aws-insights/security-lambda.zip
```

*(Ensure the `S3Key` filenames in your CloudFormation template match `cost-lambda.zip` and `security-lambda.zip`.)*

### 4. Deploy the CloudFormation stack

Deploy `shared/cloudformation/setup.yaml` (see `shared/cloudformation/README.md` for full parameter details). When `CreateExportBucket=true`, **deploy in the payer (management) account** so AWS Data Exports can write to the export bucket:

```bash
aws cloudformation deploy \
  --template-file shared/cloudformation/setup.yaml \
  --stack-name aws-insights \
  --capabilities CAPABILITY_NAMED_IAM \
  --parameter-overrides \
    DashboardBucketName=your-org-insights-dashboard \
    LambdaCodeBucket=your-org-lambda-artifacts \
    LambdaCodeKeyPrefix=aws-insights \
    EnableSecurity=true \
    EnableCost=true \
    ExportBucketName=your-org-cost-exports \
    CreateExportBucket=true \
    OrganizationName="My Org" \
    MonthlyBudget=1000 \
```

If you prefer manual setup instead of CloudFormation, reference templates for the IAM execution and bucket policies are in `shared/iam-policies/` (`output-writer-policy.json`, `export-reader-policy.json`, `data-exports-bucket-policy.json`) alongside `SecurityAudit` and `job-function/ViewOnlyAccess`.

### 5. Upload dashboard HTML files and enable Data Exports

1. Upload `overview/index.html`, `cost/dashboard/cost-dashboard.html`, and `security/dashboard/security-dashboard.html` to the root of `DashboardBucketName`:
   ```bash
   aws s3 cp overview/index.html s3://your-org-insights-dashboard/index.html
   aws s3 cp cost/dashboard/cost-dashboard.html s3://your-org-insights-dashboard/cost-dashboard.html
   aws s3 cp security/dashboard/security-dashboard.html s3://your-org-insights-dashboard/security-dashboard.html
   ```
2. In the AWS Billing and Cost Management console (payer account), create a **FOCUS 1.2** Data Export pointing to `ExportBucketName` and `ExportPrefix` (see `cost/README.md`).

## Configuration

Deployment settings (account IDs, bucket names, budgets, tag keys) are not stored in this repository. Each Lambda reads them from its `CONFIG_JSON` environment variable (populated via `LambdaConfigJson` in CloudFormation or local `config.json` during testing). Keep a private backup of each configuration outside Git; local `config.json` files are ignored by `.gitignore`.

## Release routine

1. Change code or a dashboard in this repository and test it with the sample data.
2. Regenerate sample data if the data format changed (`cost/tools/make_sample_data.py`, `security/tools/make_sample_data.py`).
3. Tag a release, for example `v1.2`.
4. Run `scripts/build_demo.py`, review `git status` in the demo repository, then commit and push.
5. Package the Lambdas with `python3 scripts/package_lambdas.py`, upload the updated zips to `LambdaCodeBucket`, and redeploy/update the CloudFormation stack.
6. Upload updated dashboard HTML files (`index.html`, `cost-dashboard.html`, `security-dashboard.html`) to `DashboardBucketName`.

## Testing

Single-account test procedures are in `docs/`: `SOP-COST-001-single-account-test.md` and `SOP-SEC-001-single-account-test.md`. Each module README describes setup, permissions, configuration, and output formats.

## Contributing, security and licence

Contributions are welcome. See `CONTRIBUTING.md`, `CODE_OF_CONDUCT.md` and `SECURITY.md`. The project is released under the Apache 2.0 licence (see `LICENSE`).

AWS Insights is an independent tool and is not provided or endorsed by AWS.