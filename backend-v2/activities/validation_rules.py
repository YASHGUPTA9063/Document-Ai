"""
Customer validation rules - workflow activity (part of Step 5, Validation).

Runs the validation rules frozen into the document's pipeline snapshot against
the validated fields. See utils/validation_rules.py for the rule model.

Returns a compact decision only; the full per-rule results go to
storage/custom_results/<document_id>.json (zone "validation"), next to the
custom-step results, where the Extraction page shows them.
"""

import logging

import mistralai.workflows as workflows

logger = logging.getLogger(__name__)

MAX_MESSAGES = 20


@workflows.activity()
async def validation_rules_activity(
    document_id: str,
    file_path: str,
    doc_type: str,
    fields: dict = None,
) -> dict:
    from utils.custom_nodes import save_zone_result
    from utils.validation_rules import build_context, run_validation_rules, validation_rules_for

    rules = validation_rules_for(document_id)
    if not rules:
        return {"decision": "pass", "errors": [], "warnings": [], "ran": 0}

    ctx = build_context(document_id, file_path, doc_type, fields)
    result = await run_validation_rules(rules, ctx)

    try:
        save_zone_result(document_id, {
            "zone": result["zone"],
            "decision": result["decision"],
            "messages": result["messages"],
            "results": result["results"],
        })
    except Exception as e:
        logger.warning(f"[Document {document_id}] Could not save validation rule results: {e}")

    ran = sum(1 for r in result["results"] if r.get("status") != "skipped")
    logger.info(
        f"[Document {document_id}] Validation rules: {ran} ran, decision={result['decision']}, "
        f"{len(result['errors'])} error(s), {len(result['warnings'])} warning(s)"
    )
    return {
        "decision": result["decision"],
        "errors": result["errors"][:MAX_MESSAGES],
        "warnings": result["warnings"][:MAX_MESSAGES],
        "ran": ran,
    }
