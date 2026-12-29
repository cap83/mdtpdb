"""Restore a full MDTPDB backup on another server or data layout.

The script reads the restore manifest written by `MdtpServer.begin_backup`,
copies snapshot folders to the destinations, and rewrites database/table
locations in a copy of the metadata backup. Run it while the target server is
stopped.

Example:

    python tools/restore_backup.py \
        --manifest /backup/metadata.duckdb.restore.json \
        --destination /old/data/main=/new/data/main \
        --metadata-out /new/data/system.db

The old paths must match the snapshot `source` values in the manifest. If the
snapshot folders were copied elsewhere before running this script, map their
old manifest paths with `--snapshot-from OLD_SNAPSHOT=LOCAL_SNAPSHOT`.
"""

from __future__ import annotations

import argparse
import json
import sys

from mdtpdb.restore_backup import (
    RestoreError,
    parse_path_mappings,
    restore_backup,
)


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--manifest", required=True)
    parser.add_argument("--metadata-backup")
    parser.add_argument("--metadata-out", required=True)
    parser.add_argument(
        "--destination",
        action="append",
        default=[],
        metavar="OLD=NEW",
        help="Old snapshot source root -> new data path.",
    )
    parser.add_argument(
        "--snapshot-from",
        action="append",
        default=[],
        metavar="OLD_SNAPSHOT=LOCAL_SNAPSHOT",
        help="Relocate a snapshot folder before copying it.",
    )
    parser.add_argument(
        "--no-copy",
        action="store_true",
        help="Only rewrite metadata; data must already be copied.",
    )
    args = parser.parse_args()

    try:
        result = restore_backup(
            args.manifest,
            parse_path_mappings(args.destination),
            args.metadata_out,
            copy_snapshots=not args.no_copy,
            snapshot_sources=parse_path_mappings(args.snapshot_from),
            metadata_backup=args.metadata_backup,
        )
    except (RestoreError, OSError, ValueError) as exc:
        print(f"restore failed: {exc}", file=sys.stderr)
        return 1

    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
