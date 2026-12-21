# AWS Insights

Open-source Well-Architected security, cost, and audit checks for an AWS account, organized around the six pillars of the AWS Well-Architected Framework. Cost Optimization and Security are built and live; Reliability, Operational Excellence, Performance Efficiency, and Sustainability are planned and will be added incrementally where practical, verifiable checks make sense.

Built as a zero-seat-license, self-hosted alternative for small organizations, NGOs, and resource-constrained teams that want transparent configuration and cost checks without paying for expensive security reviews, enterprise posture tools, or seat-based analytics. Scheduled Lambdas run directly inside your own AWS account with least-privilege permissions, write JSON into your own S3 bucket, and static HTML dashboards display it. No data ever leaves your AWS account.

The aim is shared infrastructure for small organizations: free to use, open to inspect and open to improve.

The code, including the Lambda scanners, is open source, and the public demo repository is generated from this codebase.

AWS Insights is an independent tool and is not provided or endorsed by AWS.

## Architecture
![Architecture Diagram](assets/AWS-Insights-Architecture-Diagram.png)
- **Region & Stack (`us-east-1`):** CloudFormation (`setup.yaml`) provisions the daily EventBridge schedules, Cost and Security Lambda functions, IAM roles, the dashboard S3 bucket (`aws-insights-dashboard-<ACCOUNT_ID>`), and—when enabled—the cost export S3 bucket (`aws-insights-export-<ACCOUNT_ID>`).
- **Lambda Artifacts Bucket (`aws-insights-artifacts-<ACCOUNT_ID>`):** Created ahead of stack deployment so CloudFormation can pull `cost-lambda.zip` and `security-lambda.zip` during function creation.
- **AWS Billing & Cost Management Data Exports (FOCUS 1.2):** Generates FOCUS 1.2 export files and writes them into `aws-insights-export-<ACCOUNT_ID>` (typically configured in the payer/management or standalone account).
- **EventBridge & Lambda Scanners:** Daily triggers invoke the Cost and Security Lambdas inside your AWS account using least-privilege permissions and `CONFIG_JSON`. The Cost Lambda reads FOCUS 1.2 files from `aws-insights-export-<ACCOUNT_ID>` and writes `data/cost/` JSON reports; the Security Lambda audits account posture and writes `data/security/` JSON reports.
- **Dashboard Bucket (`aws-insights-dashboard-<ACCOUNT_ID>`) & Optional CloudFront:** Holds static HTML dashboards (`index.html`, `cost-dashboard.html`, `security-dashboard.html`) alongside `data/cost/` and `data/security/` JSON outputs, optionally served over HTTPS via CloudFront.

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
│   ├── iam-policies/             policy templates and installer-policy.json
│   └── cloudformation/           setup.yaml and README.md
├── demo/                         series.html (demo only) and README for the demo repository
└── scripts/                      build_demo.py, package_lambdas.py, install and uninstall scripts (.ps1, .sh)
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


## Pillar summary files

Each enabled pillar writes `data/<pillar>/summary.json`. The overview page (`index.html`) shows a pillar as enabled only when this file exists, so the same page serves both demo and live deployments. A built pillar without a summary shows "Not enabled"; a pillar that is not built shows "Planned".

Every pillar writes its results as JSON in the same shape (`summary.json` plus its own data files), so a new check or pillar can be added without changing how the pages read the data. The fields of a security check are described in `security/README.md`.

The demo uses sample files generated by make_sample_data.py in the same format.

| Field | Meaning |
|---|---|
| `pillar`, `title` | Pillar id and display name |
| `organization`, `account_id` | Organization name and AWS account ID, shown under the page title on every page |
| `score` | 0 to 100, or `null` when it cannot be measured |
| `as_of` | Date of the data. In live use, data older than 14 days is flagged as stale |
| `source` | `demo` or `live` |
| `headline` | One line summary shown on the card |
| `metrics` | List of `label` and `value` pairs shown when the card is opened |
| `breakdown` | List of `label`, `value`, and optional `note` rows showing how the score is made up |
| `link` | Dashboard page to open |

## How scores work

Every score is out of 100 and rounded to a whole number. A pillar shows "No score" when there is not enough data to measure it.

