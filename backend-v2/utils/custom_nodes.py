"""
Custom pipeline steps ("nodes")
===============================

Customers add their own steps to the document pipeline from the Pipeline
Builder canvas. Every custom node is *hybrid by default*:

    description (plain English)
        │  Node Builder — an LLM, run once when the node is saved
        ▼
    plan = { rules: [...], ai_checks: [...] }       ← reviewed/edited by the customer
        │  at run time, for every document
        ▼
    rules first (plain code — instant, free)
    AI checks only where needed (direct chat.complete call, no Studio agent)

A node whose plan has no AI checks is "No AI" and never calls a model.

Where nodes can go — slots (zones) on the fixed rail:

    after_classification   before Extraction   reads: document type, page image
    after_extraction       before Validation   reads: + every extracted field
    before_review          before Human Review reads: + validation result

Definitions live inside the pipeline settings (utils/pipeline_config.py), so
each upload's frozen snapshot carries the exact nodes it runs with.
"""

from __future__ import annotations

import json
import logging
import re
import time
import uuid
from datetime import datetime, timezone

logger = logging.getLogger(__name__)

# ── Slots ────────────────────────────────────────────────────────────────────

ZONES: list[dict] = [
    {
        "key": "after_classification",
        "label": "After classification",
        "after_step": "classification",
        "before_step": "extraction",
        "reads": ["doc_type", "image"],
        "hint": "Sees the page image and the document type. Fields are not extracted yet.",
    },
    {
        "key": "after_extraction",
        "label": "After extraction",
        "after_step": "extraction",
        "before_step": "validation",
        "reads": ["doc_type", "image", "fields"],
        "hint": "Sees every extracted field, the document type and the page image.",
    },
    {
        "key": "before_review",
        "label": "Before human review",
        "after_step": "validation",
        "before_step": "human_review",
        "reads": ["doc_type", "image", "fields", "validation"],
        "hint": "Sees the fields plus the validation result and confidence score.",
    },
]
ZONE_BY_KEY = {z["key"]: z for z in ZONES}

# Customer validation rules run *inside* the built-in Validation step, not in a
# canvas slot, so this pseudo-zone is deliberately not part of ZONES (the canvas
# would draw a slot for it). It shares the node model and the rule engine:
# a validation rule is a node whose zone is "validation" and whose on_fail is
# its severity (flag = warning, review = needs review, reject = reject).
VALIDATION_ZONE_KEY = "validation"
VALIDATION_ZONE = {
    "key": VALIDATION_ZONE_KEY,
    "label": "Validation rules",
    "after_step": "extraction",
    "before_step": "auto_verify",
    "reads": ["doc_type", "image", "fields"],
    "hint": "Runs inside Validation. Sees every extracted (and validator-corrected) field, the document type and the page image.",
}
ZONE_BY_KEY[VALIDATION_ZONE_KEY] = VALIDATION_ZONE

# Values a rule can read besides template fields, per slot.
SYSTEM_FIELDS = {
    "doc_type": {"label": "Document type", "zones": ["after_classification", "after_extraction", "before_review", "validation"]},
    "confidence_score": {"label": "Confidence score (0-1)", "zones": ["before_review"]},
    "validation_error_count": {"label": "Validation error count", "zones": ["before_review"]},
}

# Never sent to a model as text, never used by rules.
IMAGE_KEYS = {"signature_image", "photo_image"}

# ── Rules ────────────────────────────────────────────────────────────────────

