"""
batch_classify.py
─────────────────
Phase 2 — Batch Classification via /v1/chat/completions.

Inlines the classifier agent's system prompt. For visual files, sends base64
image/PDF. For non-visual files, sends OCR text from Phase 1.
"""

import io
import os
import base64
import logging
from config import settings
from tools.classifier import get_supported_doc_types
from utils.file_handler import get_file_as_base64
from batch.batch_helper import MistralBatchHelper

logger = logging.getLogger(__name__)

# Inlined from agents_config.py — CLASSIFIER_AGENT_ID system prompt
CLASSIFIER_SYSTEM_PROMPT = (
    "You are the Classifier Agent. Your responsibility is to visually analyze a "
    "document and classify it into exactly one of the supported document types.\n\n"
    "You will receive:\n"
    "1. A list of supported document types in the user message.\n"
    "2. The visual content of the document (image or PDF pages) attached to the message.\n\n"
    "Analyze the visual layout, text, logos, structure, and formatting of the document. "
    "Match it against the supported categories. Choose the most appropriate type. "
    'If it does not match any of the supported types, classify it as "Others".\n\n'
    "You must output a JSON response matching exactly this schema:\n"
    "{\n"
    '  "doc_type": "The selected document type. This MUST match one of the supported '
    "types (case-sensitive, match exactly) or 'Others'\",\n"
    '  "confidence": A float between 0.0 and 1.0,\n'
    '  "reasoning": "A brief explanation of why you selected this document type."\n'
    "}"
)

MIME_TYPES = {
    ".pdf": "application/pdf",
    ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".webp": "image/webp",
    ".tiff": "image/tiff", ".tif": "image/tiff",
    ".bmp": "image/bmp",
}

NON_VISUAL_EXTENSIONS = {".docx", ".doc", ".txt", ".csv", ".xlsx", ".xls"}


def _prepare_pdf_base64(file_path: str, max_pages: int = 2) -> str:
    """Return base64 of the first max_pages of a PDF."""
    import pypdf
    reader = pypdf.PdfReader(file_path)
    if len(reader.pages) <= max_pages:
        with open(file_path, "rb") as f:
            return base64.b64encode(f.read()).decode("utf-8")
    writer = pypdf.PdfWriter()
    for i in range(max_pages):
        writer.add_page(reader.pages[i])
    buf = io.BytesIO()
    writer.write(buf)
    buf.seek(0)
    return base64.b64encode(buf.read()).decode("utf-8")


def prepare_classify_requests(documents: list[dict], ocr_results: dict) -> list[dict]:
    """Build /v1/chat/completions batch requests for classification."""
    types_map = get_supported_doc_types()
    allowed_types = list(types_map.values()) + ["Others"]
    types_list_str = ", ".join(allowed_types)

    requests = []
    for doc in documents:
        doc_id = str(doc["document_id"])
        file_path = doc["file_path"]
        _, ext = os.path.splitext(file_path.lower())

        if ext in NON_VISUAL_EXTENSIONS:
            # Text-only classification using OCR text
            ocr_text = ocr_results.get(doc_id, {}).get("raw_text", "")
            user_content = (
                f"Classify the following document into one of these supported types: "
                f"[{types_list_str}]. "
                f"Analyze the text content and determine the document category. "
                f"Return your classification as a JSON object with doc_type, confidence, "
                f"and reasoning.\n\n--- DOCUMENT TEXT ---\n{ocr_text}"
            )
        else:
            # Vision-based classification
            mime = MIME_TYPES.get(ext, "application/pdf")
            if ext == ".pdf":
                b64 = _prepare_pdf_base64(file_path)
                vision_block = {"type": "document_url", "document_url": f"data:{mime};base64,{b64}"}
            else:
                b64 = get_file_as_base64(file_path)
                vision_block = {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{b64}"}}

            user_content = [
                {
                    "type": "text",
                    "text": (
                        f"Classify the following document into one of these supported types: "
                        f"[{types_list_str}]. "
                        f"Analyze the visual layout, text, logos, structure, and formatting. "
                        f"Return your classification as a JSON object with doc_type, confidence, "
                        f"and reasoning."
                    ),
                },
                vision_block,
            ]

        requests.append({
            "custom_id": doc_id,
            "body": {
                "model": "mistral-large-latest",
                "temperature": settings.LLM_TEMPERATURE,
                "max_tokens": settings.LLM_MAX_TOKENS,
                "response_format": {"type": "json_object"},
                "messages": [
                    {"role": "system", "content": CLASSIFIER_SYSTEM_PROMPT},
                    {"role": "user", "content": user_content},
                ],
            },
        })

    return requests


def _parse_classify_result(result: dict, types_map: dict) -> dict:
    """Parse a single classification batch result."""
    import json
    body = result.get("body", result.get("response", {}))
    choices = body.get("choices", [])
    if not choices:
        return {"doc_type": "others", "confidence": 0.0, "reasoning": "No response"}

    content = choices[0].get("message", {}).get("content", "")
    try:
        parsed = json.loads(content)
    except Exception:
        return {"doc_type": "others", "confidence": 0.0, "reasoning": f"Parse error: {content[:100]}"}

    doc_type_returned = parsed.get("doc_type", "Others").strip()

    # Match back to snake_case key
    matched = "others"
    for key, display_name in types_map.items():
        if doc_type_returned.lower() in [key.lower(), display_name.lower(), key.replace("_", " ").lower()]:
            matched = key
            break

    return {
        "doc_type": matched,
        "confidence": parsed.get("confidence", 0.0),
        "reasoning": parsed.get("reasoning", ""),
    }


def run_batch_classify(documents: list[dict], ocr_results: dict) -> dict:
    """
    Classify all documents via Mistral Batch API.
    Returns dict[doc_id -> classify_result].
    """
    requests = prepare_classify_requests(documents, ocr_results)
    if not requests:
        return {}

    helper = MistralBatchHelper()
    raw_results = helper.run_batch(
        requests=requests,
        model="mistral-large-latest",
        endpoint="/v1/chat/completions",
        metadata={"phase": "classify"},
    )

    types_map = get_supported_doc_types()
    results = {}
    for r in raw_results:
        doc_id = r.get("custom_id")
        if doc_id:
            results[doc_id] = _parse_classify_result(r, types_map)

    logger.info(f"Batch classification complete: {len(results)} documents")
    return results
