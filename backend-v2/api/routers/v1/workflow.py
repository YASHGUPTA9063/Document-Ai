"""
Workflow Router
===============
Resume endpoints for workflows paused at a `wait_for_input` step.

Moved verbatim from branch-vm3's monolithic main.py. The path parameter is
still named `workflow_run_id` (not development's `pipeline_id`) because the
frontend posts to /workflow/{workflowRunId}/resume/... and the value is a
Mistral execution ID.
"""

import json
import logging

from fastapi import APIRouter, HTTPException

from schemas.documents import DuplicateDecisionRequest, ReviewerDecisionRequest
from api.deps import get_mistral_client

logger = logging.getLogger(__name__)

router = APIRouter(tags=["Workflow"])

# Every human gate's input model. A pending input names the model it expects
# (Mistral validates the submitted payload against it), so the resume
# endpoints can answer the right gate and refuse the wrong one clearly.
_GATE_MODELS = {
    "DuplicateDecisionRequest": "duplicate check",
    "ReviewerDecisionRequest": "human review",
    "SplitDecisionRequest": "split review",
    "ChecklistDecisionRequest": "checklist review",
}


def _pick_task(pending_inputs: list, expected: str) -> str:
    """
    task_id of the pending input for the `expected` gate model.

    Falls back to the first pending input when the inputs carry no model
    name. If they name a different gate, raises 409 instead of submitting a
    payload that the workflow would reject with an opaque validation error.
    """
    if not pending_inputs:
        raise HTTPException(status_code=409, detail="No pending inputs found. Workflow may not be paused yet.")
    named = []
    for p in pending_inputs:
        blob = json.dumps(p, default=str)
        hits = [m for m in _GATE_MODELS if m in blob]
        if expected in hits:
            return p["task_id"]
        named.extend(hits)
    if named:
        gate = _GATE_MODELS[named[0]]
        raise HTTPException(
            status_code=409,
            detail=f"This document is waiting for a {gate} decision, not a "
                   f"{_GATE_MODELS[expected]} one. Refresh the page and use the buttons shown.",
        )
    return pending_inputs[0]["task_id"]


@router.post("/workflow/{workflow_run_id}/resume/duplicate")
async def resume_duplicate(workflow_run_id: str, decision: DuplicateDecisionRequest):
    """
    Resume a workflow paused at wait_for_input (duplicate check).
    The Mistral InteractiveWorkflow SDK uses Temporal *Updates* (NOT signals).
    Protocol:
      1. Query '__get_pending_inputs' to get the task_id for the pending input.
      2. Call update '__submit_input' with that task_id and the user's decision payload.
    """
    try:
        client = get_mistral_client()

        # Step 1: get the pending task_id
        query_result = await client.workflows.executions.query_workflow_execution_async(
            execution_id=workflow_run_id,
            name="__get_pending_inputs",
        )
        pending_inputs = (query_result.result or {}).get("pending_inputs", [])
        task_id = _pick_task(pending_inputs, "DuplicateDecisionRequest")

        # Step 2: submit the decision
        await client.workflows.executions.update_workflow_execution_async(
            execution_id=workflow_run_id,
            name="__submit_input",
            input={"task_id": task_id, "input": decision.model_dump()},
        )
        return {"message": "Workflow resumed"}
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error resuming duplicate: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@router.post("/workflow/{workflow_run_id}/resume/review")
async def resume_review(workflow_run_id: str, decision: ReviewerDecisionRequest):
    """
    Resume a workflow paused at wait_for_input (human review).
    Same two-step protocol: query pending inputs, then submit via update.
    """
    try:
        client = get_mistral_client()

        # Step 1: get the pending task_id
        query_result = await client.workflows.executions.query_workflow_execution_async(
            execution_id=workflow_run_id,
            name="__get_pending_inputs",
        )
        pending_inputs = (query_result.result or {}).get("pending_inputs", [])
        task_id = _pick_task(pending_inputs, "ReviewerDecisionRequest")

        # Step 2: submit the decision
        await client.workflows.executions.update_workflow_execution_async(
            execution_id=workflow_run_id,
            name="__submit_input",
            input={"task_id": task_id, "input": decision.model_dump()},
        )
        return {"message": "Workflow resumed"}
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error resuming review: {e}")
        raise HTTPException(status_code=500, detail=str(e))
