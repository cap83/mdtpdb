# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

class StartupError(Exception):
    """
    A startup problem the operator can fix (missing folder, no
    permissions, broken config) - raised instead of letting a raw
    OSError/PermissionError/YAMLError bubble up as a traceback.
    """
