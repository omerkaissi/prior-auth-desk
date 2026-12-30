"""Build the Lambda package: `build/lambda.zip`.

The package is pure Python and uses only the standard library plus the boto3
that the Lambda Python runtime already provides, so the same zip runs on any
architecture. Timestamps are fixed, so the same source gives the same digest.

Only the backend modules and the checklists are included. The web page, the
FastAPI server, the local adapters and this operator tooling stay on the laptop.
"""

import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = ROOT / "referral_desk"
TARGET = ROOT / "build" / "lambda.zip"
MODULES = (
    "__init__.py", "orders.py", "offices.py", "policies.py", "extraction.py",
    "checks.py", "store.py", "service.py", "aws_settings.py", "lambda_handler.py",
)
FIXED_TIME = (2026, 1, 1, 0, 0, 0)


def package_files():
    return [PACKAGE / name for name in MODULES] + sorted((PACKAGE / "policy_data").glob("*.json"))


def build(target=TARGET):
    """Write the package and return its bytes."""
    target = Path(target)
    target.parent.mkdir(exist_ok=True)
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as archive:
        # Use the same entry point that CloudFormation supplies for inline Python.
        entry = zipfile.ZipInfo("index.py", FIXED_TIME)
        entry.external_attr = 0o644 << 16
        archive.writestr(entry, b"from referral_desk.lambda_handler import handler\n")
        for path in package_files():
            info = zipfile.ZipInfo(str(path.relative_to(ROOT)), FIXED_TIME)
            info.external_attr = 0o644 << 16
            info.compress_type = zipfile.ZIP_DEFLATED
            archive.writestr(info, path.read_bytes())
    return target.read_bytes()
