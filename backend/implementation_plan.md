# Batch Document Processing Workflow — Final Implementation

## Summary of Changes

Created 8 files under [`batch/`](file:///c:/Users/Dhruvkumar/Desktop/Document-Ai/backend-v2/batch) — no existing files modified.

## Architecture

```mermaid
flowchart TD
    A["Input: List of documents"] --> B["Offline Phase 1\n• Intake (duplicate check)\n• Pre-Validation (local)\n• Preprocessing (skew/CLAHE)"]
    B --> B2{"Rejected?"}
    B2 -- Yes --> R["Flagged / Rejected"]
    B2 -- No --> C["Batch Phase 1: OCR\n/v1/ocr\nmodel: mistral-ocr-4-1"]
    C --> D["Batch Phase 2: Classify\n/v1/chat/completions\nmodel: mistral-large-latest"]
    D --> F["Batch Phase 3: Extract\n/v1/chat/completions\nTools pre-run locally"]
    F --> G["Batch Phase 4: Validate\n/v1/chat/completions\nSchema pre-loaded locally"]
    G --> I["Batch Phase 5: Review\n/v1/chat/completions\nReview context pre-computed"]
    I --> J["Offline Phase 2\n• Output (DB persist)\n• Flag needs_review docs"]
    J --> K["Output: Per-document results"]
```

## Files Created

| File | Purpose |
|------|---------|
| [`__init__.py`](file:///c:/Users/Dhruvkumar/Desktop/Document-Ai/backend-v2/batch/__init__.py) | Module init |
| [`batch_helper.py`](file:///c:/Users/Dhruvkumar/Desktop/Document-Ai/backend-v2/batch/batch_helper.py) | Mistral Batch API wrapper (upload, create, poll, download) |
| [`batch_ocr.py`](file:///c:/Users/Dhruvkumar/Desktop/Document-Ai/backend-v2/batch/batch_ocr.py) | Phase 1: Batch OCR via `/v1/ocr` |
| [`batch_classify.py`](file:///c:/Users/Dhruvkumar/Desktop/Document-Ai/backend-v2/batch/batch_classify.py) | Phase 2: Classification via `/v1/chat/completions` |
| [`batch_extract.py`](file:///c:/Users/Dhruvkumar/Desktop\Document-Ai/backend-v2/batch/batch_extract.py) | Phase 3: Extraction via `/v1/chat/completions` |
| [`batch_validate.py`](file:///c:/Users/Dhruvkumar/Desktop/Document-Ai/backend-v2/batch/batch_validate.py) | Phase 4: Validation via `/v1/chat/completions` |
| [`batch_review.py`](file:///c:/Users/Dhruvkumar/Desktop/Document-Ai/backend-v2/batch/batch_review.py) | Phase 5: Review via `/v1/chat/completions` |
| [`batch_workflow.py`](file:///c:/Users/Dhruvkumar/Desktop/Document-Ai/backend-v2/batch/batch_workflow.py) | Orchestrator — runs all phases |
| [`test_batch.py`](file:///c:/Users/Dhruvkumar/Desktop/Document-Ai/backend-v2/batch/test_batch.py) | Self-check test script |

## Step Coverage

| Workflow Step | Batch Lane | Implementation |
|--------------|-----------|----------------|
| 1 — Intake | Offline | Direct `check_document_duplicates()` — flags duplicates |
| 1.5 — Splitter | **Excluded** | Batch input must be pre-split single docs |
| 2 — Pre-Validator | Offline | Local PyMuPDF/python-docx checks; images auto-pass |
| 2.5 — Preprocessor | Offline | Direct `enhance_document_image()` if enabled |
| 3 — Classifier | **Batch** | `/v1/chat/completions` with inlined system prompt |
| 3.2 — Checklist | **Excluded** | Batch-wide human barrier, not applicable |
| 3.5 — Fraud Check | **Excluded** | Google DocAI external API — not a Mistral LLM call |
| 4 — Extractor | **Batch** | `/v1/chat/completions` + json_schema structured output |
| 5 — Validator | **Batch** | `/v1/chat/completions` with schema pre-loaded |
| 5.5 — Auto Verify | **Excluded** | External API (sig/face verify) — KYC only |
| 6 — Reviewer | **Batch** | `/v1/chat/completions` with review context pre-computed |
| 7 — Output | Offline | Direct `persist_final_extraction()` |

## Key Design Decisions

1. **`/v1/chat/completions` everywhere** — no agents, no `/v1/conversations`. System prompts inlined from `agents_config.py`.
2. **Tools pre-run locally** — `extract_text_from_document` output comes from batch OCR, `get_validation_schema` and `get_review_context` pre-computed, all embedded in prompts.
3. **Short-circuit in review** — documents with `validation_errors` skip the LLM call entirely (same as `reviewer.py` line 38-50).
4. **Post-processing replicated** — error filtering, schema enforcement, weighted doc score, rate field normalization all match the existing per-doc workflow.

## Verification

```bash
cd backend-v2
python -m batch.test_batch
```
