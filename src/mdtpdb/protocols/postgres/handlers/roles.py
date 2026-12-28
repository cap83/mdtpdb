# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""PostgreSQL role/user command parsing and handlers."""

from __future__ import annotations

import pyarrow as pa

from mdtpdb.catalog.api.errors import CatalogError
from mdtpdb.protocols.postgres.text import empty_reader
from mdtpdb.sql.admin import parse_role_command, parse_user_command
from mdtpdb.sql.rewrite import RewriteError


def _role_command(sql: str, *, text: str | None = None) -> dict | None:
    return parse_role_command(sql, text=text)


def _user_command(sql: str, *, text: str | None = None) -> dict | None:
    return parse_user_command(sql, text=text)


class RoleCommandMixin:
    """Connection mixin for role/user commands."""

    def _handle_role_command(self, command: dict, callback) -> None:
        try:
            result = self._admin_sql.execute_role(command, user=self.user)
            if command["kind"] == "create":
                table = pa.table(
                    {
                        "command": ["CREATE ROLE"],
                        "role": [result["role"]],
                        "user": [None],
                        "result": ["created"],
                    }
                )
            elif command["kind"] == "drop":
                table = pa.table(
                    {
                        "command": ["DROP ROLE"],
                        "role": [result["role"]],
                        "user": [None],
                        "result": [
                            "dropped" if result["dropped"] else "not_found"
                        ],
                    }
                )
            elif command["kind"] == "grant":
                table = pa.table(
                    {
                        "command": ["GRANT ROLE"],
                        "role": [result["role"]],
                        "user": [result["user"]],
                        "result": ["granted"],
                    }
                )
            else:
                table = pa.table(
                    {
                        "command": ["REVOKE ROLE"],
                        "role": [result["role"]],
                        "user": [result["user"]],
                        "result": [
                            "revoked" if result["revoked"] else "not_member"
                        ],
                    }
                )
        except CatalogError as exc:
            self.server.record_error()
            message = str(exc)
            if "permission denied" in message.lower():
                code = "42501"
            elif "already exists" in message.lower():
                code = "42710"
            elif "does not exist" in message.lower():
                code = "42704"
            else:
                code = "XX000"
            callback(("ERROR", code, message), is_error=True)
            return
        except Exception as exc:
            self.server.record_error()
            callback(("ERROR", "XX000", str(exc)), is_error=True)
            return

        self.send_reader(self._arrow_reader(table), callback)

    def _handle_user_command(self, command: dict, callback) -> None:
        try:
            self._admin_sql.execute_user(command, user=self.user)
            if command["kind"] == "alter":
                target = command["name"]
                if target.lower() in ("current_user", "self"):
                    target = self.user or ""
                if target.lower() == (self.user or "").lower():
                    # The connection may not have opened a Flight session yet
                    # (first-login password change); use the new password next.
                    self.password = command["password"]
        except LookupError as exc:
            self.server.record_error()
            callback(("ERROR", "42704", str(exc)), is_error=True)
            return
        except CatalogError as exc:
            self.server.record_error()
            message = str(exc)
            lowered = message.lower()
            if "permission denied" in lowered:
                code = "42501"
            elif "does not exist" in lowered or "not found" in lowered:
                code = "42704"
            elif "owns objects" in lowered:
                code = "2BP01"
            elif "current user" in lowered:
                code = "55006"
            else:
                code = "XX000"
            callback(("ERROR", code, message), is_error=True)
            return
        except RewriteError as exc:
            self.server.record_error()
            callback(("ERROR", exc.code, str(exc)), is_error=True)
            return
        except ValueError as exc:
            self.server.record_error()
            code = "42710" if "already exists" in str(exc) else "22023"
            callback(("ERROR", code, str(exc)), is_error=True)
            return
        except Exception as exc:
            self.server.record_error()
            callback(("ERROR", "XX000", str(exc)), is_error=True)
            return

        # CREATE/ALTER/DROP USER have no result set in PostgreSQL. Never
        # send a synthetic row table after an empty Describe: pgJDBC would
        # fail with "resultset tuples, but no field structure".
        self.send_reader(empty_reader(), callback)
