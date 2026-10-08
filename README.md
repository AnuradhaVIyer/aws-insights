# AWS Insights

Well-Architected review dashboards for an AWS account, organised around the six pillars of the AWS Well-Architected Framework. Cost Optimization and Security are built. Reliability, Operational Excellence, Performance Efficiency, and Sustainability are planned. A scheduled Lambda in the provider account reads customer data, writes JSON into the customer's own S3 bucket, and static dashboards display it. No customer data is stored in the provider account.

This is the private product repository. The public demo is generated from it (see Demo build).

## Layout

```
aws-insights/
├── README.md
├── docs/                         SOPs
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
│   ├── iam-policies/             trust, output, export, and execution policy templates
│   └── cloudformation/           customer-setup.yaml (bucket and roles for the customer)
├── demo/                         landing page and README for the demo repository
└── scripts/                      build_demo.py, package_lambdas.py
```

## Customer bucket layout

```
customer-dashboard-bucket/
├── cost-dashboard.html
├── security-dashboard.html
└── data/
    ├── cost/        manifest.json, cost-data-YYYY-MM.json, resource-splits.json, idle-resources.json
    └── security/    security-manifest.json, security-YYYY-MM-DD.json
```

The demo repository uses the same layout, so the dashboards are identical in demo and live use.

Each pillar is one product with its own Lambda and dashboard, following the same folder layout, JSON conventions, and theme. Both existing products cover a single AWS account per customer. The security scan reads one account through one read-only role. Multi-account support is out of scope for this version.

## What customers receive

The dashboard HTML for the products they buy, the CloudFormation template `shared/cloudformation/customer-setup.yaml` (or the equivalent manual steps in each product README), and the setup note. They never receive the Lambda code or repository access.

## Customer configuration

Customer settings (account IDs, role ARNs, bucket names, external IDs) are not stored in this repository. Each Lambda reads them from the `CONFIG_JSON` environment variable. Keep a private backup of each configuration outside Git. Local files named `config.json` are ignored by `.gitignore`.

## Demo build

The demo repository is a generated copy. Never edit it directly.

```
python scripts/build_demo.py --check                    validate only
python scripts/build_demo.py --out ../aws-insights-demo   build into the demo repository folder
```

The script copies both dashboards, both sample-data sets, the landing page, and the README every time, then prints `git status` for the demo repository so only real changes are visible. Validation stops the build if the sample data is not marked `demo`, if a month file is missing, or if a file contains a 12-digit account ID (other than the sample IDs), an ARN, or an email address.

## Release routine

1. Change code or a dashboard in this repository and test it with the sample data.
2. Regenerate sample data if the data format changed (`cost/tools/make_sample_data.py`, `security/tools/make_sample_data.py`).
3. Tag a release, for example `v1.2`.
4. Run `scripts/build_demo.py`, review `git status` in the demo repository, then commit and push.
5. Package the Lambdas with `python scripts/package_lambdas.py` and deploy.
6. Send the tagged dashboard HTML to customers who need an update.

## Testing

Single-account test procedures are in `docs/`: `SOP-COST-001-single-account-test.md` and `SOP-SEC-001-single-account-test.md`. Each product README describes setup, permissions, configuration, and output formats.
