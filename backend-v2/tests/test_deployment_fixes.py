"""Fixes for running on a dedicated Mistral deployment (models missing, generic tables, gates)."""

import pytest
from fastapi import HTTPException

CATALOG = [
    {"family": "llm", "id": "mistral-small-latest", "aliases": ["mistral-small-2506"],
     "capabilities": {"completion_chat": True, "vision": True, "reasoning": False}},
    {"family": "llm", "id": "mistral-medium-latest", "aliases": [],
     "capabilities": {"completion_chat": True, "vision": True, "reasoning": True}},
    {"family": "llm", "id": "mistral-large-latest", "aliases": [],
     "capabilities": {"completion_chat": True, "vision": True, "reasoning": False}},
]


@pytest.fixture
def catalog(monkeypatch):
    import platform_core.step_options as so
    monkeypatch.setattr(so, "list_models", lambda force=False: (CATALOG, None))


@pytest.mark.parametrize("node,expected", [
    ({"model_class": "fast"}, "mistral-small-latest"),          # no Ministral here
    ({"model_class": "reasoning"}, "mistral-medium-latest"),    # no Magistral: any reasoning model
    ({"model_class": "balanced"}, "mistral-small-latest"),
    ({"model": "ministral-8b-latest", "model_class": "fast"}, "mistral-small-latest"),  # saved model missing
    ({"model": "mistral-small-2506"}, "mistral-small-2506"),    # alias present: kept
])
def test_custom_node_models_follow_the_deployment(catalog, node, expected):
    from utils.custom_nodes import resolve_model
    assert resolve_model(node, needs_vision=False) == expected


def test_powerful_class_uses_large_or_medium(catalog):
    from utils.custom_nodes import resolve_model
    assert resolve_model({"model_class": "powerful"}, False) in {"mistral-large-latest", "mistral-medium-latest"}


def test_tables_of_any_shape():
    from tools.extractor import build_json_schema_from_fields, _unpack_table_rows
    fields = [{"key": "vehicle_categories", "type": "Array of Objects"},
              {"key": "tags", "type": "Array of Text"},
              {"key": "licence_number", "type": "Text", "required": True}]
    props = build_json_schema_from_fields(fields)["json_schema"]["schema"]["properties"]
    assert "unit_price" not in str(props["vehicle_categories"])
    assert props["tags"]["items"] == {"type": "string"}

    raw = {"vehicle_categories": [{"cells": [{"column": "Category", "value": "B1"},
                                             {"column": "Valid Until", "value": "10/06/2021"}]}],
           "tags": ["x"], "licence_number": "B012345678"}
    out = _unpack_table_rows(raw, fields)
    assert out["vehicle_categories"] == [{"category": "B1", "valid_until": "10/06/2021"}]
    assert out["tags"] == ["x"] and out["licence_number"] == "B012345678"


def test_resume_answers_the_right_gate():
    from api.routers.v1.workflow import _pick_task
    pending = [{"task_id": "t1", "input_schema": {"title": "ReviewerDecisionRequest"}}]
    assert _pick_task(pending, "ReviewerDecisionRequest") == "t1"
    with pytest.raises(HTTPException) as e:
        _pick_task(pending, "DuplicateDecisionRequest")
    assert e.value.status_code == 409 and "human review" in e.value.detail
    assert _pick_task([{"task_id": "t2"}], "DuplicateDecisionRequest") == "t2"   # no schema info: first
