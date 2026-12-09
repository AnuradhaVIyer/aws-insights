# Contributing

Thank you for helping small organizations get affordable security and cost checks.

## Ways to help
- Report a bug or a wrong finding by opening an issue with the check name and what you expected.
- Suggest or add a check. Each check should be verifiable from read-only AWS API data and should name the framework control it maps to.
- Improve documentation, especially setup guides and translations.

## Before you open a pull request
1. Test with the sample data: run `python3 cost/tools/make_sample_data.py`, `python3 security/tools/make_sample_data.py` and `python3 scripts/build_demo.py --check`.
2. Keep each pull request to one change.
3. Do not include real account IDs, ARNs, email addresses, bucket names or keys. The demo check fails if it finds them.
4. Describe what changed and how you tested it.

## Security issues
Please do not open a public issue for a vulnerability. See `SECURITY.md`.

## Conduct
By taking part you agree to follow `CODE_OF_CONDUCT.md`.