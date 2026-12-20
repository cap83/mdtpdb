# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""PostgreSQL role/user command parsing and handlers."""

from __future__ import annotations

import re

import pyarrow as pa

from mdtpdb.catalog.api.errors import CatalogError
from mdtpdb.protocols.postgres.text import empty_reader, strip_sql_comments
from mdtpdb.sql.rewrite import RewriteError


_USER_NAME = r'(?:"(?P<quoted>[^"]+)"|(?P<plain>[A-Za-z_][A-Za-z0-9_.-]*))'
_CREATE_USER = re.compile(
    rf"^\s*create\s+user\s+{_USER_NAME}\s+"
    r"(?:with\s+)?password\s+'(?P<password>(?:''|[^'])*)'"
    r"(?:\s+(?P<superuser>superuser))?\s*;?\s*$",
    re.IGNORECASE,
)
_ALTER_USER = re.compile(
    rf"^\s*alter\s+user\s+{_USER_NAME}\s+"
    r"(?:with\s+)?password\s+'(?P<password>(?:''|[^'])*)'\s*;?\s*$",
    re.IGNORECASE,
)

_ROLE_IDENT = r'(?:"[^"]+"|[A-Za-z_][A-Za-z0-9_.-]*)'
_DROP_USER = re.compile(
    rf"^\s*drop\s+user\s+(?P<if_exists>if\s+exists\s+)?"
    rf"(?P<user>{_ROLE_IDENT})\s*;?\s*$",
    re.IGNORECASE,
)
_CREATE_ROLE = re.compile(
    rf"^\s*create\s+role\s+(?P<role>{_ROLE_IDENT})\s*;?\s*$",
    re.IGNORECASE,
)
_DROP_ROLE = re.compile(
    rf"^\s*drop\s+role\s+(?P<if_exists>if\s+exists\s+)?"
    rf"(?P<role>{_ROLE_IDENT})\s*;?\s*$",
    re.IGNORECASE,
)
_ROLE_MEMBERSHIP = re.compile(
    rf"^\s*(?P<action>grant|revoke)\s+(?P<role>{_ROLE_IDENT})\s+"
    rf"(?P<direction>to|from)\s+(?P<user>{_ROLE_IDENT})\s*;?\s*$",
    re.IGNORECASE,
)


def _role_command(sql: str) -> dict | None:
    """Parse CREATE/DROP ROLE and GRANT/REVOKE role membership."""
    sql = strip_sql_comments(sql).strip()
    match = _CREATE_ROLE.match(sql)
    if match is not None:
        return {
            "kind": "create",
            "role": match.group("role").strip('"'),
        }
    match = _DROP_ROLE.match(sql)
    if match is not None:
        return {
            "kind": "drop",
            "role": match.group("role").strip('"'),
            "if_exists": bool(match.group("if_exists")),
        }
    match = _ROLE_MEMBERSHIP.match(sql)
    if match is not None:
        return {
            "kind": match.group("action").lower(),
            "role": match.group("role").strip('"'),
            "user": match.group("user").strip('"'),
        }
    return None


def _user_command(sql: str) -> dict | None:
    """Parse CREATE ALTER and DROP USER statements."""
    sql = strip_sql_comments(sql).strip()
    match = _DROP_USER.match(sql)
    if match is not None:
        return {
            "kind": "drop",
            "name": match.group("user").strip('"'),
            "if_exists": bool(match.group("if_exists")),
        }
    match = _CREATE_USER.match(sql)
    if match is not None:
        name = match.group("quoted") or match.group("plain")
        return {
            "kind": "create",
            "name": name,
            "password": match.group("password").replace("''", "'"),
            "superuser": bool(match.group("superuser")),
        }
    match = _ALTER_USER.match(sql)
    if match is not None:
        name = match.group("quoted") or match.group("plain")
        return {
            "kind": "alter",
            "name": name,
            "password": match.group("password").replace("''", "'"),
        }
    return None


class RoleCommandMixin:
    """Connection mixin for role/user commands."""

    def _handle_role_command(self, command: dict, callback) -> None:
        try:
            if command["kind"] == "create":
                result = self.server.catalog.create_role(
                    command["role"], user=self.user
                )
                table = pa.table(
                    {
                        "command": ["CREATE ROLE"],
                        "role": [result["role"]],
                        "user": [None],
                        "result": ["created"],
                    }
                )
            elif command["kind"] == "drop":
                result = self.server.catalog.drop_role(
                    command["role"],
                    if_exists=bool(command.get("if_exists")),
                    user=self.user,
                )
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
                result = self.server.catalog.grant_role(
                    command["role"], command["user"], user=self.user
                )
                table = pa.table(
                    {
                        "command": ["GRANT ROLE"],
                        "role": [result["role"]],
                        "user": [result["user"]],
                        "result": ["granted"],
                    }
                )
            else:
                result = self.server.catalog.revoke_role(
                    command["role"], command["user"], user=self.user
                )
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
        if self.server.user_must_change_password(self.user):
            target = command.get("name", "")
            is_self_alter = (
                command["kind"] == "alter"
                and target.lower() in ("current_user", "self", (self.user or "").lower())
            )
            if not is_self_alter:
                self.server.record_error()
                callback(
                    (
                        "ERROR",
                        "28000",
                        "password change required: "
                        "ALTER USER current_user WITH PASSWORD '<new password>'",
                    ),
                    is_error=True,
                )
                return
        try:
            if command["kind"] == "create":
                if self.server.users_configured() and not self.server.is_superuser(
                    self.user
                ):
                    raise RewriteError(
                        "permission denied: CREATE USER requires a superuser",
                        "42501",
                    )
                self.server.create_user(
                    command["name"],
                    command["password"],
                    is_superuser=command["superuser"],
                )
            elif command["kind"] == "drop":
                self.server.drop_user(
                    command["name"],
                    if_exists=bool(command.get("if_exists")),
                    user=self.user,
                )
            else:
                target = command["name"]
                if target.lower() in ("current_user", "self"):
                    target = self.user or ""
                self.server.change_password(
                    target,
                    command["password"],
                    self.user,
                )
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
