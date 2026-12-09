#!/usr/bin/env python3
"""Packages each Lambda into dist/<product>-lambda.zip. Only lambda_function.py is included;
configuration is supplied separately through the CONFIG_JSON environment variable."""
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DIST = ROOT / "dist"


def main():
    DIST.mkdir(exist_ok=True)
    for product in ("cost", "security"):
        target = DIST / f"{product}-lambda.zip"
        with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as zf:
            zf.write(ROOT / product / "lambda" / "lambda_function.py", "lambda_function.py")
        print(f"{target.relative_to(ROOT)}  {target.stat().st_size} bytes")


if __name__ == "__main__":
    main()
