"""
Customer validation rules (utils/validation_rules.py) and the rule operators
they rely on (utils/custom_nodes.py).

Nothing here calls a model: AI checks are replaced with stubs, so the suite
runs offline. Pipeline settings and snapshots are written to a temp directory,
never to the real storage/.
"""

import asyncio
from datetime import date

import pytest

import utils.custom_nodes as cn
import utils.validation_rules as vr


# ── Operators ────────────────────────────────────────────────────────────────

CTX = {
    "fields": {
        "issue_date": "12/03/2020",
        "expiry_date": "11/03/2030",
        "date_of_birth": "30/05/1995",
        "subtotal": "₹1,000",
        "tax": "180",
        "total_amount": "1,180.40",
        "pan_number": "ABCDE1234F",
        "name": "Ravi Kumar",
        "name_on_card": "ravi kumar",
    },
    "system": {"doc_type": "pan_card"},
}


def ev(field, op, value=""):
    return cn.evaluate_rule({"field": field, "op": op, "value": value, "label": ""}, CTX)[0]


@pytest.fixture(autouse=True)
def fixed_today(monkeypatch):
    monkeypatch.setattr(cn, "_today", lambda: date(2026, 12, 7))


def test_field_to_field_dates_and_numbers():
    assert ev("expiry_date", "gt_field", "issue_date") is True
    assert ev("issue_date", "gt_field", "expiry_date") is False
    assert ev("total_amount", "gte_field", "subtotal") is True
    assert ev("name", "eq_field", "name_on_card") is True       # text, case-insensitive
    assert ev("name", "neq_field", "name_on_card") is False
    assert ev("name", "eq_field", "missing_field") is False      # other side empty → fails


def test_dates_relative_to_today():
    assert ev("expiry_date", "date_after", "today") is True
    assert ev("issue_date", "date_after", "today") is False
    assert ev("expiry_date", "date_before", "today+30") is False
    assert ev("issue_date", "date_before", "2021-01-01") is True
    assert ev("date_of_birth", "is_date") is True
    assert ev("name", "is_date") is False


def test_age():
    assert ev("date_of_birth", "age_at_least", "18") is True     # 31 on 2026-12-07
    assert ev("date_of_birth", "age_at_most", "30") is False


def test_sum_of_fields_with_rounding():
    assert ev("total_amount", "sum_of_fields", "subtotal, tax") is True        # 1180.40 vs 1180, within 1
    assert ev("subtotal", "sum_of_fields", "tax") is False


def test_existing_operators_unchanged():
    assert ev("pan_number", "matches", "[A-Z]{5}[0-9]{4}[A-Z]") is True
    assert ev("pan_number", "length_eq", "10") is True
    assert ev("subtotal", "gt", "999") is True


@pytest.mark.parametrize("rule", [
    {"field": "x", "op": "date_before", "value": "tomorrow"},
    {"field": "x", "op": "age_at_least", "value": "abc"},
    {"field": "x", "op": "eq_field", "value": "bad name!"},
    {"field": "x", "op": "sum_of_fields", "value": " , "},
    {"field": "x", "op": "gt_field", "value": ""},
])
def test_bad_rule_values_are_refused(rule):
    with pytest.raises(ValueError):
        cn._norm_rule(rule)


def test_date_parsing_day_first():
    assert cn._to_date("05/03/2024") == date(2024, 3, 5)
    assert cn._to_date("5th March 2024") == date(2024, 3, 5)
    assert cn._to_date("2024-03-05T10:00:00") == date(2024, 3, 5)
    assert cn._to_date("not a date") is None


# ── Rule model ───────────────────────────────────────────────────────────────

def rule(id_, on_fail="review", rules=None, ai=None, enabled=True, applies_to=None):
    return {
        "id": id_, "name": f"Rule {id_}", "description": "test rule", "enabled": enabled,
        "on_fail": on_fail, "applies_to": applies_to or [],
        "plan": {"rules": rules or [], "ai_checks": ai or [], "summary": ""},
    }


def test_rules_normalise_into_the_validation_zone():
    out = vr.normalize_validation_rules([rule("a", rules=[{"field": "pan_number", "op": "exists"}])])
    assert out[0]["zone"] == "validation"
    assert out[0]["on_fail"] == "review"
    assert cn.node_kind(out[0]) == "no_ai"


def test_an_unbuilt_rule_cannot_be_saved():
    with pytest.raises(ValueError):
        vr.normalize_validation_rules([rule("a")])


def test_custom_steps_cannot_use_the_validation_zone():
    node = {**rule("a", rules=[{"field": "pan_number", "op": "exists"}]), "zone": "validation"}
    with pytest.raises(ValueError):
        cn.normalize_nodes([node])


