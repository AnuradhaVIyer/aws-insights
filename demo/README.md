# AWS Insights demo

Sample-data demo of dashboards organised around the six pillars of the AWS Well-Architected Framework.

| Page | Shows |
|---|---|
| `index.html` | Overview: overall score and one card per pillar |
| `series.html` | Companion page for the 12-week security series |

| Pillar | Status | Page |
|---|---|---|
| Security | Available | `security-dashboard.html` |
| Cost Optimization | Available | `cost-dashboard.html` |
| Reliability | Planned | |
| Operational Excellence | Planned | |
| Performance Efficiency | Planned | |
| Sustainability | Planned | |

All data in `data/` is synthetic.

## View

Serve the folder over HTTP, then open `index.html`:

```
python -m http.server 8000
```

The pages cannot load their data when opened directly from disk. The repository can also be published with GitHub Pages (Settings, then Pages, then deploy from the main branch).

## Source

This demo is generated from the open-source repository https://github.com/AnuradhaVIyer/aws-insights by `scripts/build_demo.py`. Do not edit files here; changes are overwritten by the next build. The release shown is recorded in `DEMO_VERSION.txt`.

Pillar names follow the AWS Well-Architected Framework. AWS Insights is an independent tool and is not provided or endorsed by AWS.

## License

Released under the Apache 2.0 licence
