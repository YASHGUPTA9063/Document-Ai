"""
batch_validate.py
─────────────────
Phase 4 — Batch Validation via /v1/chat/completions.

Pre-runs get_validation_schema (template field lookup) locally and injects
the schema into the prompt. No agent, no tools, no /v1/conversations.
"""

import json
import datetime
import logging
from config import settings
from tools.validator import get_template_fields
from batch.batch_helper import MistralBatchHelper

logger = logging.getLogger(__name__)

# Inlined from agents_config.py — VALIDATOR_AGENT_ID system prompt
VALIDATOR_SYSTEM_PROMPT = (
    "You are a data validation agent. You will receive extracted invoice data in JSON format. "
    "Your job is to validate this data against business rules and correct any obvious OCR "
    "misspellings or formatting errors (e.g., cleaning up vendor names or standardizing addresses).\n\n"
    "Apply the following validation rules:\n"
    "1. `invoice_number`, `invoice_date`, and `total_amount` must not be null.\n"
    "2. The sum of `subtotal` and `tax` should equal `total_amount` (allow for minor rounding differences).\n"
    "3. For each line item, `quantity * unit_price` should roughly equal `total`.\n"
    "4. The sum of all line item totals should equal the `subtotal`.\n"
    "5. Date logic check: Expiration/validation dates must not be prior to the issuing/creation date.\n"
    "6. Amount in Words and Numbers Match: Verify that the amount in numbers and the amount in words "
    "represent the same numerical value. Ignore currency symbols, commas, decimal padding, capitalization, "
    "and common trailing words when comparing.\n\n"
    "You MUST return your response as a valid JSON object matching the following schema exactly:\n"
    "{\n"
    '  "is_valid": <boolean>,\n'
    '  "validation_errors": ["<list of string descriptions of failed rules>"],\n'
    '  "validated_data": {<complete, corrected JSON data>}\n'
    "}"
)


def prepare_validate_requests(
    documents: list[dict],
    extract_results: dict,
    classify_results: dict,
) -> list[dict]:
    """Build /v1/chat/completions batch requests for validation."""
    today = datetime.date.today().isoformat()
    requests = []

    for doc in documents:
        doc_id = str(doc["document_id"])
        extract = extract_results.get(doc_id)
        if not extract:
            continue

        classify = classify_results.get(doc_id, {})
        doc_type = classify.get("doc_type", "others")
        extracted_data = extract.get("fields", {})

        if not extracted_data:
            continue

        # Pre-run the tool: get_validation_schema
        fields_list = get_template_fields(doc_type) or []

        # Strip base64 images to avoid overwhelming the LLM
        prompt_data = {k: v for k, v in extracted_data.items()
                       if k not in ("signature_image", "photo_image")}
        json_data = json.dumps(prompt_data)

        prompt = (
            f"You are the Validator Agent. Today's date is {today}.\n"
            f"We have extracted data from a document of type '{doc_type}'.\n"
            f"Here is the validation schema (field definitions) for this document type:\n"
            f"{json.dumps({'fields': fields_list})}\n\n"
            f"Validate this extracted JSON data against the schema:\n"
            f"{json_data}\n\n"
            f"CRITICAL: If the schema fields list is empty, use your own intelligence to validate "
            f"that the extracted data is logical, consistent, and free of obvious OCR/parsing errors "
            f"for a document of type '{doc_type}'.\n\n"
            f"Output a JSON object matching exactly this schema:\n"
            f'{{"is_valid": bool, "validation_errors": [], "validated_data": {{}}}}\n\n'
            f"IMPORTANT: Do not modify the casing, date formatting, number styles, or custom format rules present in the extracted data. "
            f"Keep the values in 'validated_data' formatted exactly as they are in the extracted data.\n\n"
            f"IMPORTANT: Only flag a field as missing or empty if it is explicitly marked as '\"required\": true' in the schema. "
            f"Do NOT flag optional fields that are empty or null.\n\n"
            f"IMPORTANT: Only include ACTUAL errors or problems in 'validation_errors'. "
            f"Do NOT include passed checks, informational notes, or observations that are not errors.\n\n"
            f"IMPORTANT: The fields 'signature_detected', 'photo_detected', 'signature_image', and 'photo_image' are "
            f"system-injected KYC metadata fields — do NOT validate them."
        )

        requests.append({
            "custom_id": doc_id,
            "body": {
                "model": "mistral-large-latest",
                "temperature": settings.LLM_TEMPERATURE,
                "max_tokens": settings.LLM_MAX_TOKENS,
                "response_format": {"type": "json_object"},
                "messages": [
                    {"role": "system", "content": VALIDATOR_SYSTEM_PROMPT},
                    {"role": "user", "content": prompt},
                ],
            },
        })

    return requests


