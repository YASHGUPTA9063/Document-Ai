"""
Node Builder — turns a customer's plain-English step description into a plan.

    "PAN must be valid. Name should match the applicant. If the amount is over
     10 lakh, double-check the signature."
        ──►  rules:     pan_number matches ^[A-Z]{5}[0-9]{4}[A-Z]$
             ai_checks: name match (judgment)
                        signature check, only when amount > 1000000

The LLM runs once, when the customer clicks "Build plan"; the customer reviews
and edits the result before saving. Mechanical checks become rules (free,
instant, deterministic); only judgment calls become AI checks.

Everything the model returns is validated: unknown fields, operators or
patterns are dropped or turned into AI checks, never saved blindly.
"""

from __future__ import annotations

import json
import logging
import re

from utils.custom_nodes import (
    OPERATORS, SYSTEM_FIELDS, ZONE_BY_KEY, MAX_AI_CHECKS, MAX_RULES,
    _norm_ai_check, _norm_rule, node_kind, rule_value_fields,
)

logger = logging.getLogger(__name__)

BUILDER_MODEL = "mistral-small-latest"

SYSTEM_PROMPT = """You design one validation step for a document-processing pipeline.
Convert the user's description into a JSON plan of RULES and AI CHECKS.

RULES are deterministic and free. Use a rule for anything mechanical:
presence, equality, numeric thresholds, length, allowed values, and formats
(write a regex for formats such as PAN, IFSC, PIN code, phone, email, dates).
AI CHECKS cost time and money. Use one ONLY for judgment that a rule cannot
express (names that may be spelled differently, whether an address is
plausible, whether a photo looks tampered, cross-field reasoning in prose).

Rule operators (op): {operators}
How to write the value for the special operators:
- *_field operators (eq_field, gt_field, lt_field …) compare with ANOTHER field:
  value = that field's key. They work on numbers and on dates
  (e.g. expiry_date gt_field issue_date = "expiry is after issue").
- sum_of_fields: value = the field keys to add, comma separated
  (e.g. total_amount sum_of_fields "subtotal, tax").
- date_before / date_after: value = YYYY-MM-DD, "today", "today+N" or "today-N" days
  (e.g. "not expired" = expiry_date date_after "today").
- age_at_least / age_at_most: the field is a birth date, value = years.
- is_date: the field must hold a valid date (no value).
Fields you may use (use these exact keys, nothing else):
{fields}
An AI check may read the page image only if "image_available" is true: {image_available}.

Return JSON only, exactly this shape:
{{
  "rules": [{{"field": "<key>", "op": "<op>", "value": "<string, empty when not needed>", "label": "<short human label>"}}],
  "ai_checks": [{{"label": "<short label>", "instruction": "<precise yes/no instruction, the check PASSES when it is satisfied>",
                 "reads": ["<field keys it needs>"], "reads_image": false,
                 "when": null or {{"field": "<key>", "op": "<op>", "value": "<string>"}} }}],
  "suggested_class": "fast" | "balanced" | "powerful" | "reasoning",
  "summary": "<one sentence: what this step checks>"
}}
Rules: write each rule so that it PASSES when the document is acceptable.
Use "when" only when the description makes an AI check conditional.
Choose suggested_class: "fast" for one simple judgment, "balanced" by default,
"reasoning" for multi-step logic with dates or numbers, "powerful" for long or
subtle judgment. At most {max_rules} rules and {max_ai} AI checks."""


def known_doc_types() -> list[str]:
    """Every document-type key the classifier can return or a template exists for."""
    keys: set[str] = set()
    try:
        from tools.classifier import get_supported_doc_types
        keys.update(get_supported_doc_types().keys())
    except Exception as e:
        logger.debug(f"[NodeBuilder] Classification types unavailable: {e}")
    try:
        from utils.templates import load_templates
        keys.update(k.strip().lower().replace(" ", "_") for k in (load_templates() or {}))
    except Exception as e:
        logger.debug(f"[NodeBuilder] Templates unavailable: {e}")
    return sorted(k for k in keys if k)


