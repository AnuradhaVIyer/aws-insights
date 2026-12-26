# Roadmap

Planned, in no fixed order:

- One-click install through a Launch Stack button, with the scripted install as the second route. The first release supports `us-east-1` only.
- Tested guided install and uninstall scripts, with durations recorded from real-account runs.
- Reliability pillar, followed by Operational Excellence, Performance Efficiency and Sustainability, where practical, verifiable checks exist.
- Check definitions (title, severity, framework tags, fix steps and cost label) moved out of the Lambda into a shared file that contributors can edit. The Lambda continues to run every check and write `summary.json`.
- Tag keys as a stack parameter, so tag coverage can be configured at deployment.
- Security regions as a stack parameter (default: all enabled regions), with the scanned regions shown on the dashboard.
- Lower memory use for large accounts: write resource lists to a file during the scan, keep only counts and a few examples per check in memory, and save the complete list beside each scan.
- Graceful stop for long security scans, so partial results are still written.
- Cost page: use one wording for very small forecasts and fix the whole-dollar "trending over pace" panel.
- Verification of the CIS, HIPAA and SOC 2 mappings against current framework wording.
- A custom least-privilege policy to replace the AWS-managed `SecurityAudit` policy.
- Options for reusing existing buckets when reinstalling.
- Multi-account scanning.
- An AWS Budgets fallback for accounts without a Data Export.
- Configurable minimum spend for the cost score (pending community feedback).
- Long-term data retention: fixed history and score trends kept permanently (every scan for two years, then one point per month), with detailed scan and cost files moved to S3 archive storage after two years.