# ── Running ──────────────────────────────────────────────────────────────────

def run(rules, ctx=None):
    normalised = vr.normalize_validation_rules(rules)
    return asyncio.run(vr.run_validation_rules(normalised, ctx or {**CTX, "doc_type": "pan_card"}))


def test_all_pass():
    out = run([rule("a", rules=[{"field": "expiry_date", "op": "gt_field", "value": "issue_date"}])])
    assert out["decision"] == "pass" and not out["errors"] and not out["warnings"]


def test_severity_decides_the_outcome():
    failing = [{"field": "issue_date", "op": "date_after", "value": "today"}]
    out = run([rule("w", "flag", failing), rule("r", "review", failing)])
    assert out["decision"] == "review"
    assert len(out["warnings"]) == 1 and len(out["errors"]) == 1
    assert "Rule w" in out["warnings"][0] and "Rule r" in out["errors"][0]

    out = run([rule("x", "reject", failing), rule("w", "flag", failing)])
    assert out["decision"] == "reject"


def test_disabled_and_other_doc_type_rules_are_skipped():
    failing = [{"field": "issue_date", "op": "date_after", "value": "today"}]
    out = run([rule("off", "reject", failing, enabled=False),
               rule("other", "reject", failing, applies_to=["invoice"])])
    assert out["decision"] == "pass"
    assert {r["status"] for r in out["results"]} == {"skipped"}


def test_a_broken_ai_check_asks_for_review_never_passes_or_rejects(monkeypatch):
    async def boom(*_a, **_k):
        raise RuntimeError("model unreachable")
    monkeypatch.setattr(cn, "_run_ai_check", boom)
    ai = [{"label": "Address plausible", "instruction": "The address looks real", "reads": [], "reads_image": False}]
    out = run([rule("ai", "reject", ai=ai)])
    assert out["decision"] == "review"
    out = run([rule("ai", "flag", ai=ai)])
    assert out["decision"] == "flag"


def test_ai_checks_run_and_are_reported(monkeypatch):
    async def fake(node, check, ctx):
        return {"passed": False, "reason": "Address is a PO box.", "model": "fake", "seconds": 0.0}
    monkeypatch.setattr(cn, "_run_ai_check", fake)
    ai = [{"label": "Address plausible", "instruction": "The address looks real", "reads": [], "reads_image": False}]
    out = run([rule("ai", "review", ai=ai)])
    assert out["decision"] == "review"
    assert "PO box" in out["errors"][0]


def test_a_slow_rule_times_out_into_review(monkeypatch):
    async def slow(*_a, **_k):
        await asyncio.sleep(5)
    monkeypatch.setattr(cn, "_run_ai_check", slow)
    monkeypatch.setattr(vr, "RULE_TIMEOUT_SECONDS", 0.05)
    ai = [{"label": "Slow", "instruction": "x", "reads": [], "reads_image": False}]
    out = run([rule("slow", "reject", ai=ai)])
    assert out["decision"] == "review"
    assert out["results"][0]["status"] == "error"


# ── Pipeline settings and snapshots ──────────────────────────────────────────

@pytest.fixture
def pipeline_tmp(tmp_path, monkeypatch):
    import utils.pipeline_config as pc
    monkeypatch.setattr(pc, "PIPELINE_SETTINGS_FILE", str(tmp_path / "pipeline_settings.json"))
    monkeypatch.setattr(pc, "PIPELINE_RUNS_DIR", str(tmp_path / "pipeline_runs"))
    return pc


def test_rules_are_saved_frozen_per_document_and_flagged_to_the_workflow(pipeline_tmp):
    pc = pipeline_tmp
    saved = pc.save_pipeline_settings({
        **pc.default_config(),
        "validation_rules": [rule("a", rules=[{"field": "pan_number", "op": "exists"}])],
    })
    assert len(saved["validation_rules"]) == 1

    snap = pc.write_snapshot("doc-1")
    assert snap["validation_rules"][0]["id"] == "a"
    assert pc.workflow_input(snap).get("validation_rules") is True
    assert vr.validation_rules_for("doc-1")[0]["id"] == "a"

    # A per-upload config that only covers built-in steps keeps the saved rules.
    snap2 = pc.write_snapshot("doc-2", {"steps": {"validation": {"enabled": False}}})
    assert snap2["validation_rules"][0]["id"] == "a"
    assert pc.workflow_input(snap2)["validation"] is False


