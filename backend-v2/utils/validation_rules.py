"""
Customer validation rules
=========================
Customers add their own validation rules to the built-in Validation step
(Pipeline Builder -> click the Validation step). Each rule is just a name and a
plain-English description:

    name:        "ID not expired"
    description: "The expiry date must be after today"

When the rule is built, an LLM turns the description into a plan, exactly as
for custom pipeline steps (utils/node_builder.py):

    * mechanical checks become RULES  - plain code, instant, free, repeatable
      (formats, required values, number limits, field-to-field and date
      comparisons, ages, totals)
    * only judgement becomes an AI CHECK - a model call at run time
      ("does the address look like a real Indian address?")

So a rule is "No AI", "AI" or "Hybrid" depending on what it needs - decided
from its plan, never chosen up front. The customer reviews and can edit the
plan before saving.

A validation rule *is* a custom-node definition (utils/custom_nodes.py) whose
zone is "validation". Its `on_fail` is its severity:

    flag    Warning       recorded and shown, the document carries on
    review  Needs review  added to the validation errors -> a person reviews it
    reject  Reject        the document is rejected with the rule's reason

A rule that cannot run (model unreachable, timeout) never passes silently and
never rejects: it asks for review (or stays a warning when its severity is
warning).

Rules are saved in the pipeline settings (`validation_rules`) so each upload's
frozen snapshot carries the exact rules it ran with - deterministic under
workflow replay, and an audit record of what was checked.
"""

from __future__ import annotations

import asyncio
import logging
import time

from utils.custom_nodes import (
    MAX_VALIDATION_RULES,
    VALIDATION_ZONE_KEY,
    _DECISION_RANK,
    _clip,
    check_node_fields,
    node_kind,
    normalize_node,
    run_node,
)

logger = logging.getLogger(__name__)

SEVERITIES = [
    {"key": "flag", "label": "Warning only", "short": "Warning",
     "description": "Shown on the document; processing carries on."},
    {"key": "review", "label": "Send to human review", "short": "Review",
     "description": "Counts as a validation error, so a person reviews the document."},
    {"key": "reject", "label": "Reject the document", "short": "Reject",
     "description": "The document is rejected with this rule's reason."},
]

# Wall-clock cap for one rule (its AI checks included) and how many rules run at once.
RULE_TIMEOUT_SECONDS = 90
RULE_CONCURRENCY = 4


# -- Normalisation ------------------------------------------------------------

def normalize_validation_rule(raw: dict) -> dict:
    """Validate one rule definition and fill defaults."""
    if not isinstance(raw, dict):
        raise ValueError("A validation rule must be an object.")
    rule = normalize_node({**raw, "zone": VALIDATION_ZONE_KEY})
    # The description the plan was last built from - lets the UI say
    # "description changed, rebuild" instead of silently running a stale plan.
    rule["built_from"] = _clip(raw.get("built_from"), 4000)
    return rule


def validation_rule_problems(rule: dict) -> list[str]:
    return check_node_fields(rule)


def normalize_validation_rules(raw_rules) -> list[dict]:
    """Validate a whole list (as saved in the pipeline settings)."""
    if raw_rules in (None, ""):
        return []
    if not isinstance(raw_rules, list):
        raise ValueError("validation_rules must be a list.")
    rules = [normalize_validation_rule(r) for r in raw_rules]
    if len(rules) > MAX_VALIDATION_RULES:
        raise ValueError(f"At most {MAX_VALIDATION_RULES} validation rules.")
    seen = set()
    for r in rules:
        if r["id"] in seen:
            raise ValueError(f"Duplicate validation rule id {r['id']!r}.")
        seen.add(r["id"])
        problems = validation_rule_problems(r)
        if problems:
            raise ValueError(f"Validation rule '{r['name']}': {problems[0]}")
    return rules


def has_active_rules(rules: list[dict] | None) -> bool:
    return any(r.get("enabled", True) for r in (rules or []))


def validation_rules_for(document_id: str) -> list[dict]:
    """The rules frozen into this document's pipeline snapshot."""
    from utils.pipeline_config import read_snapshot
    snap = read_snapshot(document_id)
    return (snap or {}).get("validation_rules") or []


# -- Running ------------------------------------------------------------------

def _error_result(rule: dict, reason: str, seconds: float) -> dict:
    return {
        "id": rule["id"], "name": rule["name"], "zone": VALIDATION_ZONE_KEY,
        "kind": node_kind(rule), "on_fail": rule["on_fail"],
        "status": "error", "reason": reason, "items": [], "seconds": round(seconds, 2),
    }


async def _run_one(rule: dict, ctx: dict, sem: asyncio.Semaphore) -> dict:
    async with sem:
        started = time.perf_counter()
        try:
            return await asyncio.wait_for(run_node(rule, ctx), timeout=RULE_TIMEOUT_SECONDS)
        except asyncio.TimeoutError:
            return _error_result(rule, f"Did not finish within {RULE_TIMEOUT_SECONDS}s.",
                                 time.perf_counter() - started)
        except Exception as e:  # run_node is defensive, but a rule must never break the step
            logger.error(f"[ValidationRules] '{rule.get('name')}' crashed: {e}")
            return _error_result(rule, f"Could not run: {_clip(e, 300)}", time.perf_counter() - started)


async def run_validation_rules(rules: list[dict], ctx: dict) -> dict:
    """
    Run every rule against one document.

    Rules run concurrently (each rule's own plan runs code rules first, AI
    checks only when still needed). Returns:

        decision   pass | flag | review | reject   (the strictest outcome)
        errors     messages of failed review/reject rules
        warnings   messages of failed warning rules
        results    per-rule detail, in the customer's order
    """
    rules = list(rules or [])
    sem = asyncio.Semaphore(RULE_CONCURRENCY)
    results = await asyncio.gather(*(_run_one(r, ctx, sem) for r in rules)) if rules else []

    decision, errors, warnings = "pass", [], []
    for rule, res in zip(rules, results):
        if res["status"] == "fail":
            outcome = rule["on_fail"]
        elif res["status"] == "error":
            # A broken check must neither pass silently nor wrongly reject.
            outcome = "flag" if rule["on_fail"] == "flag" else "review"
        else:
            continue
        if res["status"] == "error":
            reason = str(res.get("reason") or "")
            if reason.lower().startswith("could not run:"):
                reason = reason.split(":", 1)[1].strip()
            message = f"Validation rule '{rule['name']}' could not run: {reason}"
        else:
            message = f"Validation rule '{rule['name']}' failed: {res['reason']}"
        (warnings if outcome == "flag" else errors).append(message)
        if _DECISION_RANK[outcome] > _DECISION_RANK[decision]:
            decision = outcome

    return {
        "zone": VALIDATION_ZONE_KEY,
        "decision": decision,
        "messages": errors + warnings,
        "errors": errors,
        "warnings": warnings,
        "results": list(results),
    }


def build_context(document_id: str, file_path: str, doc_type: str, fields: dict | None) -> dict:
    return {
        "document_id": document_id,
        "file_path": file_path,
        "doc_type": doc_type,
        "fields": dict(fields or {}),
        "validation_errors": [],
        "system": {"doc_type": doc_type},
    }