OPERATORS: list[dict] = [
    {"key": "exists", "label": "is filled in", "needs_value": False},
    {"key": "not_exists", "label": "is empty", "needs_value": False},
    {"key": "equals", "label": "equals", "needs_value": True},
    {"key": "not_equals", "label": "does not equal", "needs_value": True},
    {"key": "contains", "label": "contains", "needs_value": True},
    {"key": "not_contains", "label": "does not contain", "needs_value": True},
    {"key": "matches", "label": "matches pattern (regex)", "needs_value": True},
    {"key": "gt", "label": "is greater than", "needs_value": True},
    {"key": "gte", "label": "is at least", "needs_value": True},
    {"key": "lt", "label": "is less than", "needs_value": True},
    {"key": "lte", "label": "is at most", "needs_value": True},
    {"key": "length_eq", "label": "has length", "needs_value": True},
    {"key": "in_list", "label": "is one of (comma separated)", "needs_value": True},
    # ── Validation operators: compare with another field, dates, ages, sums ──
    # `value_kind` tells the UI what the value box holds:
    #   text (default) · field (one field key) · fields (comma-separated keys)
    #   date (YYYY-MM-DD, "today", "today+30", "today-7") · number
    {"key": "eq_field", "label": "equals field", "needs_value": True, "value_kind": "field"},
    {"key": "neq_field", "label": "does not equal field", "needs_value": True, "value_kind": "field"},
    {"key": "gt_field", "label": "is greater than / after field", "needs_value": True, "value_kind": "field"},
    {"key": "gte_field", "label": "is at least / on or after field", "needs_value": True, "value_kind": "field"},
    {"key": "lt_field", "label": "is less than / before field", "needs_value": True, "value_kind": "field"},
    {"key": "lte_field", "label": "is at most / on or before field", "needs_value": True, "value_kind": "field"},
    {"key": "sum_of_fields", "label": "equals the sum of fields (comma separated, within 1)", "needs_value": True, "value_kind": "fields"},
    {"key": "is_date", "label": "is a valid date", "needs_value": False},
    {"key": "date_before", "label": "is a date before (YYYY-MM-DD, today, today+30)", "needs_value": True, "value_kind": "date"},
    {"key": "date_after", "label": "is a date after (YYYY-MM-DD, today, today-30)", "needs_value": True, "value_kind": "date"},
    {"key": "age_at_least", "label": "is a birth date with age at least (years)", "needs_value": True, "value_kind": "number"},
    {"key": "age_at_most", "label": "is a birth date with age at most (years)", "needs_value": True, "value_kind": "number"},
]
for _o in OPERATORS:
    _o.setdefault("value_kind", "text")
OP_KEYS = {o["key"] for o in OPERATORS}
OP_VALUE_KIND = {o["key"]: o["value_kind"] for o in OPERATORS}
# Short wording for the explanation a rule prints.
_OP_SHORT = {
    "eq_field": "equals", "neq_field": "differs from", "gt_field": "is after / greater than",
    "gte_field": "is on or after / at least", "lt_field": "is before / less than",
    "lte_field": "is on or before / at most", "sum_of_fields": "equals the sum of",
    "date_before": "is before", "date_after": "is after",
    "age_at_least": "gives an age of at least", "age_at_most": "gives an age of at most",
}
FIELD_OPS = {"eq_field", "neq_field", "gt_field", "gte_field", "lt_field", "lte_field"}
OP_LABEL = {o["key"]: o["label"] for o in OPERATORS}

ON_FAIL = ("flag", "review", "reject")

# ── Model classes ────────────────────────────────────────────────────────────
# Customers pick a class first, then a model inside it. Families follow
# docs.mistral.ai/models (Mistral's own models only).

MODEL_CLASSES: list[dict] = [
    {"key": "auto", "label": "Auto", "description": "Chosen from what the step needs", "prefixes": [], "default": None, "est_seconds": 3},
    {"key": "fast", "label": "Fast", "description": "Ministral — simple yes/no checks, high volume",
     "prefixes": ["ministral-"], "default": "ministral-8b-latest", "est_seconds": 1.5},
    {"key": "balanced", "label": "Balanced", "description": "Mistral Small — most checks",
     "prefixes": ["mistral-small"], "default": "mistral-small-latest", "est_seconds": 3},
    {"key": "powerful", "label": "Powerful", "description": "Mistral Large — hard judgment, long documents",
     "prefixes": ["mistral-large", "mistral-medium"], "default": "mistral-large-latest", "est_seconds": 8},
    {"key": "reasoning", "label": "Reasoning", "description": "Magistral — multi-step logic, dates and maths",
     "prefixes": ["magistral-"], "default": "magistral-small-latest", "est_seconds": 6},
]
MODEL_CLASS_BY_KEY = {c["key"]: c for c in MODEL_CLASSES}

MAX_NODES = 12
MAX_VALIDATION_RULES = 25
MAX_RULES = 15
MAX_AI_CHECKS = 5

_SAFE_ID = re.compile(r"^[A-Za-z0-9_\-]{1,64}$")
_FIELD_RE = re.compile(r"^[A-Za-z0-9_.\- ]{1,80}$")


# ── Normalisation ────────────────────────────────────────────────────────────

def _clip(value, limit: int) -> str:
    return str(value or "").strip()[:limit]


