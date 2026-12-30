"""Build `build/lambda.zip` and print its SHA-256. Offline; uploads nothing.

The packaging itself lives in `ops/package.py`, which the deployment uses too.
"""

import hashlib
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from ops.package import TARGET, build  # noqa: E402


def main():
    data = build()
    digest = hashlib.sha256(data).hexdigest()
    with zipfile.ZipFile(TARGET) as archive:
        count = len(archive.namelist())
    print(f"{TARGET.relative_to(ROOT)}  {count} files  {len(data)} bytes  sha256={digest}")


if __name__ == "__main__":
    main()
