"""
Template Batches Router
=======================
Generate extraction templates from one or many uploaded sample files.

  POST   /templates/batches                 upload files + the "related" choice;
                                            analysis runs in the background
  GET    /templates/batches                 upload history, newest first (one slot per upload)
  GET    /templates/batches/{id}            one batch: progress, then the proposed templates
  POST   /templates/batches/{id}/apply      save the reviewed proposal as this upload's
                                            own templates (its "folder"), activating the
                                            ones ticked "Use in pipeline"
  POST   /templates/batches/{id}/templates/{key}/activate
                                            make this folder's template the one the
                                            pipeline uses for its document type
  DELETE /templates/batches/{id}            delete an upload folder and everything from it,
                                            including its templates the pipeline uses

The single-file `POST /templates/generate` in settings.py is unchanged.
See utils/template_batches.py for how pages are grouped into templates.
"""

import asyncio
import logging
import os

from fastapi import APIRouter, File, Form, HTTPException, UploadFile
from pydantic import BaseModel, Field

from utils import template_batches as tb

logger = logging.getLogger(__name__)

router = APIRouter(tags=["Template Batches"])

# Strong references to running analyses: asyncio only keeps weak ones, and a
# garbage-collected task silently stops halfway through.
_running: set[asyncio.Task] = set()


class GroupDecision(BaseModel):
    group_id: str
    include: bool = True
    name: str | None = None
    fields: list[dict] | None = None
    is_kyc: bool | None = None
    use_vlm: bool | None = None
    use_in_pipeline: bool | None = None


class ApplyRequest(BaseModel):
    groups: list[GroupDecision] = Field(default_factory=list)


@router.post("/templates/batches")
async def create_template_batch(
    files: list[UploadFile] = File(...),
    related: bool = Form(False),
    template_name: str | None = Form(None),
):
    if not files:
        raise HTTPException(status_code=400, detail="Upload at least one file.")
    if len(files) > tb.MAX_FILES_PER_BATCH:
        raise HTTPException(
            status_code=400,
            detail=f"Upload at most {tb.MAX_FILES_PER_BATCH} files at a time.",
        )

    # Read and check everything before creating the batch, so a bad file
    # rejects the upload instead of leaving a half-made slot behind.
    payloads = []
    for f in files:
        name = os.path.basename(f.filename or "")
        ext = os.path.splitext(name.lower())[1]
        if ext not in tb.ALLOWED_EXTENSIONS:
            raise HTTPException(
                status_code=400,
                detail=f"'{name or 'file'}' is not supported. Use PDF, PNG, JPG, WEBP or DOCX.",
            )
        content = await f.read()
        if not content:
            raise HTTPException(status_code=400, detail=f"'{name}' is empty.")
        if len(content) > tb.MAX_FILE_BYTES:
            raise HTTPException(
                status_code=400,
                detail=f"'{name}' is larger than {tb.MAX_FILE_BYTES // (1024 * 1024)} MB.",
            )
        payloads.append((name, content))

    record = tb.new_batch(related, template_name)
    for name, content in payloads:
        tb.store_file(record, name, content)
    record["progress"] = {"stage": "queued", "done": 0, "total": len(payloads),
                          "message": "Waiting to start"}
    tb.save_batch(record)

    task = asyncio.create_task(tb.analyze_batch(record["id"]))
    _running.add(task)
    task.add_done_callback(_running.discard)

    logger.info(
        f"[TemplateBatch] {record['id']}: {len(payloads)} file(s), related={related}, "
        f"name={template_name!r}"
    )
    return record


def _list_annotated():
    batches = tb.list_batches()
    live = tb._live_templates()
    return [tb.annotate_active(b, live) for b in batches]


@router.get("/templates/batches")
async def list_template_batches():
    return await asyncio.to_thread(_list_annotated)


@router.get("/templates/batches/{batch_id}")
async def get_template_batch(batch_id: str):
    record = await asyncio.to_thread(tb.load_batch, batch_id)
    if not record:
        raise HTTPException(status_code=404, detail="Upload not found.")
    return await asyncio.to_thread(tb.annotate_active, record)


@router.post("/templates/batches/{batch_id}/templates/{key}/activate")
async def activate_batch_template(batch_id: str, key: str):
    """Use this upload's template for its document type in the pipeline."""
    record = await asyncio.to_thread(tb.load_batch, batch_id)
    if not record:
        raise HTTPException(status_code=404, detail="Upload not found.")
    try:
        record = await asyncio.to_thread(tb.activate_template, record, key)
    except KeyError:
        raise HTTPException(status_code=404, detail="This upload has no such template.")
    return record


@router.post("/templates/batches/{batch_id}/apply")
async def apply_template_batch(batch_id: str, body: ApplyRequest):
    record = await asyncio.to_thread(tb.load_batch, batch_id)
    if not record:
        raise HTTPException(status_code=404, detail="Upload not found.")
    if record.get("status") != "ready":
        raise HTTPException(
            status_code=409,
            detail=f"This upload is '{record.get('status')}', not ready to save.",
        )
    try:
        applied = await asyncio.to_thread(
            tb.apply_batch, record, [g.model_dump(exclude_none=True) for g in body.groups]
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return {"success": True, "applied": applied, "batch": record}


@router.delete("/templates/batches/{batch_id}")
async def delete_template_batch(batch_id: str):
    """
    Delete an upload folder and everything connected to it: its sample files,
    its templates, any of them the pipeline is using, and document types it
    added to the classifier. See utils.template_batches.delete_batch.
    """
    try:
        removed = await asyncio.to_thread(tb.delete_batch, batch_id)
    except ValueError:
        removed = None
    if removed is None:
        raise HTTPException(status_code=404, detail="Upload not found.")
    return {"success": True, **removed}