def _norm_rule(raw: dict) -> dict:
    if not isinstance(raw, dict):
        raise ValueError("A rule must be an object.")
    field = _clip(raw.get("field"), 80)
    op = _clip(raw.get("op"), 20)
    if not field or not _FIELD_RE.match(field):
        raise ValueError(f"Rule has an invalid field name: {field!r}")
    if op not in OP_KEYS:
        raise ValueError(f"Rule on '{field}' has an unknown operator: {op!r}")
    value = _clip(raw.get("value"), 300)
    if op != "matches" and len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"`":
        value = value[1:-1].strip()      # 'driving licence' → driving licence
    if op == "matches" and value:
        try:
            re.compile(value)
        except re.error as e:
            raise ValueError(f"Rule on '{field}': the pattern is not valid ({e}).")
    needs_value = next(o["needs_value"] for o in OPERATORS if o["key"] == op)
    if needs_value and value == "":
        raise ValueError(f"Rule on '{field}' ({OP_LABEL[op]}) needs a value.")
    kind = OP_VALUE_KIND.get(op, "text")
    if kind == "field" and not _FIELD_RE.match(value):
        raise ValueError(f"Rule on '{field}': {value!r} is not a field name.")
    if kind == "fields":
        parts = rule_value_fields({"op": op, "value": value})
        if not parts or any(not _FIELD_RE.match(p) for p in parts):
            raise ValueError(f"Rule on '{field}': list the fields to add up, separated by commas.")
        value = ", ".join(parts)
    if kind == "date" and _resolve_date_value(value) is None:
        raise ValueError(f"Rule on '{field}': {value!r} is not a date (use YYYY-MM-DD, today, today+30 or today-30).")
    if kind == "number" and _to_number(value) is None:
        raise ValueError(f"Rule on '{field}': {value!r} is not a number.")
    return {"field": field, "op": op, "value": value, "label": _clip(raw.get("label"), 160)}


def _norm_ai_check(raw: dict) -> dict:
    if not isinstance(raw, dict):
        raise ValueError("An AI check must be an object.")
    instruction = _clip(raw.get("instruction"), 2000)
    if not instruction:
        raise ValueError("An AI check needs an instruction.")
    when = raw.get("when")
    when = _norm_rule(when) if isinstance(when, dict) and when.get("field") else None
    reads = [_clip(f, 80) for f in (raw.get("reads") or []) if _clip(f, 80)][:30]
    return {
        "label": _clip(raw.get("label"), 160) or instruction[:80],
        "instruction": instruction,
        "when": when,
        "reads": reads,
        "reads_image": bool(raw.get("reads_image")),
    }


def normalize_node(raw: dict) -> dict:
    """Validate one node definition and fill defaults."""
    if not isinstance(raw, dict):
        raise ValueError("A custom step must be an object.")
    node_id = _clip(raw.get("id"), 64) or f"node_{uuid.uuid4().hex[:10]}"
    if not _SAFE_ID.match(node_id):
        raise ValueError(f"Invalid step id: {node_id!r}")
    name = _clip(raw.get("name"), 80)
    if not name:
        raise ValueError("Every custom step needs a name.")
    zone = _clip(raw.get("zone"), 40)
    if zone not in ZONE_BY_KEY:
        raise ValueError(f"'{name}': unknown slot {zone!r}.")
    on_fail = _clip(raw.get("on_fail"), 10) or "review"
    if on_fail not in ON_FAIL:
        raise ValueError(f"'{name}': on failure must be one of {', '.join(ON_FAIL)}.")
    model_class = _clip(raw.get("model_class"), 20) or "auto"
    if model_class not in MODEL_CLASS_BY_KEY:
        raise ValueError(f"'{name}': unknown model class {model_class!r}.")
    effort = _clip(raw.get("reasoning_effort"), 10).lower()
    if effort in ("default", "auto"):
        effort = ""
    if effort and effort not in ("none", "minimal", "low", "medium", "high", "xhigh"):
        raise ValueError(f"'{name}': invalid reasoning level {effort!r}.")

    plan = raw.get("plan") or {}
    rules = [_norm_rule(r) for r in (plan.get("rules") or [])]
    checks = [_norm_ai_check(c) for c in (plan.get("ai_checks") or [])]
    if len(rules) > MAX_RULES:
        raise ValueError(f"'{name}': at most {MAX_RULES} rules per step.")
    if len(checks) > MAX_AI_CHECKS:
        raise ValueError(f"'{name}': at most {MAX_AI_CHECKS} AI checks per step.")

    applies_to = sorted({_clip(t, 80).lower() for t in (raw.get("applies_to") or []) if _clip(t, 80)})

    return {
        "id": node_id,
        "name": name,
        "description": _clip(raw.get("description"), 4000),
        "zone": zone,
        "enabled": bool(raw.get("enabled", True)),
        "applies_to": applies_to,          # [] = every document type
        "on_fail": on_fail,
        "model_class": model_class,
        "model": _clip(raw.get("model"), 128),
        "reasoning_effort": effort,
        "plan": {
            "rules": rules,
            "ai_checks": checks,
            "summary": _clip(plan.get("summary"), 600),
        },
        "updated_at": _clip(raw.get("updated_at"), 40) or datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }


