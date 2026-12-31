"""
Rebuild the empty catalog template (`config/catalog_template.duckdb`).

Run after changing the metadata model: the server copies the template when
the configured catalog file does not exist yet.

    python testing/build_catalog_template.py [path]
"""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from mdtpdb.catalog.persistence.template import create_template  # noqa: E402


def main(argv: list[str]) -> int:
    target = Path(argv[1]) if len(argv) > 1 else ROOT / "config" / "catalog_template.duckdb"

    path = create_template(target)
    print(f"catalog template created: {path} ({path.stat().st_size} bytes)")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
