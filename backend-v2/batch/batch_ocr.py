"""
batch_ocr.py
────────────
Phase 1 — Batch OCR via /v1/ocr.
Sends all documents for OCR in a single batch job.
"""

import os
import logging
from utils.file_handler import get_file_as_base64
from batch.batch_helper import MistralBatchHelper

logger = logging.getLogger(__name__)

MIME_TYPES = {
    ".pdf": "application/pdf",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".webp": "image/webp",
    ".tiff": "image/tiff",
    ".tif": "image/tiff",
    ".bmp": "image/bmp",
}


def prepare_ocr_requests(documents: list[dict]) -> list[dict]:
    """
    Build /v1/ocr batch request bodies.
    Each document dict must have 'document_id' and 'file_path'.
    DOCX files are skipped (handled locally by extract_with_ocr).
    """
    requests = []
    for doc in documents:
        file_path = doc["file_path"]
        doc_id = doc["document_id"]
        _, ext = os.path.splitext(file_path.lower())

        if ext in (".docx", ".doc"):
            # DOCX text extraction is local (python-docx), no OCR needed
            continue

        mime = MIME_TYPES.get(ext, "application/pdf")
        b64 = get_file_as_base64(file_path)
        document_url = f"data:{mime};base64,{b64}"

        requests.append({
            "custom_id": str(doc_id),
            "body": {
                "model": "mistral-ocr-4-1",
                "document": {
                    "type": "document_url",
                    "document_url": document_url,
                },
                "confidence_scores_granularity": "word",
                "table_format": "markdown",
                "include_blocks": True,
            },
        })

    return requests


def _parse_ocr_result(result: dict) -> dict:
    """Parse a single OCR batch result into our standard format."""
    body = result.get("body", result.get("response", {}))
    pages = body.get("pages", [])

    raw_text = ""
    total_conf = 0.0
    valid_pages = 0
    word_confidences = []
    blocks = []

    for page in pages:
        page_idx = page.get("index", 0)
        raw_text += page.get("markdown", "") + "\n\n"

        cs = page.get("confidence_scores", {})
        if cs and cs.get("average_page_confidence_score") is not None:
            total_conf += cs["average_page_confidence_score"]
            valid_pages += 1
        for w in cs.get("word_confidence_scores", []):
            word_confidences.append({
                "text": w.get("text", ""),
                "confidence": w.get("confidence", 0.0),
                "start_index": w.get("start_index", 0),
            })

        dims = page.get("dimensions", {})
        for block in page.get("blocks", []):
            if block.get("type") == "image":
                continue
            if block.get("top_left_x") is None:
                continue
            blocks.append({
                "page": page_idx,
                "content": block.get("content", ""),
                "type": block.get("type", "text"),
                "top_left_x": block.get("top_left_x"),
                "top_left_y": block.get("top_left_y"),
                "bottom_right_x": block.get("bottom_right_x"),
                "bottom_right_y": block.get("bottom_right_y"),
                "page_width": dims.get("width"),
                "page_height": dims.get("height"),
            })

    avg_conf = (total_conf / valid_pages) if valid_pages > 0 else 0.0
    return {
        "raw_text": raw_text.strip(),
        "confidence": avg_conf,
        "word_confidence_scores": word_confidences,
        "blocks": blocks,
    }


def _local_docx_ocr(file_path: str) -> dict:
    """Extract text from DOCX locally — no API call."""
    import docx
    doc = docx.Document(file_path)
    full_text = "\n".join(p.text for p in doc.paragraphs)
    return {
        "raw_text": full_text,
        "confidence": 1.0,
        "word_confidence_scores": [],
        "blocks": [],
    }


def run_batch_ocr(documents: list[dict]) -> dict:
    """
    OCR all documents via Mistral Batch API.
    Returns dict[doc_id -> ocr_result].
    DOCX files are handled locally without an API call.
    """
    results = {}
    batch_docs = []

    for doc in documents:
        _, ext = os.path.splitext(doc["file_path"].lower())
        if ext in (".docx", ".doc"):
            results[str(doc["document_id"])] = _local_docx_ocr(doc["file_path"])
        else:
            batch_docs.append(doc)

    if batch_docs:
        requests = prepare_ocr_requests(batch_docs)
        if requests:
            helper = MistralBatchHelper()
            raw_results = helper.run_batch(
                requests=requests,
                model="mistral-ocr-4-1",
                endpoint="/v1/ocr",
                metadata={"phase": "ocr"},
            )
            for r in raw_results:
                doc_id = r.get("custom_id")
                if doc_id:
                    results[doc_id] = _parse_ocr_result(r)

    logger.info(f"Batch OCR complete: {len(results)} documents processed")
    return results