def _snap_doc_type(value: str, types: list[str]) -> str | None:
    """The configured document-type key a written value means, or None."""
    from difflib import SequenceMatcher
    from utils.custom_nodes import _norm_text
    want = _norm_text(value)
    if not want:
        return None
    for t in types:
        if _norm_text(t) == want:
            return t
    best, score = None, 0.0
    for t in types:
        r = SequenceMatcher(None, want, _norm_text(t)).ratio()
        if r > score:
            best, score = t, r
    return best if score >= 0.8 else None


def available_fields(zone: str, doc_types: list[str]) -> list[dict]:
    """Field keys a node in this slot can use, for the given document types."""
    zone_def = ZONE_BY_KEY[zone]
    types = known_doc_types()
    out = [
        {"key": k, "label": v["label"], "type": "system",
         **({"description": "use one of these exact values: " + ", ".join(types)} if k == "doc_type" and types else {})}
        for k, v in SYSTEM_FIELDS.items() if zone in v["zones"]
    ]
    if "fields" not in zone_def["reads"]:
        return out
    from utils.templates import load_templates
    templates = load_templates() or {}
    wanted = {t.lower() for t in doc_types}
    seen = {f["key"] for f in out}
    for name, tpl in templates.items():
        norm = name.strip().lower().replace(" ", "_")
        if wanted and norm not in wanted and name.lower() not in wanted:
            continue
        for f in (tpl.get("fields") or []):
            if not isinstance(f, dict):
                continue
            key = f.get("key") or f.get("name")
            if not key or key in seen or key in ("signature_image", "photo_image"):
                continue
            seen.add(key)
            out.append({
                "key": key, "label": f.get("label") or key.replace("_", " ").title(),
                "type": f.get("type") or "Text", "description": (f.get("description") or "")[:160],
                "required": bool(f.get("required")),
            })
    return out


def _fallback_plan(description: str, image_ok: bool) -> dict:
    return {
        "rules": [],
        "ai_checks": [{"label": "Check", "instruction": description.strip()[:2000],
                       "reads": [], "reads_image": False, "when": None}],
        "suggested_class": "balanced",
        "summary": description.strip()[:200],
    }


_DOC_TYPE_TEXT_OPS = {"equals", "not_equals", "in_list", "contains", "not_contains"}


def _snap_doc_type_rule(rule: dict, doc_types: list[str], notes: list[str]) -> dict:
    """
    Make a document-type rule use the exact keys the classifier writes, so a
    rule written as "driving licence" or "Driving License" can never miss
    "driving_licence" because of spelling.
    """
    if rule["field"] != "doc_type" or rule["op"] not in _DOC_TYPE_TEXT_OPS or not doc_types:
        return rule
    parts = [p.strip() for p in rule["value"].split(",")] if rule["op"] == "in_list" else [rule["value"]]
    snapped, all_known = [], True
    for p in parts:
        key = _snap_doc_type(p, doc_types)
        if key is None:
            all_known = False
            notes.append(f"'{p}' is not one of your document types ({', '.join(doc_types)}) — check this rule.")
            snapped.append(p)
        else:
            snapped.append(key)
    op = rule["op"]
    if all_known:  # a known type is an exact value, so "contains" means "is"
        op = {"contains": "equals", "not_contains": "not_equals"}.get(op, op)
    return {**rule, "op": op, "value": ", ".join(snapped)}