def node_kind(node: dict) -> str:
    """'no_ai', 'ai' or 'hybrid' — derived from the plan, never chosen."""
    plan = node.get("plan") or {}
    has_rules, has_ai = bool(plan.get("rules")), bool(plan.get("ai_checks"))
    if has_ai and has_rules:
        return "hybrid"
    return "ai" if has_ai else "no_ai"


def normalize_nodes(raw_nodes) -> list[dict]:
    if raw_nodes in (None, ""):
        return []
    if not isinstance(raw_nodes, list):
        raise ValueError("custom_nodes must be a list.")
    nodes = [normalize_node(n) for n in raw_nodes]
    for n in nodes:
        if n["zone"] == VALIDATION_ZONE_KEY:
            raise ValueError(f"'{n['name']}': validation rules are saved under validation_rules, not as custom steps.")
    if len(nodes) > MAX_NODES:
        raise ValueError(f"At most {MAX_NODES} custom steps per pipeline.")
    seen = set()
    for n in nodes:
        if n["id"] in seen:
            raise ValueError(f"Duplicate step id {n['id']!r}.")
        seen.add(n["id"])
        problems = check_node_fields(n)
        if problems:
            raise ValueError(f"'{n['name']}': {problems[0]}")
    return nodes


def check_node_fields(node: dict) -> list[str]:
    """Slot rules the canvas also shows: what a node may read where it sits."""
    zone = ZONE_BY_KEY[node["zone"]]
    issues = []
    def usable(field: str) -> bool:
        if field in SYSTEM_FIELDS:
            return node["zone"] in SYSTEM_FIELDS[field]["zones"]
        return "fields" in zone["reads"]
    plan = node["plan"]
    if not plan["rules"] and not plan["ai_checks"]:
        issues.append("Add at least one rule or AI check — build the plan from the description.")
    for r in plan["rules"]:
        for f in [r["field"], *rule_value_fields(r)]:
            if not usable(f):
                issues.append(f"'{f}' is not available in the '{zone['label']}' slot.")
    for c in plan["ai_checks"]:
        if c["when"] and not usable(c["when"]["field"]):
            issues.append(f"'{c['when']['field']}' is not available in the '{zone['label']}' slot.")
        if c["reads"] and "fields" not in zone["reads"]:
            issues.append(f"Fields are not extracted yet in the '{zone['label']}' slot.")
    return issues


# ── Rule evaluation ──────────────────────────────────────────────────────────

_NUM_CLEAN = re.compile(r"[,\s₹$€£%]|rs\.?|inr", re.I)


def _to_number(value):
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    try:
        return float(_NUM_CLEAN.sub("", str(value)))
    except (TypeError, ValueError):
        return None


def rule_value_fields(rule: dict) -> list[str]:
    """Field keys a rule reads through its *value* (field-to-field and sum rules)."""
    kind = OP_VALUE_KIND.get(rule.get("op"), "text")
    value = str(rule.get("value") or "").strip()
    if kind == "field":
        return [value] if value else []
    if kind == "fields":
        return [p.strip() for p in re.split(r"[,+]", value) if p.strip()]
    return []


# Indian documents write dates day-first; these are tried in order.
_DATE_FORMATS = (
    "%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y", "%d.%m.%Y", "%d/%m/%y", "%d-%m-%y",
    "%Y/%m/%d", "%d %b %Y", "%d %B %Y", "%d-%b-%Y", "%d-%B-%Y", "%d %b, %Y",
    "%b %d, %Y", "%B %d, %Y", "%b %d %Y", "%B %d %Y", "%d%b%Y",
)
_RELATIVE_DAY = re.compile(r"^today\s*(?:([+-])\s*(\d{1,5}))?$", re.I)


def _to_date(value):
    """A date from a field value, or None. Day-first for ambiguous forms."""
    from datetime import date as _date, datetime as _dt
    if isinstance(value, _dt):
        return value.date()
    if isinstance(value, _date):
        return value
    if value is None or isinstance(value, (bool, int, float, dict, list)):
        return None
    text = str(value).strip()
    if not text or not re.search(r"\d", text):
        return None
    text = re.sub(r"(\d)(st|nd|rd|th)\b", r"\1", text, flags=re.I)   # 1st, 22nd …
    candidates = [text, text.split("T")[0], text.split(" ")[0]]
    for cand in candidates:
        for fmt in _DATE_FORMATS:
            try:
                return _dt.strptime(cand, fmt).date()
            except ValueError:
                continue
    try:
        from dateutil import parser as _p   # python-dateutil ships with the backend
        return _p.parse(text, dayfirst=True, fuzzy=False).date()
    except Exception:
        return None


