"""Airflow provider metadata for MDTPDB."""

from __future__ import annotations

from typing import Any


def get_provider_info() -> dict[str, Any]:
    return {
        "package-name": "mdtpdb-airflow",
        "name": "MDTPDB",
        "description": (
            "Apache Airflow integration for MDTPDB: load Arrow data through "
            "the MDTPDB Arrow Flight API."
        ),
        "integrations": [
            {
                "integration-name": "MDTPDB",
                "external-doc-url": "https://github.com/cap83/mdtpdb",
                "tags": ["database"],
            }
        ],
        "operators": [
            {
                "integration-name": "MDTPDB",
                "python-modules": ["mdtpdb_airflow.operators.mdtpdb"],
            }
        ],
        "hooks": [
            {
                "integration-name": "MDTPDB",
                "python-modules": ["mdtpdb_airflow.hooks.mdtpdb"],
            }
        ],
        "connection-types": [
            {
                "hook-class-name": (
                    "mdtpdb_airflow.hooks.mdtpdb.MdtpdbFlightHook"
                ),
                "hook-name": "MDTPDB Flight",
                "connection-type": "mdtpdb",
            }
        ],
    }
