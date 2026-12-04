"""
Shared fixtures.

Note: on Windows, pytest's `tmp_path` creates directories with private ACLs
that the restricted DSH sandbox token cannot enter. Test temp directories are
therefore created manually inside the project with a plain `mkdir`, which
inherits the parent ACL.
"""

import shutil
import uuid
from pathlib import Path

import pytest


@pytest.fixture
def workdir():
    """A clean directory under `.pytest_work/` accessible to the sandbox."""
    root = Path.cwd() / ".pytest_work" / uuid.uuid4().hex
    root.mkdir(parents=True)

    try:
        yield root
    finally:
        shutil.rmtree(root, ignore_errors=True)