def _today():
    from datetime import date as _date
    return _date.today()


def _resolve_date_value(value):
    """A rule's date value: YYYY-MM-DD (or any date form), 'today', 'today+N', 'today-N'."""
    from datetime import timedelta
    text = str(value or "").strip()
    m = _RELATIVE_DAY.match(text)
    if m:
        days = int(m.group(2) or 0)
        return _today() + timedelta(days=days if m.group(1) != "-" else -days)
    return _to_date(text)


def _age_on(dob, today) -> int:
    return today.year - dob.year - ((today.month, today.day) < (dob.month, dob.day))


def _compare(a, b, op: str) -> bool:
    return {"gt": a > b, "gte": a >= b, "lt": a < b, "lte": a <= b, "eq": a == b, "neq": a != b}[op]


_TEXT_SEP = re.compile(r"[^0-9a-z]+")


def _norm_text(value) -> str:
    """
    Text for comparing. Only letters and digits count: case, accents, spaces,
    underscores, hyphens and punctuation don't —
    "driving licence" == "driving_licence" == "Driving-Licence",
    "Mobilité" == "mobilite", "Mark K. Wilson" == "mark k wilson".
    """
    import unicodedata
    text = unicodedata.normalize("NFKD", str(value))
    text = "".join(ch for ch in text if not unicodedata.combining(ch)).lower()
    return _TEXT_SEP.sub(" ", text).strip()


def _same_doc_type(a, b) -> bool:
    """Document types match on letters and digits, tolerating a small spelling
    difference ("driving license" / "driving_licence")."""
    from difflib import SequenceMatcher
    x, y = _norm_text(a), _norm_text(b)
    return x == y or (bool(x) and bool(y) and SequenceMatcher(None, x, y).ratio() >= 0.9)


def _lookup(ctx: dict, field: str):
    if field in ctx.get("system", {}):
        return ctx["system"][field]
    fields = ctx.get("fields") or {}
    if field in fields:
        return fields[field]
    lowered = {str(k).lower(): v for k, v in fields.items()}
    if field.lower() in lowered:
        return lowered[field.lower()]
    # "date_of_expiry" also finds "Date of Expiry" / "date-of-expiry".
    wanted = _norm_text(field)
    for k, v in fields.items():
        if _norm_text(k) == wanted:
            return v
    return None


def _is_empty(v) -> bool:
    return v is None or (isinstance(v, (str, list, dict)) and len(v) == 0) or (isinstance(v, str) and not v.strip())


