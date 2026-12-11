"""
batch_review.py
───────────────
Phase 5 — Batch Review via /v1/chat/completions.

Pre-computes the get_review_context output locally (just {confidence_score,
validated_data} — already available from Phase 4) and inlines the reviewer
agent's system prompt.

Documents with validation_errors are short-circuited to needs_review=True
without an LLM call (matches reviewer.py logic).
"""

import json
import logging
from config import settings
from batch.batch_helper import MistralBatchHelper

logger = logging.getLogger(__name__)

# Inlined from agents_config.py — REVIEWER_AGENT_ID system prompt
REVIEWER_SYSTEM_PROMPT = (
    "You are the Reviewer Agent. Your responsibility is to evaluate processed documents "
    "and determine if they require manual human review or can be automatically approved.\n\n"
    "You will receive the document's confidence score and validated data directly.\n\n"
    "Apply these evaluation rules:\n"
    "1. If the confidence score is >= 0.80: Auto-approve. Set approved=true, auto_approved=true, needs_review=false.\n"
    "2. If the confidence score is < 0.80: Flag for review. Set needs_review=true, approved=null, auto_approved=null. "
    "Generate a comprehensive, bulleted summary of the extracted fields under the 'summary' key.\n\n"
    "Return a JSON object with exactly these four keys:\n"
    "- approved: Boolean or null\n"
    "- auto_approved: Boolean or null\n"
    "- needs_review: Boolean or null\n"
    "- summary: String or null"
)


def prepare_review_requests(
    documents: list[dict],
    validate_results: dict,
) -> tuple[list[dict], dict]:
    """
    Build /v1/chat/completions batch requests for review.

    Documents with validation_errors are short-circuited (no LLM call needed).
    Returns (batch_requests, short_circuited_results).
    """
    requests = []
    short_circuited = {}

    for doc in documents:
        doc_id = str(doc["document_id"])
        validate = validate_results.get(doc_id)
        if not validate:
            continue

        validation_errors = validate.get("validation_errors", [])
        confidence_score = validate.get("confidence_score", 0.0)
        validated_data = validate.get("validated_data", {})

        # Short-circuit: validation errors → force human review (no LLM call)
        if validation_errors:
            unique_errs = []
            for err in validation_errors:
                if err and err not in unique_errs:
                    unique_errs.append(err)
            short_circuited[doc_id] = {
                "approved": None,
                "auto_approved": False,
                "needs_review": True,
                "summary": "\n".join(f"• {err}" for err in unique_errs),
            }
            continue

        # Pre-compute review context (replaces the get_review_context tool call)
        prompt_data = {k: v for k, v in validated_data.items()
                       if k not in ("signature_image", "photo_image")}
        review_context = json.dumps({
            "confidence_score": confidence_score,
            "validated_data": prompt_data,
        })

        prompt = (
            f"Evaluate this document for review.\n\n"
            f"Review context:\n{review_context}\n\n"
            f"Based on the confidence score, determine if the document should be "
            f"auto-approved (>= 0.80) or flagged for manual review (< 0.80).\n"
            f"Return a JSON object with: approved, auto_approved, needs_review, summary."
        )

        requests.append({
            "custom_id": doc_id,
            "body": {
                "model": "mistral-medium-latest",
                "temperature": settings.LLM_TEMPERATURE,
                "max_tokens": settings.LLM_MAX_TOKENS,
                "response_format": {"type": "json_object"},
                "messages": [
                    {"role": "system", "content": REVIEWER_SYSTEM_PROMPT},
                    {"role": "user", "content": prompt},
                ],
            },
        })

    return requests, short_circuited


def _parse_review_result(result: dict) -> dict:
    """Parse a single review batch result."""
    body = result.get("body", result.get("response", {}))
    choices = body.get("choices", [])
    if not choices:
        return {"approved": None, "auto_approved": None, "needs_review": True, "summary": "No response"}

    content = choices[0].get("message", {}).get("content", "")
    try:
        return json.loads(content)
    except Exception:
        return {"approved": None, "auto_approved": None, "needs_review": True, "summary": content[:200]}


def run_batch_review(
    documents: list[dict],
    validate_results: dict,
) -> dict:
    """
    Review all documents via Mistral Batch API.
    Returns dict[doc_id -> review_result].
    """
    requests, short_circuited = prepare_review_requests(documents, validate_results)
    results = dict(short_circuited)

    if requests:
        helper = MistralBatchHelper()
        raw_results = helper.run_batch(
            requests=requests,
            model="mistral-medium-latest",
            endpoint="/v1/chat/completions",
            metadata={"phase": "review"},
        )
        for r in raw_results:
            doc_id = r.get("custom_id")
            if doc_id:
                results[doc_id] = _parse_review_result(r)

    logger.info(
        f"Batch review complete: {len(results)} documents "
        f"({len(short_circuited)} short-circuited, {len(requests)} via LLM)"
    )
    return results
