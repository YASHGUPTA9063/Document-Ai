"""
Per-step model / reasoning overrides
====================================

How an override reaches a Mistral call without touching the ~40 call sites:

1. utils/perf_logger.wrap_timing already wraps every @workflows.activity().
   It calls `activity_scope()`, which records (document_id, step) in context
   variables for the duration of the activity. asyncio.to_thread copies the
   context, so OCR calls made from worker threads see it too.

2. platform_core/adapters/resilient_mistral.py routes every
   `agents.complete[_async]` and `ocr.process[_async]` call through
   `prepare_agent_call` / `prepare_ocr_call` below, which read the document's
   pipeline snapshot (utils/pipeline_config.py) and apply:

     • reasoning_effort  → passed straight to agents.complete (SDK-supported)
     • model             → agents.complete has no `model` argument, so the call
                           is re-issued as chat.complete with the agent's own
                           instructions as the system prompt and its own
                           sampling settings. Prompts, tools and output format
                           are unchanged — only the model differs.
     • ocr_model         → replaces `model` on ocr.process (extraction step)

   Overrides apply only to the step's own agent (see STEPS[...]["agent_env"]),
   so helper agents called inside a step keep their configured models.

With no snapshot, no step, or no override, calls pass through untouched.
"""

from __future__ import annotations

import asyncio
import contextvars
import inspect
import logging
import threading
import time
from contextlib import contextmanager
from typing import Any

logger = logging.getLogger(__name__)

_current_document: contextvars.ContextVar[str | None] = contextvars.ContextVar("pipeline_document", default=None)
_current_step: contextvars.ContextVar[str | None] = contextvars.ContextVar("pipeline_step", default=None)

# Activity function name → pipeline step key.
ACTIVITY_STEP = {
    "intake_activity": "ingestion",
    "splitter_activity": "splitting",
    "pre_validator_activity": "quality_check",
    "preprocessor_activity": "preprocessing",
    "classifier_activity": "classification",
    "checklist_activity": "checklist",
    "fraud_check_activity": "fraud_check",
    "extractor_activity": "extraction",
    "validator_activity": "validation",
    "auto_verify_activity": "auto_verify",
    "reviewer_activity": "human_review",
    "output_activity": "output",
}


@contextmanager
def activity_scope(activity_name: str, args: tuple, kwargs: dict):
    """Bind (document_id, step) for the duration of one activity run."""
    step = ACTIVITY_STEP.get(activity_name)
    doc_id = kwargs.get("document_id")
    if doc_id is None and args and isinstance(args[0], str):
        doc_id = args[0]
    if not step or not doc_id:
        yield
        return
    t_doc = _current_document.set(doc_id)
    t_step = _current_step.set(step)
    try:
        yield
    finally:
        _current_step.reset(t_step)
        _current_document.reset(t_doc)


def current_options() -> tuple[str | None, dict | None]:
    step = _current_step.get()
    doc_id = _current_document.get()
    if not step or not doc_id:
        return step, None
    try:
        from utils.pipeline_config import step_options
        return step, step_options(doc_id, step)
    except Exception as e:  # never let config problems break a pipeline call
        logger.warning(f"[StepOptions] Could not read options for {doc_id}/{step}: {e}")
        return step, None


def _step_agent_id(step: str) -> str | None:
    from utils.pipeline_config import STEP_BY_KEY
    from config import settings
    env = STEP_BY_KEY.get(step, {}).get("agent_env")
    return getattr(settings, env, None) if env else None


# ── Caches: agent definitions and the model catalogue ───────────────────────

_cache_lock = threading.Lock()
_agent_cache: dict[str, tuple[float, Any]] = {}
_AGENT_TTL = 600
_catalog_cache: dict[str, Any] = {"at": 0.0, "models": None, "error": None, "deprecated": {}}
_CATALOG_TTL = 600


def _raw_client():
    from platform_core.adapters.resilient_mistral import get_mistral_client
    return get_mistral_client().raw


