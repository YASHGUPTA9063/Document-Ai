"""
Custom pipeline steps — workflow activity.

Runs every customer-built step in one slot of the rail (see
utils/custom_nodes.py for the node model). The workflow calls this only for
slots that hold at least one enabled node; the node definitions come from the
document's frozen pipeline snapshot, never from the live settings.

Returns a compact decision only — full per-node results are written to
storage/custom_results/<document_id>.json for the UI, keeping the workflow
payload small.
"""

import logging

import mistralai.workflows as workflows

logger = logging.getLogger(__name__)


@workflows.activity()
async def custom_nodes_activity(
    document_id: str,
    zone: str,
    file_path: str,
    doc_type: str,
    fields: dict = None,
    validation: dict = None,
) -> dict:
    from utils.custom_nodes import run_zone, save_zone_result
    from utils.pipeline_config import custom_nodes_for

    nodes = custom_nodes_for(document_id)
    validation = validation or {}
    errors = validation.get("validation_errors") or []
    ctx = {
        "document_id": document_id,
        "file_path": file_path,
        "doc_type": doc_type,
        "fields": fields or {},
        "validation_errors": errors,
        "system": {
            "doc_type": doc_type,
            "confidence_score": validation.get("confidence_score"),
            "validation_error_count": len(errors) if validation else None,
        },
    }

    result = await run_zone(nodes, zone, ctx)
    try:
        save_zone_result(document_id, result)
    except Exception as e:
        logger.warning(f"[Document {document_id}] Could not save custom step results: {e}")

    logger.info(
        f"[Document {document_id}] Custom steps in '{zone}': {len(result['results'])} ran, "
        f"decision={result['decision']}"
    )
    return {"decision": result["decision"], "messages": result["messages"][:10]}
