"""The reference guides must cover every setting and route in the code."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from tests.support.app_fixtures import app_client as app_client
from tgdrive.core.config import Settings

DOCS = Path(__file__).resolve().parents[2] / "docs"


def test_every_environment_setting_is_in_the_reference() -> None:
    guide = (DOCS / "reference.md").read_text(encoding="utf-8")
    names = {field.alias for field in Settings.model_fields.values() if field.alias}
    assert names
    assert {name for name in names if f"`{name}`" not in guide} == set()


@pytest.mark.filterwarnings("ignore:Duplicate Operation ID")
def test_every_route_is_in_the_api_guide(app_client) -> None:
    client = app_client[0]
    guide = re.sub(r"\{\w+\}", "{}", (DOCS / "api.md").read_text(encoding="utf-8"))
    routes = {
        re.sub(r"\{\w+(:path)?\}", "{}", path) for path in client.app.openapi()["paths"]
    }
    assert "/api/v1/nodes" in routes
    assert {path for path in routes if path not in guide} == set()