def get_agent(agent_id: str):
    """Agent definition (instructions, model, completion_args), cached 10 min."""
    now = time.time()
    with _cache_lock:
        hit = _agent_cache.get(agent_id)
        if hit and now - hit[0] < _AGENT_TTL:
            return hit[1]
    agent = _raw_client().beta.agents.get(agent_id=agent_id)
    with _cache_lock:
        _agent_cache[agent_id] = (now, agent)
    return agent


def _dump(obj) -> dict:
    if obj is None:
        return {}
    if isinstance(obj, dict):
        return dict(obj)
    if hasattr(obj, "model_dump"):
        return obj.model_dump(exclude_none=True)
    return {}


# ── Which models the pipeline may use ────────────────────────────────────────
# Mistral's /v1/models also returns third-party models served on La Plateforme
# (Z.ai GLM, DeepSeek) and Mistral models built for other jobs (code, audio,
# embeddings, moderation). Only Mistral's own document-relevant families, per
# docs.mistral.ai/models, are offered:
#
#   llm  — Mistral Large, Mistral Medium, Mistral Small, Ministral, Magistral
#   ocr  — Mistral OCR
#
# Each step then narrows these by capability (vision, function calling, …).
MISTRAL_LLM_PREFIXES = ("mistral-large", "mistral-medium", "mistral-small", "ministral-", "magistral-")
MISTRAL_OCR_PREFIXES = ("mistral-ocr",)


def model_family(model_id: str) -> str | None:
    """'llm', 'ocr', or None when the model is not offered in the pipeline."""
    mid = (model_id or "").lower()
    if mid.startswith(MISTRAL_OCR_PREFIXES):
        return "ocr"
    if mid.startswith(MISTRAL_LLM_PREFIXES):
        return "llm"
    return None


def list_models(force: bool = False) -> tuple[list[dict], str | None]:
    """Live model list from GET /v1/models, simplified and cached 10 min."""
    now = time.time()
    with _cache_lock:
        if not force and _catalog_cache["models"] is not None and now - _catalog_cache["at"] < _CATALOG_TTL:
            return _catalog_cache["models"], _catalog_cache["error"]
    try:
        resp = _raw_client().models.list()
        models = []
        deprecated: dict[str, dict] = {}
        for m in (resp.data or []):
            d = _dump(m)
            if d.get("deprecation"):
                # Never offered — but remembered, so a step whose agent still
                # uses one can be flagged in the UI.
                info = {"deprecation": str(d.get("deprecation")),
                        "replacement": d.get("deprecation_replacement_model")}
                for mid in [d.get("id")] + list(d.get("aliases") or []):
                    if mid:
                        deprecated[mid] = info
                continue
            family = model_family(d.get("id"))
            if family is None:
                continue  # third-party, code, audio, embedding, moderation …
            if d.get("type") == "fine-tuned":
                continue
            caps = d.get("capabilities") or {}
            models.append({
                "family": family,
                "id": d.get("id"),
                "name": d.get("name") or d.get("id"),
                "description": d.get("description") or "",
                "aliases": d.get("aliases") or [],
                "max_context_length": d.get("max_context_length"),
                "type": d.get("type", "base"),
                "capabilities": {k: bool(v) for k, v in caps.items()},
            })
        models.sort(key=lambda x: (not str(x["id"]).endswith("-latest"), str(x["id"])))
        error = None
    except Exception as e:
        logger.warning(f"[StepOptions] Could not list Mistral models: {e}")
        models, error, deprecated = [], str(e), {}
    with _cache_lock:
        _catalog_cache.update(at=now, models=models, error=error, deprecated=deprecated)
    return models, error


def deprecated_models() -> dict[str, dict]:
    """id/alias → {deprecation, replacement} from the last model listing."""
    return dict(_catalog_cache.get("deprecated") or {})


def _supports_reasoning(model_id: str | None) -> bool:
    """True unless the catalogue (or an earlier API refusal) says the model cannot reason."""
    if not model_id:
        return True
    if model_id in _no_reasoning:
        return False
    models = _catalog_cache.get("models")
    if not models:
        # Processes that never opened the settings page (the workflow worker)
        # have no catalogue yet: load it (cached 10 min) instead of assuming
        # every model reasons. If listing fails, fall back to trying.
        models, _ = list_models()
    if not models:
        return True
    for m in models:
        if m["id"] == model_id or model_id in (m.get("aliases") or []):
            return bool(m["capabilities"].get("reasoning"))
    return True


