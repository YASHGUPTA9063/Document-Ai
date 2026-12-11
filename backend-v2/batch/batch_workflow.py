"""
batch_workflow.py
─────────────────
Orchestrates the full batch document processing pipeline.

Pipeline:
  Offline 1: Intake (duplicate check) → Pre-validation → Preprocessing
  Batch  1: OCR (/v1/ocr)
  Batch  2: Classify (/v1/chat/completions)
  Batch  3: Extract (/v1/chat/completions)
  Batch  4: Validate (/v1/chat/completions)
  Batch  5: Review (/v1/chat/completions)
  Offline 2: Output (DB persist)

Excluded from batch: splitter, checklist, fraud check, auto verify,
duplicate/split/checklist/manual human review.
"""

import os
import asyncio
import logging
import db.operations as db
from config import settings
from tools.intake import check_document_duplicates
from tools.extractor import get_template_metadata
from tools.auto_verifier import find_customer_reference, verify_signature, verify_face
from tools.output import persist_final_extraction
from batch.batch_ocr import run_batch_ocr
from batch.batch_classify import run_batch_classify
from batch.batch_extract import run_batch_extract
from batch.batch_validate import run_batch_validate
from batch.batch_review import run_batch_review

logger = logging.getLogger(__name__)


class BatchDocumentProcessingWorkflow:
    """
    Fire-and-forget batch processing for bulk documents.
    No human-in-the-loop — documents needing review are flagged, not blocked.
    """

    async def run(self, batch_id: str, documents: list[dict]) -> dict:
        """
        Process a batch of documents end-to-end.

        Each item in `documents` must have:
          - document_id: str
          - filename: str
          - file_path: str

        Returns a summary dict with per-document statuses.
        """
        logger.info(f"[Batch {batch_id}] Starting batch workflow for {len(documents)} documents")
        per_doc = {}  # doc_id -> result

        # ════════════════════════════════════════════════════════════════════
        # OFFLINE PHASE 1: Intake + Pre-Validation + Preprocessing
        # ════════════════════════════════════════════════════════════════════
        surviving_docs = []

        for doc in documents:
            doc_id = str(doc["document_id"])
            try:
                # Step 1 — Intake (duplicate check)
                await db.update_status(doc_id, "processing")
                intake_result = await check_document_duplicates(doc_id, doc["filename"])

                if intake_result.get("is_duplicate"):
                    per_doc[doc_id] = {
                        "status": "flagged",
                        "reason": "duplicate",
                        "existing_document_id": intake_result.get("existing_document_id"),
                    }
                    await db.update_status_and_message(doc_id, "flagged", "Duplicate detected in batch processing.")
                    continue

                # Step 2 — Pre-Validation (local only: PDF/DOCX/image checks)
                file_path = doc["file_path"]
                _, ext = os.path.splitext(file_path.lower())

                if ext == ".pdf":
                    from activities.pre_validator import _check_pdf_blank_and_protection
                    pre_val = _check_pdf_blank_and_protection(file_path)
                elif ext in (".docx", ".doc"):
                    from activities.pre_validator import _check_docx_blank_and_protection
                    pre_val = _check_docx_blank_and_protection(file_path)
                else:
                    # Images: skip agent-based visual quality checks in batch
                    # ponytail: image pre-validation needs vision agent which can't batch, auto-pass
                    pre_val = {"passed": True, "rejection_reason": None, "warnings": [], "checks": {}}

                if not pre_val.get("passed"):
                    reason = pre_val.get("rejection_reason", "Pre-validation failed")
                    per_doc[doc_id] = {"status": "rejected", "reason": reason}
                    await db.update_status_and_message(doc_id, "rejected", reason)
                    continue

                # Step 2.5 — Preprocessing (local, if enabled)
                clean_file_path = file_path
                if settings.ENABLE_PREPROCESSING:
                    try:
                        from tools.preprocessor import enhance_document_image
                        from pathlib import Path
                        p = Path(file_path)
                        out_ext = ".pdf" if p.suffix.lower() == ".pdf" else ".png"
                        out_dir = os.path.join(settings.STORAGE_DIR, "preprocessed", doc_id)
                        out_path = os.path.join(out_dir, f"{p.stem}_preprocessed{out_ext}")
                        preprocess_result = enhance_document_image(file_path=file_path, output_path=out_path)
                        clean_file_path = preprocess_result.get("preprocessed_path") or file_path
                    except Exception as e:
                        logger.warning(f"[{doc_id}] Preprocessing failed (using original): {e}")

                surviving_docs.append({**doc, "file_path": clean_file_path})

            except Exception as e:
                logger.error(f"[{doc_id}] Offline phase 1 failed: {e}")
                per_doc[doc_id] = {"status": "error", "reason": str(e)}
                await db.update_error(doc_id, {"error": str(e), "stage": "batch_intake"})

        if not surviving_docs:
            logger.warning(f"[Batch {batch_id}] No documents survived offline phase 1")
            return {"status": "completed", "batch_id": batch_id, "results": per_doc, "summary": "All documents rejected or errored in pre-processing"}

        logger.info(f"[Batch {batch_id}] {len(surviving_docs)} documents survived offline phase 1")

        # ════════════════════════════════════════════════════════════════════
        # BATCH PHASE 1: OCR
        # ════════════════════════════════════════════════════════════════════
        logger.info(f"[Batch {batch_id}] Phase 1: Batch OCR")
        for doc in surviving_docs:
            await db.update_status(str(doc["document_id"]), "ocr_batch")

        ocr_results = run_batch_ocr(surviving_docs)

        # Save OCR blocks for citation highlighting
        for doc in surviving_docs:
            doc_id = str(doc["document_id"])
            blocks = ocr_results.get(doc_id, {}).get("blocks", [])
            if blocks:
                from tools.extractor import _save_ocr_blocks
                _save_ocr_blocks(doc_id, blocks)

        # ════════════════════════════════════════════════════════════════════
        # BATCH PHASE 2: Classify
        # ════════════════════════════════════════════════════════════════════
        logger.info(f"[Batch {batch_id}] Phase 2: Batch Classification")
        for doc in surviving_docs:
            await db.update_status(str(doc["document_id"]), "classifying_batch")

        classify_results = run_batch_classify(surviving_docs, ocr_results)

        # Update doc_type in DB
        for doc in surviving_docs:
            doc_id = str(doc["document_id"])
            doc_type = classify_results.get(doc_id, {}).get("doc_type", "others")
            await db.update_doc_type(doc_id, doc_type)

        # ════════════════════════════════════════════════════════════════════
        # BATCH PHASE 3: Extract
        # ════════════════════════════════════════════════════════════════════
        logger.info(f"[Batch {batch_id}] Phase 3: Batch Extraction")
        for doc in surviving_docs:
            await db.update_status(str(doc["document_id"]), "extracting_batch")

        extract_results = run_batch_extract(surviving_docs, ocr_results, classify_results)

        # ════════════════════════════════════════════════════════════════════
        # BATCH PHASE 4: Validate
        # ════════════════════════════════════════════════════════════════════
        logger.info(f"[Batch {batch_id}] Phase 4: Batch Validation")
        for doc in surviving_docs:
            await db.update_status(str(doc["document_id"]), "validating_batch")

        validate_results = run_batch_validate(surviving_docs, extract_results, classify_results)

        # ════════════════════════════════════════════════════════════════════
        # OFFLINE PHASE 2: Auto Verify (KYC documents only)
        # ════════════════════════════════════════════════════════════════════
        logger.info(f"[Batch {batch_id}] Offline Phase 2: Auto Verify (KYC only)")
        auto_verify_results = {}  # doc_id -> {"signature": ..., "photo": ...}

        for doc in surviving_docs:
            doc_id = str(doc["document_id"])
            doc_type = classify_results.get(doc_id, {}).get("doc_type", "others")
            template_meta = get_template_metadata(doc_type)
            is_kyc = template_meta.get("is_kyc", False) or doc_type.lower() in (
                "kyc", "kyc document", "identity document"
            )
            if not is_kyc:
                continue

            validated_data = validate_results.get(doc_id, {}).get("validated_data", {})
            if not validated_data:
                continue

            try:
                await db.update_status(doc_id, "auto_verifying")
                ref_result = await find_customer_reference(doc_id, validated_data)
                ref_output = ref_result["tool_output"]

                if not ref_output.get("matched"):
                    auto_verify_results[doc_id] = {
                        "status": "skipped",
                        "reason": ref_output.get("reason", "no_reference"),
                    }
                    continue

                c_id = ref_output["customer_id"]
                ref_sig = ref_result["reference_signature"]
                ref_photo = ref_result["reference_photo"]

                # Run sig + face verify in parallel (same as execute_direct_fallback)
                async def safe_verify_sig():
                    if ref_output.get("has_doc_signature") and ref_output.get("has_ref_signature"):
                        return await verify_signature(c_id, validated_data.get("signature_image"), ref_sig)
                    return None

                async def safe_verify_face():
                    if ref_output.get("has_doc_photo") and ref_output.get("has_ref_photo"):
                        return await verify_face(c_id, validated_data.get("photo_image"), ref_photo)
                    return None

                sig_res, face_res = await asyncio.gather(
                    safe_verify_sig(), safe_verify_face()
                )
                auto_verify_results[doc_id] = {
                    "status": "success",
                    "signature": sig_res,
                    "photo": face_res,
                }
            except Exception as e:
                logger.error(f"[{doc_id}] Auto verify failed: {e}")
                auto_verify_results[doc_id] = {"status": "error", "reason": str(e)}

        logger.info(f"[Batch {batch_id}] Auto verify complete: {len(auto_verify_results)} KYC docs processed")

        # ════════════════════════════════════════════════════════════════════
        # BATCH PHASE 5: Review
        # ════════════════════════════════════════════════════════════════════
        logger.info(f"[Batch {batch_id}] Phase 5: Batch Review")
        for doc in surviving_docs:
            await db.update_status(str(doc["document_id"]), "reviewing_batch")

        review_results = run_batch_review(surviving_docs, validate_results)

        # ════════════════════════════════════════════════════════════════════
        # OFFLINE PHASE 2: Output (DB persist)
        # ════════════════════════════════════════════════════════════════════
        logger.info(f"[Batch {batch_id}] Offline Phase 2: Output")

        for doc in surviving_docs:
            doc_id = str(doc["document_id"])
            try:
                classify = classify_results.get(doc_id, {})
                extract = extract_results.get(doc_id, {})
                validate = validate_results.get(doc_id, {})
                review = review_results.get(doc_id, {})

                doc_type = classify.get("doc_type", "others")
                validated_data = validate.get("validated_data", extract.get("fields", {}))
                confidence_score = validate.get("confidence_score", 0.0)

                is_auto_approved = review.get("auto_approved", False)
                needs_review = review.get("needs_review", False)

                reviewer_result = {
                    "approved": review.get("approved", is_auto_approved),
                    "corrections": None,
                }

                # Auto verify results for KYC docs
                av = auto_verify_results.get(doc_id, {})

                # Persist to DB
                output_result = await persist_final_extraction(
                    document_id=doc_id,
                    doc_type=doc_type,
                    raw_extracted=extract.get("raw_extracted"),
                    validated_data=validated_data,
                    confidence_score=confidence_score,
                    field_confidences=validate.get("field_confidences"),
                    fraud_check=None,  # Fraud check excluded from batch
                    vllm_fallback=None,
                    signature_verification=av.get("signature") if av else None,
                    photo_verification=av.get("photo") if av else None,
                    corrections=None,
                )

                # Set final status
                if needs_review:
                    summary = review.get("summary", "Confidence below threshold — manual review required.")
                    await db.update_status_and_message(doc_id, "awaiting_review", summary)
                    per_doc[doc_id] = {
                        "status": "needs_review",
                        "doc_type": doc_type,
                        "confidence_score": confidence_score,
                        "review_summary": summary,
                    }
                else:
                    await db.update_status(doc_id, "completed")
                    per_doc[doc_id] = {
                        "status": "completed",
                        "doc_type": doc_type,
                        "confidence_score": confidence_score,
                        "auto_approved": True,
                    }

            except Exception as e:
                logger.error(f"[{doc_id}] Output phase failed: {e}")
                per_doc[doc_id] = {"status": "error", "reason": str(e)}
                await db.update_error(doc_id, {"error": str(e), "stage": "batch_output"})

        # ════════════════════════════════════════════════════════════════════
        # Summary
        # ════════════════════════════════════════════════════════════════════
        completed = sum(1 for v in per_doc.values() if v.get("status") == "completed")
        needs_review = sum(1 for v in per_doc.values() if v.get("status") == "needs_review")
        rejected = sum(1 for v in per_doc.values() if v.get("status") == "rejected")
        flagged = sum(1 for v in per_doc.values() if v.get("status") == "flagged")
        errored = sum(1 for v in per_doc.values() if v.get("status") == "error")

        summary = (
            f"Batch {batch_id}: {len(documents)} documents — "
            f"{completed} completed, {needs_review} needs_review, "
            f"{rejected} rejected, {flagged} flagged, {errored} errors"
        )
        logger.info(f"[Batch {batch_id}] {summary}")

        return {
            "status": "completed",
            "batch_id": batch_id,
            "summary": summary,
            "results": per_doc,
            "counts": {
                "total": len(documents),
                "completed": completed,
                "needs_review": needs_review,
                "rejected": rejected,
                "flagged": flagged,
                "errors": errored,
            },
        }