def test_saving_other_settings_keeps_the_rules(pipeline_tmp):
    pc = pipeline_tmp
    pc.save_pipeline_settings({**pc.default_config(),
                               "validation_rules": [rule("a", rules=[{"field": "pan_number", "op": "exists"}])]})
    loaded = pc.load_pipeline_settings()
    loaded["steps"]["fraud_check"]["enabled"] = False            # what Settings → Pipeline does
    again = pc.save_pipeline_settings(loaded)
    assert len(again["validation_rules"]) == 1


def test_no_rules_means_no_workflow_flag(pipeline_tmp):
    pc = pipeline_tmp
    snap = pc.write_snapshot("doc-3")
    assert "validation_rules" not in pc.workflow_input(snap)


# ── Rule builder (description → plan) ────────────────────────────────────────

def test_builder_keeps_code_rules_and_turns_unknown_fields_into_ai_checks():
    from utils.node_builder import _sanitise
    raw = {
        "rules": [
            {"field": "expiry_date", "op": "gt_field", "value": "issue_date", "label": "Expiry after issue"},
            {"field": "expiry_date", "op": "gt_field", "value": "no_such_field", "label": "Bad reference"},
        ],
        "ai_checks": [],
        "suggested_class": "fast",
    }
    plan, notes = _sanitise(raw, {"expiry_date", "issue_date", "doc_type"}, True, "desc")
    assert [r["label"] for r in plan["rules"]] == ["Expiry after issue"]
    assert [c["label"] for c in plan["ai_checks"]] == ["Bad reference"]
    assert any("no_such_field" in n for n in notes)


def test_text_compare_ignores_case_spaces_underscores_hyphens():
    # Regression: the builder wrote "driving licence" while the classifier
    # stores "driving_licence", and the rule wrongly failed.
    ctx = {"fields": {}, "system": {"doc_type": "driving_licence"}}
    rule_ = lambda op, v: cn.evaluate_rule({"field": "doc_type", "op": op, "value": v, "label": ""}, ctx)
    assert rule_("equals", "driving licence")[0] is True
    assert rule_("equals", "Driving-Licence")[0] is True
    assert rule_("in_list", "pan card, driving licence")[0] is True
    ok, why = rule_("equals", "invoice")
    assert ok is False and "expected" in why


@pytest.mark.parametrize("written", [
    "driving licence", "driving_licence", "Driving-Licence", "DRIVING LICENCE",
    "driving license", "'driving licence'",
])
def test_document_type_rules_match_however_the_type_is_written(written):
    ctx = {"fields": {}, "system": {"doc_type": "driving_licence"}}
    rule_ = cn._norm_rule({"field": "doc_type", "op": "equals", "value": written})
    assert cn.evaluate_rule(rule_, ctx)[0] is True
    assert cn.evaluate_rule({**rule_, "op": "not_equals"}, ctx)[0] is False


def test_document_type_rules_still_tell_types_apart():
    ctx = {"fields": {}, "system": {"doc_type": "pan_card"}}
    assert cn.evaluate_rule({"field": "doc_type", "op": "equals", "value": "driving licence", "label": ""}, ctx)[0] is False
    assert cn.evaluate_rule({"field": "doc_type", "op": "in_list", "value": "driving licence, pan card", "label": ""}, ctx)[0] is True


def test_text_dates_and_field_names_compare_by_meaning():
    ctx = {"fields": {"Issued By": "SPF Mobilité / FOD Mobiliteit", "Date of Expiry": "10/06/2031",
                      "name": "Mark K. Wilson"}, "system": {}}
    ev_ = lambda f, op, v: cn.evaluate_rule({"field": f, "op": op, "value": v, "label": ""}, ctx)[0]
    assert ev_("issued_by", "contains", "spf mobilite") is True          # accents + key spelling
    assert ev_("date_of_expiry", "equals", "2031-06-10") is True          # same date, other format
    assert ev_("name", "equals", "mark k wilson") is True                 # punctuation
    assert ev_("name", "equals", "mark wilson") is False


def test_builder_snaps_document_types_to_real_keys():
    from utils.node_builder import _sanitise
    raw = {"rules": [
        {"field": "doc_type", "op": "equals", "value": "Driving License", "label": "Licence only"},
        {"field": "doc_type", "op": "in_list", "value": "pan, driving licence", "label": "Two types"},
    ]}
    plan, notes = _sanitise(raw, {"doc_type"}, True, "d", ["driving_licence", "pan_card", "invoice"])
    assert plan["rules"][0]["value"] == "driving_licence"
    assert plan["rules"][1]["value"] == "pan, driving_licence"           # "pan" is not a type → kept, flagged
    assert any("'pan' is not one of your document types" in n for n in notes)