def evaluate_rule(rule: dict, ctx: dict) -> tuple[bool, str]:
    """(passed, explanation). Never raises."""
    field, op, expected = rule["field"], rule["op"], rule.get("value", "")
    actual = _lookup(ctx, field)
    shown = "empty" if _is_empty(actual) else repr(actual if not isinstance(actual, str) else actual.strip())[:80]
    try:
        if op == "exists":
            ok = not _is_empty(actual)
        elif op == "not_exists":
            ok = _is_empty(actual)
        elif _is_empty(actual):
            ok = False
        elif field == "doc_type" and op in ("equals", "not_equals", "in_list"):
            options = [o for o in expected.split(",") if o.strip()] if op == "in_list" else [expected]
            hit = any(_same_doc_type(actual, o) for o in options)
            ok = not hit if op == "not_equals" else hit
        elif op in ("equals", "not_equals"):
            a = _to_number(actual); b = _to_number(expected)
            if a is not None and b is not None:
                same = a == b
            else:
                da, db = _to_date(actual), _to_date(expected)
                # Same date written two ways ("2031-06-10" / "10/06/2031") is equal.
                same = (da == db) if (da is not None and db is not None) else _norm_text(actual) == _norm_text(expected)
            ok = same if op == "equals" else not same
        elif op in ("contains", "not_contains"):
            has = _norm_text(expected) in _norm_text(actual)
            ok = has if op == "contains" else not has
        elif op == "matches":
            ok = re.fullmatch(expected, str(actual).strip()) is not None
        elif op in ("gt", "gte", "lt", "lte"):
            a, b = _to_number(actual), _to_number(expected)
            if a is None or b is None:
                return False, f"{field} is {shown}, which is not a number"
            ok = {"gt": a > b, "gte": a >= b, "lt": a < b, "lte": a <= b}[op]
        elif op == "length_eq":
            ok = len(str(actual).strip()) == int(_to_number(expected) or -1)
        elif op == "in_list":
            options = [_norm_text(o) for o in expected.split(",") if o.strip()]
            ok = _norm_text(actual) in options
        elif op in FIELD_OPS:
            other_key = expected.strip()
            other = _lookup(ctx, other_key)
            if _is_empty(other):
                return False, f"{field} is {shown}, but {other_key} is empty"
            base = op[:-len("_field")]
            other_shown = repr(other if not isinstance(other, str) else other.strip())[:80]
            a, b = _to_number(actual), _to_number(other)
            if a is None or b is None:
                a, b = _to_date(actual), _to_date(other)
            if a is None or b is None:
                if base in ("eq", "neq"):
                    same = _norm_text(actual) == _norm_text(other)
                    ok = same if base == "eq" else not same
                else:
                    return False, f"{field} is {shown} and {other_key} is {other_shown} — not two numbers or two dates"
            else:
                ok = _compare(a, b, base)
            rule_text = rule.get("label") or f"{field} {_OP_SHORT[op]} {other_key}"
            return ok, f"{rule_text} — {field} is {shown}, {other_key} is {other_shown}"
        elif op == "sum_of_fields":
            a = _to_number(actual)
            if a is None:
                return False, f"{field} is {shown}, which is not a number"
            total, parts = 0.0, []
            for key in rule_value_fields(rule):
                v = _lookup(ctx, key)
                if _is_empty(v):
                    parts.append(f"{key}=0 (empty)")
                    continue
                n = _to_number(v)
                if n is None:
                    return False, f"{key} is {v!r}, which is not a number"
                total += n
                parts.append(f"{key}={n:g}")
            ok = abs(a - total) <= 1.0
            rule_text = rule.get("label") or f"{field} {_OP_SHORT[op]} {expected}"
            return ok, f"{rule_text} — {field} is {a:g}, sum is {total:g} ({', '.join(parts)})"
        elif op == "is_date":
            ok = _to_date(actual) is not None
        elif op in ("date_before", "date_after"):
            d, limit = _to_date(actual), _resolve_date_value(expected)
            if d is None:
                return False, f"{field} is {shown}, which is not a date"
            if limit is None:
                return False, f"{expected!r} is not a date"
            ok = d < limit if op == "date_before" else d > limit
            rule_text = rule.get("label") or f"{field} {_OP_SHORT[op]} {expected}"
            return ok, f"{rule_text} — {field} is {d.isoformat()}, limit is {limit.isoformat()}"
        elif op in ("age_at_least", "age_at_most"):
            dob, years = _to_date(actual), _to_number(expected)
            if dob is None:
                return False, f"{field} is {shown}, which is not a date"
            if years is None:
                return False, f"{expected!r} is not a number"
            age = _age_on(dob, _today())
            ok = age >= years if op == "age_at_least" else age <= years
            rule_text = rule.get("label") or f"{field} {_OP_SHORT[op]} {expected}"
            return ok, f"{rule_text} — age is {age}"
        else:
            return False, f"unknown operator {op}"
    except Exception as e:  # bad regex at run time, odd values …
        return False, f"could not evaluate ({e})"
    rule_text = rule.get("label") or f"{field} {OP_LABEL.get(op, op)}{(' ' + expected) if expected else ''}"
    # On a failure, say what was expected too — "doc_type is 'invoice'" alone
    # does not tell a reviewer what the rule wanted.
    wanted = f" (expected {OP_LABEL.get(op, op)} {expected!r})" if (not ok and expected) else ""
    return ok, f"{rule_text} — {field} is {shown}{wanted}"


# ── Model resolution ─────────────────────────────────────────────────────────

