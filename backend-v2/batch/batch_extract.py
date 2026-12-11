"""
batch_extract.py
────────────────
Phase 3 — Batch Extraction via /v1/chat/completions.

Pre-runs OCR (Phase 1 results) and template metadata lookup locally,
then embeds everything into the prompt for a single LLM call per document.
"""

import json
import logging
from config import settings
from tools.extractor import (
    get_template_fields,
    get_template_metadata,
    build_json_schema_from_fields,
    build_ocr_prompt_from_fields,
)
from utils.norm_config import build_normalization_rules_prompt
from batch.batch_helper import MistralBatchHelper

logger = logging.getLogger(__name__)

# Inlined from agents_config.py — GENERAL_EXTRACTOR_AGENT_ID system prompt
EXTRACTOR_SYSTEM_PROMPT = (
    "You are the General Extractor Agent. Your responsibility is to extract "
    "structured fields from documents based on their classification.\n\n"
    "You will receive OCR text and a field schema. Extract the fields as instructed.\n\n"
    "Based on the content, compile and return a JSON object with exactly two keys:\n"
    "- raw_extracted: A dictionary containing the raw, unformatted key-value pairs "
    "matching the target schema.\n"
    "- normalized_extracted: A dictionary containing the normalized/cleaned key-value "
    "pairs (e.g. standardized date strings, uppercase codes, normalized amounts).\n\n"
    "Ensure your final response is returned as a valid JSON object."
)

# The two-step system prompt from platform_core/prompts/extractor_two_step_system.md
TWO_STEP_SYSTEM_PROMPT = (
    "You are a document data extraction specialist. Extract fields exactly as written "
    "in the document. If a required field is not present, return empty string. If an "
    "optional field is not present, return null. Never omit a field."
)


def prepare_extract_requests(
    documents: list[dict],
    ocr_results: dict,
    classify_results: dict,
) -> list[dict]:
    """
    Build /v1/chat/completions batch requests for extraction.

    Two extraction modes match the existing workflow:
    - 'two_step' (default): Uses the two-step extraction prompt with json_schema
      structured output for field-level control.
    - 'ocr_only': Would have used OCR annotation, but in batch we always use two-step
      since batch OCR doesn't support annotation. Falls through to two-step.
    """
    normalization_rules = build_normalization_rules_prompt()
    requests = []

    for doc in documents:
        doc_id = str(doc["document_id"])
        ocr = ocr_results.get(doc_id, {})
        raw_text = ocr.get("raw_text", "")
        classify = classify_results.get(doc_id, {})
        doc_type = classify.get("doc_type", "others")

        if not raw_text:
            logger.warning(f"[{doc_id}] No OCR text — skipping extraction")
            continue

        fields_list = get_template_fields(doc_type)
        schema = build_json_schema_from_fields(fields_list)
        fields_prompt = build_ocr_prompt_from_fields(fields_list)

        user_msg = (
            f"Document type: {doc_type}\n\n"
            f"{fields_prompt}\n\n"
            f"Apply these standard normalization rules to the extracted fields:\n"
            f"{normalization_rules}\n\n"
            f"--- DOCUMENT TEXT ---\n{raw_text}\n--- END ---"
        )

        requests.append({
            "custom_id": doc_id,
            "body": {
                "model": "mistral-large-latest",
                "temperature": settings.LLM_TEMPERATURE,
                "max_tokens": settings.LLM_MAX_TOKENS,
                "response_format": schema,
                "messages": [
                    {"role": "system", "content": TWO_STEP_SYSTEM_PROMPT},
                    {"role": "user", "content": user_msg},
                ],
            },
        })

    return requests


def _parse_extract_result(result: dict, doc_id: str, ocr_results: dict, classify_results: dict) -> dict:
    """Parse a single extraction batch result."""
    body = result.get("body", result.get("response", {}))
    choices = body.get("choices", [])
    if not choices:
        return {"fields": {}, "raw_extracted": {}, "confidence": 0.0, "field_confidences": {}}

    content = choices[0].get("message", {}).get("content", "")
    try:
        parsed = json.loads(content)
    except Exception:
        logger.error(f"[{doc_id}] Failed to parse extraction JSON: {content[:200]}")
        return {"fields": {}, "raw_extracted": {}, "confidence": 0.0, "field_confidences": {}}

    # The two-step extraction returns flat fields (not raw_extracted/normalized_extracted)
    # because we use json_schema structured output. Both raw and normalized are the same.
    raw_extracted = parsed
    normalized_extracted = dict(parsed)

    # Post-process rate fields
    from activities.extractor import _normalize_rate_fields
    normalized_extracted = _normalize_rate_fields(normalized_extracted, raw_extracted)

    # Compute field confidences from OCR word scores
    ocr = ocr_results.get(doc_id, {})
    word_confidence_scores = ocr.get("word_confidence_scores", [])
    from activities.extractor import _compute_confidences_recursive
    field_confidences = _compute_confidences_recursive(normalized_extracted, word_confidence_scores)

    # Enforce template fields
    doc_type = classify_results.get(doc_id, {}).get("doc_type", "others")
    template_fields = get_template_fields(doc_type)
    if template_fields and isinstance(template_fields, list):
        allowed_keys = set(
            (f.get("key") or f.get("name") or str(f)) if isinstance(f, dict) else str(f)
            for f in template_fields
        )
        for k in list(normalized_extracted.keys()):
            if k not in allowed_keys:
                normalized_extracted.pop(k, None)

    return {
        "fields": normalized_extracted,
        "raw_extracted": raw_extracted,
        "confidence": ocr.get("confidence", 0.0),
        "field_confidences": field_confidences,
    }


def run_batch_extract(
    documents: list[dict],
    ocr_results: dict,
    classify_results: dict,
) -> dict:
    """
    Extract fields from all documents via Mistral Batch API.
    Returns dict[doc_id -> extract_result].
    """
    requests = prepare_extract_requests(documents, ocr_results, classify_results)
    if not requests:
        return {}

    helper = MistralBatchHelper()
    raw_results = helper.run_batch(
        requests=requests,
        model="mistral-large-latest",
        endpoint="/v1/chat/completions",
        metadata={"phase": "extract"},
    )

    results = {}
    for r in raw_results:
        doc_id = r.get("custom_id")
        if doc_id:
            results[doc_id] = _parse_extract_result(r, doc_id, ocr_results, classify_results)

    logger.info(f"Batch extraction complete: {len(results)} documents")
    return results
