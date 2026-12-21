"""Example Airflow DAG: load a local CSV into MDTPDB over Arrow Flight."""

from __future__ import annotations

import os
from datetime import datetime

from airflow.sdk import DAG

from mdtpdb_airflow.operators.mdtpdb import MdtpdbFlightLoadOperator

SOURCE_PATH = os.environ.get(
    "MDTPDB_AIRFLOW_SOURCE_PATH",
    "/home/anton/airflow-data/orders.csv",
)

with DAG(
    dag_id="mdtpdb_flight_load",
    description="Load orders into MDTPDB through the Arrow Flight API",
    schedule=None,
    start_date=datetime(2026, 1, 1),
    catchup=False,
    tags=["mdtpdb", "flight"],
) as dag:
    MdtpdbFlightLoadOperator(
        task_id="load_orders",
        mdtpdb_conn_id="mdtpdb_default",
        source_path=SOURCE_PATH,
        source_format="csv",
        table="orders",
        database="airflow_demo",
        schema="public",
        mode="overwrite",
        compression="lz4",
    )
