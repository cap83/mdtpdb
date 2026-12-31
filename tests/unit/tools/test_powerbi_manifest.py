# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""Static checks for the manual Power BI DAX coverage manifest."""

from __future__ import annotations

import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
MANIFEST = ROOT / "testing" / "powerbi" / "dax_coverage.json"
PLACEHOLDERS = {"fact", "date", "amount", "category", "stock"}


def _manifest() -> dict:
    return json.loads(MANIFEST.read_text(encoding="utf-8"))


def test_manifest_has_model_and_unique_cases():
    data = _manifest()
    assert data["format"] == 1
    model = data["model"]
    for key in ("fact_table", "date_column", "amount_column", "category_column", "stock_column"):
        assert model[key]
    cases = data["cases"]
    assert cases
    names = [case["name"] for case in cases]
    assert len(names) == len(set(names))


def test_manifest_cases_are_executable_dax_cases():
    for case in _manifest()["cases"]:
        assert case["name"]
        assert case["function"]
        assert case["category"]
        assert case["dax"].startswith("EVALUATE ")
        assert case.get("expect", "success") in {"success", "error"}
        placeholders = set(re.findall(r"\{([a-z_]+)\}", case["dax"]))
        assert placeholders <= PLACEHOLDERS, (case["name"], placeholders)
