# Roadmap

Planned features, in no fixed order.

## Installation

- One-click install using a "Launch Stack" button. The install script stays as a second option. The first release works only in the `us-east-1` region.
- Test the install and uninstall scripts on real AWS accounts and note how long they take.
- Allow existing S3 buckets to be used again when reinstalling.

## New areas to check

- Add Reliability checks, followed by Operational Excellence, Performance Efficiency and Sustainability, where something can be checked reliably.

## Security

- Let users choose which AWS regions to scan (default: all enabled regions), and show them on the dashboard.
- Handle large accounts: use less memory while scanning and save the full list of affected resources to a file.
- If a scan is running out of time, save the results collected so far.
- Confirm that the CIS, HIPAA and SOC 2 labels on each check match the current standards.
- Give the scanner only the AWS permissions it needs, in place of the broader AWS `SecurityAudit` policy.
- Scan several AWS accounts together.

## Cost

- Let users choose, during installation, which resource tags are required.
- Show very small forecast amounts in the same way everywhere.
- Fix the "trending over pace" panel, which shows whole dollars only.
- Use AWS Budgets data for accounts that have no billing export.
- Let users set the minimum spend needed for a cost score (waiting for user feedback).

## Data storage

- Keep the fixed history and score trends permanently. Trends show every scan for two years, then one point per month.
- After two years, move detailed scan and cost files to lower-cost S3 archive storage.

## For contributors

- Move the check details (name, severity, standards, fix steps and cost note) into a separate file, so they can be edited without changing the scanner code.