# ── Agent call routing ──────────────────────────────────────────────────────

def _plan(kwargs: dict) -> dict | None:
    """What to change on this agents.complete call, or None for pass-through."""
    step, opts = current_options()
    if not opts:
        return None
    model = (opts.get("model") or "").strip()
    effort = (opts.get("reasoning_effort") or "").strip()
    if not model and not effort:
        return None

    agent_id = kwargs.get("agent_id")
    step_agent = _step_agent_id(step)
    # Extraction picks its agent per template, so any agent in that step counts.
    if step != "extraction" and step_agent and agent_id != step_agent:
        return None
    return {"step": step, "agent_id": agent_id, "model": model, "effort": effort}


def _chat_kwargs(kwargs: dict, agent, model: str, effort: str, chat_fn) -> dict:
    """Translate agents.complete kwargs into an equivalent chat.complete call."""
    instructions = getattr(agent, "instructions", None) or ""
    messages = list(kwargs.get("messages") or [])
    if instructions:
        messages = [{"role": "system", "content": instructions}] + messages

    out = {k: v for k, v in kwargs.items() if k not in ("agent_id", "messages")}
    agent_args = _dump(getattr(agent, "completion_args", None))
    for key in ("temperature", "top_p", "max_tokens", "presence_penalty",
                "frequency_penalty", "random_seed", "stop"):
        if key not in out and agent_args.get(key) is not None:
            out[key] = agent_args[key]
    if "tool_choice" not in out and out.get("tools") and agent_args.get("tool_choice"):
        out["tool_choice"] = agent_args["tool_choice"]
    if "response_format" not in out and agent_args.get("response_format"):
        out["response_format"] = agent_args["response_format"]
    if "tools" not in out:
        fn_tools = [_dump(t) for t in (getattr(agent, "tools", None) or [])
                    if getattr(t, "type", None) == "function"]
        if fn_tools:
            out["tools"] = fn_tools

    out["model"] = model
    out["messages"] = messages
    if effort:
        out["reasoning_effort"] = effort

    accepted = set(inspect.signature(chat_fn).parameters)
    dropped = [k for k in out if k not in accepted]
    if dropped:
        logger.debug(f"[StepOptions] chat.complete does not take {dropped}; dropped")
    return {k: v for k, v in out.items() if k in accepted}


def _effort_allowed(effort: str, model_for_check: str | None) -> str:
    if effort and not _supports_reasoning(model_for_check):
        logger.warning(
            f"[StepOptions] Model {model_for_check} does not support reasoning — "
            f"ignoring reasoning_effort={effort}"
        )
        return ""
    return effort


# ── Reasoning levels a model actually accepts ───────────────────────────────
# /v1/models says only *whether* a model reasons, not which levels it takes —
# some accept just "none" and "high". When the API rejects a level it names
# the allowed ones; we map to the nearest, retry once, and remember the answer
# per model so later calls go straight to a valid level.
import re as _re

_EFFORT_ORDER = ["none", "minimal", "low", "medium", "high", "xhigh"]
_allowed_efforts: dict[str, list[str]] = {}
# Models the API told us take no reasoning_effort at all ("reasoning_effort is
# not enabled for this model") — later calls skip the parameter.
_no_reasoning: set[str] = set()


def _reasoning_not_enabled(err: Exception) -> bool:
    low = str(err).lower()
    return "reasoning_effort" in low and "not enabled" in low
def _parse_allowed(err: Exception) -> list[str] | None:
    """
    Allowed levels from a "reasoning_effort … not supported" error.

    Mistral words this two ways, e.g.
      reasoning_effort='low' is not supported … Must be one of (<ReasoningEffort.none: 'none'>, …)
      reasoning_effort none is not supported …, supported values: [<ReasoningEffort.high: 'high'>, …]
    Both list the values as <ReasoningEffort.x: 'x'>.
    """
    text = str(err)
    low = text.lower()
    if "reasoning_effort" not in low or "not supported" not in low:
        return None
    vals = _re.findall(r"ReasoningEffort\.\w+:\s*'([a-z]+)'", text)
    if not vals:
        tail = _re.split(r"must be one of|supported values", text, flags=_re.I)
        vals = _re.findall(r"'([a-z]+)'", tail[-1]) if len(tail) > 1 else []
    vals = [v for v in vals if v in _EFFORT_ORDER]
    return sorted(set(vals), key=_EFFORT_ORDER.index) or None


