"""Reasoning levels on models that do not take them (dedicated deployments)."""

import pytest

from platform_core import step_options as so

NOT_ENABLED = ('API error occurred: Status 400. Body: {"object":"error","message":'
               '"reasoning_effort is not enabled for this model","type":"invalid_request_invalid_args",'
               '"code":"3051"}')


@pytest.fixture(autouse=True)
def _reset(monkeypatch):
    so._no_reasoning.clear()
    so._allowed_efforts.clear()
    monkeypatch.setitem(so._catalog_cache, "models", None)
    yield
    so._no_reasoning.clear()


def test_catalogue_is_loaded_when_empty(monkeypatch):
    cat = [{"id": "mistral-small-latest", "aliases": ["mistral-small-2506"], "capabilities": {"reasoning": False}},
           {"id": "mistral-medium-latest", "aliases": [], "capabilities": {"reasoning": True}}]
    monkeypatch.setattr(so, "list_models", lambda force=False: (cat, None))
    assert so._effort_allowed("high", "mistral-small-latest") == ""
    assert so._effort_allowed("high", "mistral-small-2506") == ""
    assert so._effort_allowed("high", "mistral-medium-latest") == "high"


def test_not_enabled_error_retries_without_reasoning():
    assert so._adapt_after_error("mistral-small-latest", "none", Exception(NOT_ENABLED)) == ""
    assert "mistral-small-latest" in so._no_reasoning
    assert so._supports_reasoning("mistral-small-latest") is False
    assert so._adapt_after_error("m", "high", Exception("some other 400")) is None


@pytest.mark.asyncio
async def test_agent_call_recovers(monkeypatch):
    calls = []

    async def original_fn(**kw):
        calls.append(kw)
        if "reasoning_effort" in kw:
            raise Exception(NOT_ENABLED)
        return "ok"

    monkeypatch.setattr(so, "_plan", lambda kw: {"step": "quality_check", "agent_id": "ag", "model": "", "effort": "none"})
    monkeypatch.setattr(so, "get_agent", lambda _id: type("A", (), {"model": "mistral-small-latest"})())
    monkeypatch.setattr(so, "list_models", lambda force=False: ([], "offline"))   # catalogue unavailable
    monkeypatch.setattr(so, "strip_thinking", lambda r: r)

    assert await so.call_agent_async(original_fn, {"agent_id": "ag", "messages": []}) == "ok"
    assert "reasoning_effort" in calls[0] and "reasoning_effort" not in calls[1]
    # remembered: the next call goes straight through without it
    calls.clear()
    assert await so.call_agent_async(original_fn, {"agent_id": "ag", "messages": []}) == "ok"
    assert len(calls) == 1 and "reasoning_effort" not in calls[0]