def _parse_validate_result(
    result: dict,
    doc_id: str,
    extract_results: dict,
    classify_results: dict,
) -> dict:
    """Parse a single validation batch result, including post-processing filters."""
    body = result.get("body", result.get("response", {}))
    choices = body.get("choices", [])
    extracted_data = extract_results.get(doc_id, {}).get("fields", {})
    field_confidences = extract_results.get(doc_id, {}).get("field_confidences", {})
    ocr_confidence = extract_results.get(doc_id, {}).get("confidence", 0.0)

    if not choices:
        return {
            "is_valid": False,
            "confidence_score": ocr_confidence,
            "validation_errors": ["No validation response"],
            "validated_data": extracted_data,
            "field_confidences": field_confidences,
        }

    content = choices[0].get("message", {}).get("content", "")
    try:
        parsed = json.loads(content)
    except Exception:
        logger.error(f"[{doc_id}] Failed to parse validation JSON")
        return {
            "is_valid": False,
            "confidence_score": ocr_confidence,
            "validation_errors": ["Parse error in validation response"],
            "validated_data": extracted_data,
            "field_confidences": field_confidences,
        }

    # ── Strip non-error entries (replicates validator.py logic) ──
    _NON_ERROR_PHRASES = [
        "no issue", "not an error", "is valid", "is consistent",
        "no problem", "looks correct", "no mismatch", "correctly",
        "logically consistent", "passes validation", "no discrepanc",
    ]
    raw_errors = parsed.get("validation_errors", [])
    filtered_errors = [
        e for e in raw_errors
        if not any(phrase in e.lower() for phrase in _NON_ERROR_PHRASES)
    ]

    # ── Schema-aware filter: strip false-positive "required" errors for optional fields ──
    doc_type = classify_results.get(doc_id, {}).get("doc_type", "others")
    template_fields = get_template_fields(doc_type)
    if template_fields and isinstance(template_fields, list):
        field_required = {}
        for f in template_fields:
            if isinstance(f, dict):
                k = f.get("key") or f.get("name")
                if k:
                    field_required[k] = bool(f.get("required"))

        _REQUIRE_PATTERNS = ["is required", "is missing", "is empty", "recommended", "should be provided"]
        schema_filtered = []
        for e in filtered_errors:
            e_lower = e.lower()
            if any(pat in e_lower for pat in _REQUIRE_PATTERNS):
                is_false_positive = False
                for field_key, is_required in field_required.items():
                    if field_key in e_lower or field_key.replace("_", " ") in e_lower:
                        if not is_required:
                            is_false_positive = True
                            break
                if not is_false_positive:
                    schema_filtered.append(e)
            else:
                schema_filtered.append(e)
        filtered_errors = schema_filtered

    parsed["validation_errors"] = filtered_errors
    if not filtered_errors and not parsed.get("is_valid", False):
        parsed["is_valid"] = True

    validated_data = parsed.get("validated_data", extracted_data)

    # Re-inject base64 images that were stripped from the prompt
    for img_key in ("signature_image", "photo_image"):
        if img_key in extracted_data:
            validated_data[img_key] = extracted_data[img_key]

    # Enforce template fields on validated_data
    if template_fields and isinstance(template_fields, list):
        allowed_keys = set(
            (f.get("key") or f.get("name") or str(f)) if isinstance(f, dict) else str(f)
            for f in template_fields
        ) | {"signature_image", "photo_image", "signature_detected", "photo_detected"}
        for k in list(validated_data.keys()):
            if k not in allowed_keys:
                validated_data.pop(k, None)

    # ── Weighted doc score ──
    doc_score = None
    if template_fields and isinstance(template_fields, list) and field_confidences:
        total_weighted = 0.0
        total_weight = 0.0
        for f in template_fields:
            if not isinstance(f, dict):
                continue
            key = f.get("key") or f.get("name")
            if not key:
                continue
            weight = f.get("weight", 80)
            conf = field_confidences.get(key)
            if conf is None:
                conf = 0.0
            elif isinstance(conf, dict):
                continue
            elif isinstance(conf, list):
                flat = [c for c in conf if isinstance(c, (int, float))]
                conf = (sum(flat) / len(flat)) if flat else 0.0
            total_weighted += conf * weight
            total_weight += weight
        if total_weight > 0:
            doc_score = total_weighted / total_weight

    # Deterministic mandatory-field check
    if template_fields and isinstance(template_fields, list):
        missing = []
        for f in template_fields:
            if not (isinstance(f, dict) and f.get("required")):
                continue
            key = f.get("key") or f.get("name")
            if key and validated_data.get(key) in (None, "", []):
                missing.append(key)
        if missing:
            errs = parsed.setdefault("validation_errors", [])
            for k in missing:
                if not any(k in e for e in errs):
                    errs.append(f"The field '{k}' is required but is empty.")
            parsed["is_valid"] = False

    final_confidence = doc_score if doc_score is not None else ocr_confidence

    return {
        "is_valid": parsed.get("is_valid", False),
        "confidence_score": final_confidence,
        "doc_score": doc_score,
        "validation_errors": parsed.get("validation_errors", []),
        "validated_data": validated_data,
        "field_confidences": field_confidences,
    }


def run_batch_validate(
    documents: list[dict],
    extract_results: dict,
    classify_results: dict,
) -> dict:
    """
    Validate all documents via Mistral Batch API.
    Returns dict[doc_id -> validate_result].
    """
    requests = prepare_validate_requests(documents, extract_results, classify_results)
    if not requests:
        return {}

    helper = MistralBatchHelper()
    raw_results = helper.run_batch(
        requests=requests,
        model="mistral-large-latest",
        endpoint="/v1/chat/completions",
        metadata={"phase": "validate"},
    )

    results = {}
    for r in raw_results:
        doc_id = r.get("custom_id")
        if doc_id:
            results[doc_id] = _parse_validate_result(r, doc_id, extract_results, classify_results)

    logger.info(f"Batch validation complete: {len(results)} documents")
    return results