The overall score on the overview page is the simple average of the enabled pillars that have a score. A pillar that is planned, not enabled, or has no score yet is not counted as zero. Status labels: 80 and above Good, 60 to 79 Fair, below 60 Needs attention.

| Pillar | How the score is made | Details |
|---|---|---|
| Security | Passed checks ÷ checks that apply × 100. Each of the 31 checks counts equally, whatever its severity. | [`security/README.md`](security/README.md#how-the-score-is-calculated) |
| Cost | The average of budget pace, idle waste and tag coverage, each scored 0 to 100. | [`cost/README.md`](cost/README.md#how-the-cost-score-is-calculated) |

Example: Security 60 and Cost 91 give an overall score of 76 (the average, 75.5, rounded to the nearest whole number), shown as Fair.

## Requirements

- An AWS account and permission to create CloudFormation stacks, IAM roles, Lambda functions and S3 buckets.
- AWS CLI v2, configured with `aws configure` (or SSO).
- Python 3.9 or later, with `pip` and internet access. `scripts/package_lambdas.py` downloads the latest `boto3` when it builds the cost package.
- Git, to clone this repository.

On Windows, use `python` (or `py`) in the commands below. On Linux and macOS, use `python3`.

## Permissions needed to deploy

The person who deploys by hand, or the temporary installer user created by the scripted install, needs permission to create the following in the target account (`us-east-1`):

- **CloudFormation:** create, update and delete stacks, with `CAPABILITY_NAMED_IAM`.
- **S3:** create buckets and set their policy, encryption, public access block and ownership controls. Read access to the bucket that holds the Lambda zips (`LambdaCodeBucket`), which must be in the same region as the stack.
- **IAM:** create roles and managed policies, attach policies, and pass the roles to Lambda (`iam:PassRole`).
- **Lambda:** create functions and add the permission that lets EventBridge invoke them.
- **EventBridge:** create the daily schedule rules and their targets.
- **CloudWatch Logs:** create and delete the Lambda log groups.
- **Only if you turn them on:** CloudFront (distribution and origin access control), and Billing and Cost Management Data Exports (`bcm-data-exports:CreateExport`) when `CreateCostExport=true`.

Before deploying:

1. For a first trial, an administrator in a test account is simplest. Otherwise, use the temporary installer user from the scripted install, which has only the permissions above (`shared/iam-policies/installer-policy.json`; see *Scripted install*).
2. For the cost pillar, deploy in the payer (management) account, because Data Exports are created there.
3. To open Billing and Cost Management as an IAM user or role, the root user must first turn on "IAM user and role access to Billing information" in the account settings.

The permissions the Lambdas use at run time are created by the stack. The security role uses `SecurityAudit`, `ViewOnlyAccess` and `budgets:ViewBudget`, and the cost role uses read access to the export bucket, `billing:GetCredits` and, if idle scan is on, read-only EC2, RDS and load balancer describe calls. Both write only to their own `data/` folder in the dashboard bucket.

## End-to-end deployment

CloudFormation provisions the dashboard bucket, optional cost export bucket, IAM execution roles, Lambda functions, and daily EventBridge schedules—but it does **not** create the Lambda artifact bucket or upload local files from disk. To deploy step by step, follow the order below. For a guided install, see Scripted install.

### 1. (Optional) Generate and validate demo files

If you are updating or publishing the standalone demo site:

```bash
python cost/tools/make_sample_data.py
python security/tools/make_sample_data.py
python scripts/build_demo.py --check
python scripts/build_demo.py --out ../aws-insights-demo
```

`build_demo.py` copies `index.html`, both dashboards, both `sample-data/` trees, `series.html`, and `demo/README.md`, and fails validation if any real 12-digit account ID, ARN, or email address is detected.

### 2. Package the Lambda functions

```bash
python scripts/package_lambdas.py
```

This creates `dist/cost-lambda.zip` and `dist/security-lambda.zip`. The security package contains only `lambda_function.py`. The cost package also bundles the latest `boto3`, because the Billing credits API is newer than the `boto3` included in the Lambda runtime. Keep `dist/` in `.gitignore`.

### 3. Create the Lambda artifact bucket and upload the zips

Create (or choose) an S3 bucket in the **same AWS region** where you will deploy the CloudFormation stack, and upload both zip archives **before** running CloudFormation (stack creation fails if the zip keys are missing):

```bash
aws s3 mb s3://aws-insights-artifacts-<ACCOUNT_ID> --region us-east-1
aws s3 cp dist/cost-lambda.zip s3://aws-insights-artifacts-<ACCOUNT_ID>/aws-insights/cost-lambda.zip
aws s3 cp dist/security-lambda.zip s3://aws-insights-artifacts-<ACCOUNT_ID>/aws-insights/security-lambda.zip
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
    DashboardBucketName=aws-insights-dashboard-<ACCOUNT_ID> \
    LambdaCodeBucket=aws-insights-artifacts-<ACCOUNT_ID> \
    LambdaCodeKeyPrefix=aws-insights \
    EnableSecurity=true \
    EnableCost=true \
    ExportBucketName=aws-insights-export-<ACCOUNT_ID> \
    CreateExportBucket=true \
    OrganizationName="My Org" \
    MonthlyBudget=1000 
```

If you prefer manual setup instead of CloudFormation, reference templates for the IAM execution and bucket policies are in `shared/iam-policies/` (`output-writer-policy.json`, `export-reader-policy.json`, `data-exports-bucket-policy.json`) alongside `SecurityAudit` and `job-function/ViewOnlyAccess`.

### 5. Upload dashboard HTML files and enable Data Exports

1. Upload `overview/index.html`, `cost/dashboard/cost-dashboard.html`, and `security/dashboard/security-dashboard.html` to the root of `DashboardBucketName`:
   ```bash
   aws s3 cp overview/index.html s3://aws-insights-dashboard-<ACCOUNT_ID>/index.html
   aws s3 cp cost/dashboard/cost-dashboard.html s3://aws-insights-dashboard-<ACCOUNT_ID>/cost-dashboard.html
   aws s3 cp security/dashboard/security-dashboard.html s3://aws-insights-dashboard-<ACCOUNT_ID>/security-dashboard.html
   ```
2. In the AWS Billing and Cost Management console (payer account), create a **FOCUS 1.2** Data Export pointing to `ExportBucketName` and `ExportPrefix` (see `cost/README.md`). Alternatively, set CreateCostExport=true in step 4 and the stack creates the export.

## Scripted install

The install and uninstall scripts are an alternative to deploying `shared/cloudformation/setup.yaml` by hand. They ask a few questions, show a summary, and wait for confirmation before creating or deleting anything. A one-click Launch Stack option is a pending addition (see Roadmap).

The first release supports `us-east-1` only.

### Before you start

- AWS CLI v2, signed in to the account where AWS Insights will run
- Python 3.9 or later (`python` on Windows, `python3` elsewhere)
- A copy of this repository

### Install

Run the command from the repository root.

Windows PowerShell:

```powershell
powershell -ExecutionPolicy Bypass -File scripts\install.ps1
```

Bash (macOS, Linux, CloudShell, Git Bash):

```bash
bash scripts/install.sh
```

The script asks for:

| Question | Default |
|---|---|
| Organization name | My Organization |
| Monthly AWS budget in US dollars | 0 (no budget) |
| Enable the security scan | Yes |
| Enable the cost dashboard | Yes |
| Create the daily cost Data Export (payer account only) | Yes |
| Include idle-resource checks | No |
| How to view the dashboards | CloudFront |
| Use a temporary installer user | Yes |
| Bucket naming | Account ID suffix |

It then creates the artifacts bucket, packages and uploads the Lambda functions, deploys the stack, uploads the dashboard pages, and prints how to open them.

### Viewing the dashboards

| Option | Result |
|---|---|
| CloudFront (recommended) | HTTPS address. The bucket stays private. Allow 10 to 15 minutes for the first start. |
| S3 static website | The dashboard bucket becomes publicly readable over HTTP. Anyone with the address can read all dashboard data, including security findings, the account ID and cost data. The script shows this warning and asks for typed confirmation. |
| None | Nothing is created for viewing. The script prints the bucket name. |

Anyone who has a CloudFront address can open the dashboards. Share it only with people who should see the data.

### Temporary installer user

By default the script creates an IAM user named `aws-insights-installer` with the minimum permissions in `shared/iam-policies/installer-policy.json`, runs the install as that user, and deletes the user, its access key and its policy when it finishes or fails. The account signing in must be allowed to create IAM users and policies. If it is not, the script offers to continue with the current login.

The policy covers resources named with `aws-insights-` in the bucket name. If you use other bucket names or role names, answer No to the temporary user, or edit the policy first.

### Bucket naming

| Option | Names |
|---|---|
| Account ID suffix (default) | `aws-insights-dashboard-<ACCOUNT_ID>`, `aws-insights-export-<ACCOUNT_ID>`, `aws-insights-artifacts-<ACCOUNT_ID>` |
| Organization prefix | `<org>-aws-insights-dashboard`, `<org>-aws-insights-export`, `<org>-aws-insights-artifacts` |

The script checks each name before it starts. With an organization prefix, it offers to add the account ID if a name is taken.

### Uninstall

Windows PowerShell:

```powershell
powershell -ExecutionPolicy Bypass -File scripts\uninstall.ps1
```

Bash:

```bash
bash scripts/uninstall.sh
```

The script deletes the stack, then removes only what you confirm:

- The dashboard and export buckets hold your data and are kept by default. Deleting one requires a yes and typing the bucket name.
- The artifacts bucket (Lambda code only) is deleted by default.
- The Lambda log groups are deleted by default.
- A Data Export created manually in Billing and Cost Management is not removed.

### Files

| File | Purpose |
|---|---|
| `scripts/install.ps1`, `scripts/install.sh` | Guided install |
| `scripts/uninstall.ps1`, `scripts/uninstall.sh` | Guided uninstall |
| `shared/iam-policies/installer-policy.json` | Permissions for the temporary installer user |

## Configuration

Deployment settings (account IDs, bucket names, budgets, tag keys) are not stored in this repository. Each Lambda reads them from its `CONFIG_JSON` environment variable (built by CloudFormation from OrganizationName and MonthlyBudget, or from a local config.json during testing). Keep a private backup of each configuration outside Git; local `config.json` files are ignored by `.gitignore`.

## Release routine

1. Change code or a dashboard in this repository and test it with the sample data.
2. Regenerate sample data if the data format changed (`cost/tools/make_sample_data.py`, `security/tools/make_sample_data.py`).
3. Tag a release, for example `v1.2`.
4. Run `scripts/build_demo.py`, review `git status` in the demo repository, then commit and push.
5. Package the Lambdas with `python scripts/package_lambdas.py`, upload the updated zips to `LambdaCodeBucket`, and redeploy/update the CloudFormation stack.
6. Upload updated dashboard HTML files (`index.html`, `cost-dashboard.html`, `security-dashboard.html`) to `DashboardBucketName`.

## Testing

Single-account test procedures are in `docs/`: `SOP-COST-001-single-account-test.md` and `SOP-SEC-001-single-account-test.md`. Each module README describes setup, permissions, configuration, and output formats.

## Roadmap

Planned, in no fixed order:

- One-click install through a Launch Stack button, with the scripted install as the second route. The first release supports `us-east-1` only.
- Tested guided install and uninstall scripts, with durations recorded from real-account runs.
- Reliability pillar, followed by Operational Excellence, Performance Efficiency and Sustainability, where practical, verifiable checks exist.
- Check definitions (title, severity, framework tags, fix steps and cost label) moved out of the Lambda into a shared file that contributors can edit. The Lambda continues to run every check and write `summary.json`.
- Tag keys as a stack parameter, so tag coverage can be configured at deployment.
- Security regions as a stack parameter (default: all enabled regions), with the scanned regions shown on the dashboard.
- Lower memory use for large accounts: write every finding to a file during the scan, keep only counts and the first 25 examples per check in memory, and save the complete list as a downloadable file beside each scan.
- Graceful stop for long security scans, so partial results are still written.
- Cost page: use one wording for very small forecasts and fix the whole-dollar "trending over pace" panel.
- Verification of the CIS, HIPAA and SOC 2 mappings against current framework wording.
- A custom least-privilege policy to replace the AWS-managed `SecurityAudit` policy.
- Options for reusing existing buckets when reinstalling.
- Multi-account scanning.
- An AWS Budgets fallback for accounts without a Data Export.

## Contributing, security and license

Contributions are welcome. See `CONTRIBUTING.md`, `CODE_OF_CONDUCT.md` and `SECURITY.md`. The project is released under the Apache 2.0 license (see `LICENSE`).

AWS Insights is an independent tool and is not provided or endorsed by AWS.