def nearest_effort(requested: str, allowed: list[str]) -> str:
    """Closest allowed level; ties go to the lighter one (low → none, medium → high)."""
    if requested in allowed:
        return requested
    r = _EFFORT_ORDER.index(requested)
    return min(allowed, key=lambda v: (abs(_EFFORT_ORDER.index(v) - r), _EFFORT_ORDER.index(v)))


def _pre_adapt(model: str | None, effort: str) -> str:
    allowed = _allowed_efforts.get(model or "")
    return nearest_effort(effort, allowed) if (effort and allowed) else effort


def _adapt_after_error(model: str | None, effort: str, err: Exception) -> str | None:
    """
    New level to retry with, "" to retry WITHOUT reasoning_effort, or None
    when the error is not about reasoning (the caller re-raises).
    """
    if effort and _reasoning_not_enabled(err):
        _no_reasoning.add(model or "")
        logger.warning(f"[StepOptions] {model or 'model'} does not take reasoning_effort; retrying without it")
        return ""
    allowed = _parse_allowed(err)
    if not effort or not allowed:
        return None
    _allowed_efforts[model or ""] = allowed
    new = nearest_effort(effort, allowed)
    logger.warning(
        f"[StepOptions] {model or 'model'} does not accept reasoning_effort={effort}; "
        f"allowed {allowed} — retrying with {new}"
    )
    return new if new != effort else None


def strip_thinking(response):
    """Drop reasoning ('thinking') chunks so callers that parse text/JSON keep working."""
    try:
        for choice in getattr(response, "choices", None) or []:
            msg = getattr(choice, "message", None)
            content = getattr(msg, "content", None)
            if not isinstance(content, list):
                continue
            kept, removed = [], False
            for chunk in content:
                ctype = chunk.get("type") if isinstance(chunk, dict) else getattr(chunk, "type", None)
                if ctype == "thinking":
                    removed = True
                    continue
                kept.append(chunk)
            if removed:
                texts = [c.get("text") if isinstance(c, dict) else getattr(c, "text", None) for c in kept]
                if all(isinstance(t, str) for t in texts):
                    msg.content = "".join(texts)
                else:
                    msg.content = kept
    except Exception as e:
        logger.debug(f"[StepOptions] strip_thinking skipped: {e}")
    return response


def _log(plan: dict, route: str, model: str | None, effort: str):
    logger.info(
        f"[StepOptions] step={plan['step']} agent={plan['agent_id']} route={route} "
        f"model={model or '(agent default)'} reasoning={effort or '(default)'}"
    )


def _with_effort(kwargs: dict, effort: str) -> dict:
    """kwargs with reasoning_effort set, or removed when effort is empty."""
    out = {k: v for k, v in kwargs.items() if k != "reasoning_effort"}
    if effort:
        out["reasoning_effort"] = effort
    return out


async def call_agent_async(original_fn, kwargs: dict):
    """Run agents.complete_async, applying the current step's overrides."""
    plan = _plan(kwargs)
    if plan is None:
        return await original_fn(**kwargs)

    if plan["model"]:
        agent = await asyncio.to_thread(get_agent, plan["agent_id"])
        chat_fn = _raw_client().chat.complete_async
        effort = _pre_adapt(plan["model"], _effort_allowed(plan["effort"], plan["model"]))
        _log(plan, "chat", plan["model"], effort)
        try:
            resp = await chat_fn(**_chat_kwargs(kwargs, agent, plan["model"], effort, chat_fn))
        except Exception as e:
            retry = _adapt_after_error(plan["model"], effort, e)
            if retry is None:
                raise
            resp = await chat_fn(**_chat_kwargs(kwargs, agent, plan["model"], retry, chat_fn))
        return strip_thinking(resp)

    agent_model = None
    try:
        agent_model = getattr(await asyncio.to_thread(get_agent, plan["agent_id"]), "model", None)
    except Exception:
        pass
    effort = _pre_adapt(agent_model, _effort_allowed(plan["effort"], agent_model))
    _log(plan, "agent", agent_model, effort)
    try:
        resp = await original_fn(**({**kwargs, "reasoning_effort": effort} if effort else kwargs))
    except Exception as e:
        retry = _adapt_after_error(agent_model, effort, e)
        if retry is None:
            raise
        resp = await original_fn(**_with_effort(kwargs, retry))
    return strip_thinking(resp)


