#!/usr/bin/env python3
# scripts/package_lambdas.py
"""Packages each Lambda into dist/<product>-lambda.zip. The security zip contains only
lambda_function.py. The cost zip also bundles the latest boto3, because the Billing
GetCredits call is newer than the boto3 included in the Lambda runtime.
Configuration is supplied separately through the CONFIG_JSON environment variable."""
import re
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DIST = ROOT / "dist"
BUNDLE_BOTO3 = {"cost"}


def install_boto3(target):
    subprocess.run(
        [sys.executable, "-m", "pip", "install", "--quiet", "--upgrade", "--target", str(target), "boto3"],
        check=True,
    )
    text = (target / "boto3" / "__init__.py").read_text(encoding="utf-8")
    match = re.search(r"""__version__\s*=\s*["']([^"']+)["']""", text)
    return match.group(1) if match else "unknown"


def add_tree(zf, folder):
    for path in sorted(folder.rglob("*")):
        rel = path.relative_to(folder)
        if path.is_dir() or "__pycache__" in rel.parts or path.suffix == ".pyc" or rel.parts[0] == "bin":
            continue
        zf.write(path, rel.as_posix())


def build(product):
    target = DIST / f"{product}-lambda.zip"
    source = ROOT / product / "lambda" / "lambda_function.py"
    note = ""
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.write(source, "lambda_function.py")
        if product in BUNDLE_BOTO3:
            with tempfile.TemporaryDirectory() as tmp:
                version = install_boto3(Path(tmp))
                add_tree(zf, Path(tmp))
            note = f"  (boto3 {version} bundled)"
    print(f"{target.relative_to(ROOT)}  {target.stat().st_size / 1_000_000:.2f} MB{note}")


def main():
    DIST.mkdir(exist_ok=True)
    for product in ("cost", "security"):
        build(product)


if __name__ == "__main__":
    main()