def resolve_model(node: dict, needs_vision: bool) -> str:
    """
    The concrete model id a node's AI checks call — always one this deployment
    actually serves.

    Order: the node's saved model (if the deployment has it) → a model of the
    node's class (Fast / Balanced / Powerful / Reasoning, matched by family
    prefix) → a model with the capability the class is about (e.g. any
    reasoning model for "Reasoning") → any chat model → LLM_TEXT_MODEL.
    Dedicated deployments often lack whole families (no Ministral, no
    Magistral), so hard-coded defaults alone are not enough.
    """
    from config import settings
    try:
        from platform_core.step_options import list_models
        models, _ = list_models()
    except Exception as e:
        logger.debug(f"[CustomNodes] Model list unavailable: {e}")
        models = []
    chat = [m for m in models if m.get("family") == "llm"
            and (m.get("capabilities") or {}).get("completion_chat", True)
            and (not needs_vision or (m.get("capabilities") or {}).get("vision"))]
    names = {n for m in models for n in [m["id"], *(m.get("aliases") or [])]}

    def pick(cands):
        cands = list(cands)
        latest = [m for m in cands if m["id"].endswith("-latest")]
        return (latest or cands)[0]["id"] if cands else None

    saved = node.get("model")
    if saved and (not models or saved in names):
        return saved
    if saved:
        logger.warning(f"[CustomNodes] Model '{saved}' is not available on this deployment; choosing another")

    cls_key = node.get("model_class") or "auto"
    if cls_key == "auto":
        cls_key = "balanced"
    cls = MODEL_CLASS_BY_KEY.get(cls_key, MODEL_CLASS_BY_KEY["balanced"])
    if not models:
        return cls["default"] or settings.LLM_TEXT_MODEL

    found = pick(m for m in chat if m["id"].startswith(tuple(cls["prefixes"])))
    if found:
        return found
    # The class's family is missing here — substitute by capability.
    fallbacks = {
        "fast": lambda m: m["id"].startswith(("mistral-small", "ministral-")),
        "reasoning": lambda m: (m.get("capabilities") or {}).get("reasoning"),
        "powerful": lambda m: m["id"].startswith(("mistral-large", "mistral-medium")),
        "balanced": lambda m: m["id"].startswith(("mistral-small", "mistral-medium")),
    }
    test = fallbacks.get(cls_key)
    found = pick(m for m in chat if test and test(m)) or pick(chat)
    return found or settings.LLM_TEXT_MODEL


def estimate_seconds(nodes: list[dict]) -> float:
    total = 0.0
    for n in nodes:
        if not n.get("enabled", True):
            continue
        checks = len((n.get("plan") or {}).get("ai_checks") or [])
        total += checks * MODEL_CLASS_BY_KEY.get(n.get("model_class") or "auto", MODEL_CLASSES[0])["est_seconds"]
    return round(total, 1)


# ── Running a node ───────────────────────────────────────────────────────────

AI_CHECK_SYSTEM = (
    "You are one check inside a document-processing pipeline. You receive a "
    "document's data and one instruction. Decide whether the document PASSES "
    "the instruction. Judge only from the data given; if the data needed is "
    "missing, the check fails. Reply with JSON only: "
    '{"passed": true|false, "reason": "<one short sentence>"}'
)


def _prompt_fields(ctx: dict, reads: list[str]) -> dict:
    fields = {k: v for k, v in (ctx.get("fields") or {}).items()
              if k not in IMAGE_KEYS and not (isinstance(v, str) and v.startswith("blob://"))}
    if reads:
        wanted = {r.lower() for r in reads}
        fields = {k: v for k, v in fields.items() if k.lower() in wanted}
    return fields


def _parse_json(text: str) -> dict:
    text = (text or "").strip()
    try:
        return json.loads(text)
    except Exception:
        m = re.search(r"\{.*\}", text, re.S)
        if m:
            return json.loads(m.group(0))
        raise


async def _run_ai_check(node: dict, check: dict, ctx: dict) -> dict:
    from platform_core.step_options import chat_complete_adaptive, extract_text

    needs_vision = bool(check.get("reads_image")) and bool(ctx.get("file_path"))
    model = resolve_model(node, needs_vision)
    payload = {"document_type": ctx.get("doc_type")}
    if "fields" in ZONE_BY_KEY[node["zone"]]["reads"]:
        payload["fields"] = _prompt_fields(ctx, check.get("reads") or [])
    if ctx.get("system", {}).get("confidence_score") is not None and node["zone"] == "before_review":
        payload["validation"] = {
            "confidence_score": ctx["system"].get("confidence_score"),
            "errors": ctx.get("validation_errors") or [],
        }
    text_part = (
        f"Step: {node['name']}\nInstruction: {check['instruction']}\n\n"
        f"Document data (JSON):\n{json.dumps(payload, ensure_ascii=False, default=str)[:12000]}"
    )
    content = text_part
    if needs_vision:
        try:
            from activities.classifier import _build_vision_content_block
            block = _build_vision_content_block(ctx["file_path"], ctx.get("document_id") or "test")
            if block:
                content = [{"type": "text", "text": text_part}, block]
        except Exception as e:
            logger.warning(f"[CustomNodes] Could not attach the page image: {e}")

    started = time.perf_counter()
    resp, used_effort = await chat_complete_adaptive(
        model=model,
        effort=node.get("reasoning_effort") or "",
        messages=[{"role": "system", "content": AI_CHECK_SYSTEM}, {"role": "user", "content": content}],
        response_format={"type": "json_object"},
        temperature=0.0,
        max_tokens=600,
    )
    parsed = _parse_json(extract_text(resp.choices[0].message.content))
    return {
        "passed": bool(parsed.get("passed")),
        "reason": _clip(parsed.get("reason"), 400) or "No reason given.",
        "model": model,
        "reasoning_effort": used_effort or None,
        "seconds": round(time.perf_counter() - started, 2),
    }