def call_agent_sync(original_fn, kwargs: dict):
    """Run agents.complete, applying the current step's overrides."""
    plan = _plan(kwargs)
    if plan is None:
        return original_fn(**kwargs)

    if plan["model"]:
        agent = get_agent(plan["agent_id"])
        chat_fn = _raw_client().chat.complete
        effort = _pre_adapt(plan["model"], _effort_allowed(plan["effort"], plan["model"]))
        _log(plan, "chat", plan["model"], effort)
        try:
            return strip_thinking(chat_fn(**_chat_kwargs(kwargs, agent, plan["model"], effort, chat_fn)))
        except Exception as e:
            retry = _adapt_after_error(plan["model"], effort, e)
            if retry is None:
                raise
            return strip_thinking(chat_fn(**_chat_kwargs(kwargs, agent, plan["model"], retry, chat_fn)))

    agent_model = None
    try:
        agent_model = getattr(get_agent(plan["agent_id"]), "model", None)
    except Exception:
        pass
    effort = _pre_adapt(agent_model, _effort_allowed(plan["effort"], agent_model))
    _log(plan, "agent", agent_model, effort)
    try:
        return strip_thinking(original_fn(**({**kwargs, "reasoning_effort": effort} if effort else kwargs)))
    except Exception as e:
        retry = _adapt_after_error(agent_model, effort, e)
        if retry is None:
            raise
        return strip_thinking(original_fn(**_with_effort(kwargs, retry)))


def prepare_ocr_kwargs(kwargs: dict) -> dict:
    """Swap the OCR model when the current step configures one."""
    step, opts = current_options()
    ocr_model = (opts or {}).get("ocr_model") or ""
    if not ocr_model or kwargs.get("model") == ocr_model:
        return kwargs
    logger.info(f"[StepOptions] step={step} OCR model {kwargs.get('model')} → {ocr_model}")
    return {**kwargs, "model": ocr_model}


# ── Direct model calls for custom pipeline steps ────────────────────────────
# Custom nodes (utils/custom_nodes.py) are not Studio agents: they call the
# chosen model directly. Same reasoning-level handling as agent overrides.

def extract_text(content) -> str:
    """Plain text of a message's content, ignoring reasoning ('thinking') chunks."""
    if isinstance(content, str):
        return content
    parts = []
    for chunk in content or []:
        ctype = chunk.get("type") if isinstance(chunk, dict) else getattr(chunk, "type", None)
        if ctype == "thinking":
            continue
        text = chunk.get("text") if isinstance(chunk, dict) else getattr(chunk, "text", None)
        if isinstance(text, str):
            parts.append(text)
    return "".join(parts)


async def chat_complete_adaptive(model: str, effort: str = "", **kwargs):
    """
    chat.complete_async with a reasoning level the model actually accepts.
    Returns (response, effort_used). Goes through the resilient client, so it
    gets the usual retries and circuit breaker.
    """
    from platform_core.adapters.resilient_mistral import get_mistral_client
    client = get_mistral_client()
    effort = _pre_adapt(model, _effort_allowed(effort, model))
    try:
        resp = await client.chat.complete_async(
            model=model, **({"reasoning_effort": effort} if effort else {}), **kwargs
        )
    except Exception as e:
        retry = _adapt_after_error(model, effort, e)
        if retry is None:
            raise
        effort = retry
        resp = await client.chat.complete_async(model=model, **_with_effort(kwargs, effort))
    return strip_thinking(resp), effort