def _sanitise(raw: dict, allowed: set[str], image_ok: bool, description: str,
              doc_types: list[str] | None = None) -> tuple[dict, list[str]]:
    notes: list[str] = []
    rules, checks = [], []
    for r in (raw.get("rules") or [])[:MAX_RULES]:
        try:
            rule = _norm_rule(r)
        except ValueError as e:
            notes.append(f"Dropped a rule: {e}")
            continue
        rule = _snap_doc_type_rule(rule, doc_types or [], notes)
        unknown = [f for f in [rule["field"], *rule_value_fields(rule)] if f not in allowed]
        if unknown:
            # The model named a field this slot doesn't have — keep the intent as an AI check.
            checks.append({"label": rule["label"] or f"Check {rule['field']}",
                           "instruction": rule["label"] or f"{rule['field']} {rule['op']} {rule['value']}",
                           "reads": [], "reads_image": False, "when": None})
            notes.append(f"'{unknown[0]}' is not a known field here — turned into an AI check.")
            continue
        rules.append(rule)
    for c in (raw.get("ai_checks") or [])[:MAX_AI_CHECKS]:
        if not isinstance(c, dict):
            continue
        c = dict(c)
        c["reads"] = [f for f in (c.get("reads") or []) if f in allowed]
        if c.get("reads_image") and not image_ok:
            c["reads_image"] = False
        w = c.get("when")
        if isinstance(w, dict) and w.get("field") not in allowed:
            notes.append("Dropped a condition on an unknown field.")
            c["when"] = None
        try:
            checks.append(_norm_ai_check(c))
        except ValueError as e:
            notes.append(f"Dropped an AI check: {e}")
    checks = checks[:MAX_AI_CHECKS]
    if not rules and not checks:
        return _fallback_plan(description, image_ok), notes + ["Nothing usable came back — kept the description as one AI check."]
    suggested = raw.get("suggested_class")
    if suggested not in ("fast", "balanced", "powerful", "reasoning"):
        suggested = "balanced"
    if not checks:
        suggested = "auto"  # no AI at all — the model choice is moot
    return {
        "rules": rules,
        "ai_checks": checks,
        "suggested_class": suggested,
        "summary": str(raw.get("summary") or "")[:600],
    }, notes


async def compile_plan(name: str, description: str, zone: str, doc_types: list[str]) -> dict:
    """Description → validated plan. Never raises for model problems: falls back to one AI check."""
    if zone not in ZONE_BY_KEY:
        raise ValueError(f"Unknown slot {zone!r}.")
    description = (description or "").strip()
    if len(description) < 5:
        raise ValueError("Describe what this step should check.")
    zone_def = ZONE_BY_KEY[zone]
    image_ok = "image" in zone_def["reads"]
    fields = available_fields(zone, doc_types)
    allowed = {f["key"] for f in fields}

    prompt = SYSTEM_PROMPT.format(
        operators=", ".join(f"{o['key']} ({o['label']})" for o in OPERATORS),
        fields="\n".join(f"- {f['key']}: {f.get('label', '')} {('— ' + f['description']) if f.get('description') else ''}".rstrip()
                         for f in fields) or "- (none — only document type)",
        image_available=str(image_ok).lower(),
        max_rules=MAX_RULES, max_ai=MAX_AI_CHECKS,
    )
    user = f"Step name: {name or 'Custom step'}\nDescription: {description}"

    notes: list[str] = []
    try:
        from platform_core.step_options import chat_complete_adaptive, extract_text
        resp, _ = await chat_complete_adaptive(
            model=BUILDER_MODEL,
            messages=[{"role": "system", "content": prompt}, {"role": "user", "content": user}],
            response_format={"type": "json_object"},
            temperature=0.0,
            max_tokens=1500,
        )
        text = extract_text(resp.choices[0].message.content).strip()
        try:
            raw = json.loads(text)
        except json.JSONDecodeError:
            m = re.search(r"\{.*\}", text, re.S)
            raw = json.loads(m.group(0)) if m else {}
        plan, notes = _sanitise(raw if isinstance(raw, dict) else {}, allowed, image_ok, description,
                                known_doc_types())
    except Exception as e:
        logger.warning(f"[NodeBuilder] Model unavailable, using a single AI check: {e}")
        plan = _fallback_plan(description, image_ok)
        notes = [f"The plan builder could not reach the model ({str(e)[:160]}) — kept the description as one AI check. You can edit it."]

    kind = node_kind({"plan": plan})
    return {"plan": plan, "kind": kind, "notes": notes, "fields": fields}