def applies(node: dict, doc_type: str | None) -> bool:
    types = node.get("applies_to") or []
    return not types or (doc_type or "").strip().lower() in types


async def run_node(node: dict, ctx: dict) -> dict:
    """
    Run one node. Rules first; AI checks only when still useful.
    Returns {"id", "name", "status": pass|fail|error|skipped, "items": [...], ...}.
    """
    started = time.perf_counter()
    base = {"id": node["id"], "name": node["name"], "zone": node["zone"],
            "kind": node_kind(node), "on_fail": node["on_fail"]}
    if not node.get("enabled", True):
        return {**base, "status": "skipped", "reason": "Step is switched off.", "items": [], "seconds": 0}
    if not applies(node, ctx.get("doc_type")):
        return {**base, "status": "skipped", "reason": f"Does not apply to '{ctx.get('doc_type')}'.", "items": [], "seconds": 0}

    items, failed = [], False
    for rule in node["plan"]["rules"]:
        ok, why = evaluate_rule(rule, ctx)
        items.append({"type": "rule", "label": rule.get("label") or why.split(" — ")[0], "passed": ok, "reason": why})
        failed = failed or not ok

    errored = False
    for check in node["plan"]["ai_checks"]:
        label = check.get("label") or check["instruction"][:80]
        if failed and node["on_fail"] in ("reject", "review"):
            items.append({"type": "ai", "label": label, "passed": None, "reason": "Skipped — a rule already failed."})
            continue
        if check.get("when"):
            cond_ok, cond_why = evaluate_rule(check["when"], ctx)
            if not cond_ok:
                items.append({"type": "ai", "label": label, "passed": None, "reason": f"Not needed — condition not met ({cond_why})."})
                continue
        try:
            res = await _run_ai_check(node, check, ctx)
            items.append({"type": "ai", "label": label, **res})
            failed = failed or not res["passed"]
        except Exception as e:
            logger.error(f"[CustomNodes] '{node['name']}' AI check failed to run: {e}")
            items.append({"type": "ai", "label": label, "passed": False, "reason": f"Could not run: {_clip(e, 300)}"})
            errored = True

    status = "error" if errored else ("fail" if failed else "pass")
    reasons = [i["reason"] for i in items if i.get("passed") is False]
    return {
        **base,
        "status": status,
        "reason": reasons[0] if reasons else "All checks passed.",
        "items": items,
        "seconds": round(time.perf_counter() - started, 2),
    }


_DECISION_RANK = {"pass": 0, "flag": 1, "review": 2, "reject": 3}


async def run_zone(nodes: list[dict], zone: str, ctx: dict) -> dict:
    """
    Run every node in one slot, in canvas order.

    decision: the strictest outcome — reject > review > flag > pass.
    A node that *errors* (model unreachable …) asks for review rather than
    rejecting: a broken check must not silently pass or wrongly reject.
    """
    results, decision, messages = [], "pass", []
    for node in [n for n in nodes if n["zone"] == zone]:
        res = await run_node(node, ctx)
        results.append(res)
        if res["status"] == "fail":
            outcome = node["on_fail"]
        elif res["status"] == "error":
            outcome = "review" if node["on_fail"] != "flag" else "flag"
        else:
            continue
        messages.append(f"{node['name']}: {res['reason']}")
        if _DECISION_RANK[outcome] > _DECISION_RANK[decision]:
            decision = outcome
        if outcome == "reject":
            break  # nothing after a rejection matters
    return {"zone": zone, "decision": decision, "messages": messages, "results": results}


# ── Results storage (per document) ───────────────────────────────────────────

def _results_path(document_id: str) -> str:
    import os
    from config import settings
    if not _SAFE_ID.match(str(document_id)):
        raise ValueError("unsafe document id")
    return os.path.join(settings.STORAGE_DIR, "custom_results", f"{document_id}.json")


def save_zone_result(document_id: str, zone_result: dict) -> None:
    import os
    path = _results_path(document_id)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    data = load_results(document_id)
    data = [z for z in data if z.get("zone") != zone_result["zone"]] + [
        {**zone_result, "at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
    ]
    order = [z["key"] for z in ZONES]
    data.sort(key=lambda z: order.index(z["zone"]) if z["zone"] in order else 99)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, default=str)
    os.replace(tmp, path)


def load_results(document_id: str) -> list[dict]:
    import os
    try:
        path = _results_path(document_id)
    except ValueError:
        return []
    if not os.path.exists(path):
        return []
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, list) else []
    except Exception:
        return []
