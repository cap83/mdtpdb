# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""Convenience methods for the typed MDTP Flight API."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Iterable

import pyarrow as pa
from pyarrow import flight

from . import MdtpFlight_pb2 as api
from .typed_protocol import COMMAND_ACTION, pack_message, unpack_result

if TYPE_CHECKING:
    from .flight_client import MdtpFlightClient


class TypedFlightApi:
    """Typed MDTP Flight commands attached to ``MdtpFlightClient.typed``."""

    def __init__(self, client: MdtpFlightClient) -> None:
        self._client = client

    # -- wire primitives ---------------------------------------------------

    def read(self, request) -> pa.Table:
        """Execute a typed read request and return its Arrow table."""

        info = self._client.client.get_flight_info(
            flight.FlightDescriptor.for_command(pack_message(request))
        )
        return self._client.client.do_get(
            info.endpoints[0].ticket
        ).read_all()

    def command(self, request) -> api.CommandResult:
        """Execute a typed mutation and return its typed command result."""

        action = flight.Action(COMMAND_ACTION, pack_message(request))
        raw = next(self._client.client.do_action(action)).body.to_pybytes()
        return unpack_result(raw, api.CommandResult)

    @staticmethod
    def _first_row(table: pa.Table) -> dict[str, Any]:
        rows = table.to_pylist()
        if not rows:
            raise RuntimeError("typed MDTP Flight command returned no rows")
        return rows[0]

    @staticmethod
    def _detail(result: api.CommandResult, message_type: type):
        detail = message_type()
        if not result.detail.Unpack(detail):
            raise RuntimeError(
                f"typed command did not return {message_type.DESCRIPTOR.name}"
            )
        return detail

    @staticmethod
    def _resource_state(values: dict[str, Any]) -> dict[str, Any]:
        state = dict(values)
        for key in ("requested_memory_bytes", "requested_threads"):
            if not state.get(key):
                state[key] = None
        return state

    # -- read commands -----------------------------------------------------

    def get_server_info(self) -> dict[str, Any]:
        return self._first_row(self.read(api.GetServerInfoRequest()))

    def list_system_views(self) -> pa.Table:
        return self.read(api.ListSystemViewsRequest())

    def list_users(self) -> pa.Table:
        return self.read(api.ListUsersRequest())

    def get_user(self, name: str) -> dict[str, Any]:
        return self._first_row(
            self.read(api.GetUserRequest(name=name))
        )

    def list_roles(self) -> pa.Table:
        return self.read(api.ListRolesRequest())

    def get_role(self, name: str) -> dict[str, Any]:
        return self._first_row(
            self.read(api.GetRoleRequest(name=name))
        )

    def get_settings(self, prefix: str = "") -> pa.Table:
        return self.read(api.GetSettingsRequest(prefix=prefix))

    def get_session_resources(self) -> dict[str, Any]:
        return self._resource_state(
            self._first_row(
                self.read(api.GetSessionResourcesRequest())
            )
        )

    def get_compatibility_info(self) -> pa.Table:
        return self.read(api.GetCompatibilityInfoRequest())

    # -- internal node-level table-file API --------------------------------

    def node_list_table_files(
        self,
        table: str,
        *,
        database: str = "",
        schema: str = "",
        partition: str = "",
    ) -> pa.Table:
        return self.read(
            api.NodeListTableFilesRequest(
                database=database,
                schema=schema,
                table=table,
                partition=partition,
            )
        )

    def node_get_table_stats(
        self,
        table: str,
        *,
        database: str = "",
        schema: str = "",
        file: str = "",
        columns: Iterable[str] = (),
        sample_rows: int | None = None,
        top_k: int | None = None,
    ) -> pa.Table:
        request = api.NodeGetTableStatsRequest(
            database=database,
            schema=schema,
            table=table,
            file=file,
            columns=list(columns),
        )
        if sample_rows is not None:
            request.sample_rows = int(sample_rows)
        if top_k is not None:
            request.top_k = int(top_k)
        return self.read(request)

    def node_export_table_file(
        self,
        table: str,
        file: str,
        *,
        database: str = "",
        schema: str = "",
    ) -> pa.Table:
        return self.read(
            api.NodeExportTableFileRequest(
                database=database,
                schema=schema,
                table=table,
                file=file,
            )
        )

    def node_import_table_file(
        self,
        data: pa.Table,
        table: str,
        *,
        database: str = "",
        schema: str = "",
        mode: str = "append",
        request_id: str = "",
    ) -> dict[str, Any]:
        request = api.NodeImportTableFileRequest(
            database=database,
            schema=schema,
            table=table,
            mode=mode,
            request_id=request_id,
        )
        writer, reader = self._client.client.do_put(
            flight.FlightDescriptor.for_command(pack_message(request)),
            data.schema,
        )
        try:
            writer.write_table(data)
            writer.done_writing()
            metadata = reader.read()
        finally:
            writer.close()
        raw = metadata.to_pybytes() if metadata is not None else b""
        result = unpack_result(raw, api.CommandResult)
        detail = self._detail(result, api.NodeImportTableFileResult)
        return {
            "database": detail.database,
            "schema": detail.schema,
            "table": detail.table,
            "file": detail.file,
            "rows": detail.rows,
            "bytes": detail.bytes,
        }

    # -- mutations ---------------------------------------------------------

    def set_session_resources(
        self,
        *,
        memory_limit_bytes: int | None = None,
        threads: int | None = None,
        reset_memory: bool = False,
        reset_threads: bool = False,
    ) -> dict[str, Any]:
        request = api.SetSessionResourcesRequest(
            reset_memory=bool(reset_memory),
            reset_threads=bool(reset_threads),
        )
        if memory_limit_bytes is not None:
            request.memory_limit_bytes = int(memory_limit_bytes)
        if threads is not None:
            request.threads = int(threads)
        result = self.command(request)
        detail = self._detail(result, api.SetSessionResourcesResult)
        return self._resource_state(
            {
                "memory_limit_bytes": detail.resources.memory_limit_bytes,
                "threads": detail.resources.threads,
                "resource_mode": detail.resources.resource_mode,
                "requested_memory_bytes": (
                    detail.resources.requested_memory_bytes
                ),
                "requested_threads": detail.resources.requested_threads,
            }
        )

    def create_user(
        self,
        name: str,
        password: str,
        superuser: bool = False,
    ) -> api.CommandResult:
        return self.command(
            api.CreateUserRequest(
                name=name,
                password=password,
                superuser=bool(superuser),
            )
        )

    def drop_user(
        self,
        name: str,
        *,
        if_exists: bool = False,
    ) -> api.CommandResult:
        return self.command(
            api.DropUserRequest(name=name, if_exists=bool(if_exists))
        )

    def set_password(
        self,
        name: str,
        password: str,
    ) -> api.CommandResult:
        return self.command(
            api.SetPasswordRequest(name=name, password=password)
        )

    def create_role(self, name: str) -> api.CommandResult:
        return self.command(api.CreateRoleRequest(name=name))

    def drop_role(
        self,
        name: str,
        *,
        if_exists: bool = False,
    ) -> api.CommandResult:
        return self.command(
            api.DropRoleRequest(name=name, if_exists=bool(if_exists))
        )

    def grant_role(self, role: str, user: str) -> api.CommandResult:
        return self.command(
            api.GrantRoleRequest(role=role, user=user)
        )

    def revoke_role(self, role: str, user: str) -> api.CommandResult:
        return self.command(
            api.RevokeRoleRequest(role=role, user=user)
        )

    def alter_default_privileges(
        self,
        *,
        owner: str = "",
        schemas: Iterable[str] = (),
        privileges: Iterable[str] = (),
        object_kind: str = "table",
        grantees: Iterable[str] = (),
        revoke: bool = False,
        grantable: bool = False,
    ) -> api.CommandResult:
        return self.command(
            api.AlterDefaultPrivilegesRequest(
                owner=owner,
                schemas=list(schemas),
                privileges=list(privileges),
                object_kind=object_kind,
                grantees=list(grantees),
                revoke=bool(revoke),
                grantable=bool(grantable),
            )
        )

    def backup_metadata(self, path: str) -> dict[str, Any]:
        result = self.command(api.BackupMetadataRequest(path=str(path)))
        detail = self._detail(result, api.BackupMetadataResult)
        return {
            "path": detail.path,
            "size_bytes": detail.size_bytes,
            "source_database": detail.source_database,
            "snapshot_version": detail.snapshot_version,
        }

    def import_duckdb(
        self,
        path: str,
        name: str = "",
    ) -> dict[str, Any]:
        result = self.command(
            api.ImportDuckDBRequest(path=str(path), name=name)
        )
        detail = self._detail(result, api.ImportDuckDBResult)
        return {
            "database": detail.database,
            "schemas": detail.schemas,
            "tables": detail.tables,
            "rows": detail.rows,
            "views_skipped": detail.views_skipped,
            "location": detail.location,
        }

    def reset_dml_wal(self) -> dict[str, Any]:
        result = self.command(api.ResetDmlWalRequest())
        detail = self._detail(result, api.ResetDmlWalResult)
        return {
            "status": detail.status,
            "archived_path": detail.archived_path or None,
            "canceled_jobs": detail.canceled_jobs,
        }

    def cancel_query(
        self,
        session_id: str = "",
    ) -> api.CommandResult:
        return self.command(
            api.CancelQueryRequest(session_id=session_id)
        )

    def kill_session(
        self,
        session_id: str = "",
    ) -> api.CommandResult:
        return self.command(
            api.KillSessionRequest(session_id=session_id)
        )

    def compact(
        self,
        *,
        database: str = "",
        schema: str = "",
        table: str = "",
        force: bool = True,
    ) -> api.CommandResult:
        return self.command(
            api.CompactRequest(
                database=database,
                schema=schema,
                table=table,
                force=bool(force),
            )
        )
