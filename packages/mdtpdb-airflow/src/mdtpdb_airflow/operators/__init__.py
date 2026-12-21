"""MDTPDB Airflow operators."""

from mdtpdb_airflow.operators.mdtpdb import MdtpdbFlightLoadOperator

__all__ = ["MdtpdbFlightLoadOperator"]
