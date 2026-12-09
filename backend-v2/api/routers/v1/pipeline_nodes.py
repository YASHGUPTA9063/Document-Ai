"""
Pipeline Builder API — customer-built pipeline steps.

  GET  /pipeline/nodes/meta              slots, operators, model classes, document types
  GET  /pipeline/nodes/fields            fields a step can use in a slot
  POST /pipeline/nodes/compile           description → plan (Node Builder)
  POST /pipeline/nodes/validate          check a whole set of steps before saving
  POST /pipeline/nodes/test              run one step against a processed document
  GET  /documents/{id}/custom-checks     results of the custom steps for a document

Steps are saved with the rest of the pipeline through PUT /settings/pipeline
(`custom_nodes`), so every upload's snapshot freezes them.
"""

import asyncio
import logging

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

logger = logging.getLogger(__name__)
router = APIRouter(tags=["Pipeline Builder"])


def _doc_types() -> list[dict]:
    from utils.templates import load_templates
    out = []
    for name, tpl in (load_templates() or {}).items():
        key = name.strip().lower().replace(" ", "_")
        out.append({
            "key": key,
            "label": name.replace("_", " ").title(),
            "is_kyc": bool((tpl or {}).get("is_kyc")),
            "field_count": len((tpl or {}).get("fields") or []),
        })
    return sorted(out, key=lambda d: d["label"])


@router.get("/pipeline/nodes/meta")
async def get_nodes_meta(refresh: bool = Query(False)):
    from utils.custom_nodes import (
        ZONES, OPERATORS, MODEL_CLASSES, ON_FAIL, MAX_NODES, MAX_RULES, MAX_AI_CHECKS,
        VALIDATION_ZONE, MAX_VALIDATION_RULES,
    )
    from utils.validation_rules import SEVERITIES
    from platform_core.step_options import list_models

    models, models_error = await asyncio.to_thread(list_models, refresh)
    classes = []
    for c in MODEL_CLASSES:
        members = [
            {"id": m["id"], "vision": bool(m["capabilities"].get("vision")),
             "reasoning": bool(m["capabilities"].get("reasoning"))}
            for m in models
            if m.get("family") == "llm" and c["prefixes"] and m["id"].startswith(tuple(c["prefixes"]))
        ]
        classes.append({**c, "models": members})
    return {
        "zones": ZONES,
        "operators": OPERATORS,
        "model_classes": classes,
        "models_error": models_error,
        "on_fail": list(ON_FAIL),
        "doc_types": _doc_types(),
        "limits": {"nodes": MAX_NODES, "rules": MAX_RULES, "ai_checks": MAX_AI_CHECKS,
                   "validation_rules": MAX_VALIDATION_RULES},
        # Customer validation rules live inside the built-in Validation step,
        # not in a canvas slot, so their pseudo-slot is sent separately.
        "validation_zone": VALIDATION_ZONE,
        "severities": SEVERITIES,
    }


@router.get("/pipeline/nodes/fields")
async def get_node_fields(zone: str, doc_types: str = ""):
    from utils.node_builder import available_fields
    from utils.custom_nodes import ZONE_BY_KEY
    if zone not in ZONE_BY_KEY:
        raise HTTPException(status_code=400, detail=f"Unknown slot {zone!r}")
    types = [t.strip() for t in doc_types.split(",") if t.strip()]
    return {"zone": zone, "fields": available_fields(zone, types)}


class CompileRequest(BaseModel):
    name: str = ""
    description: str
    zone: str
    applies_to: list[str] = Field(default_factory=list)


@router.post("/pipeline/nodes/compile")
async def compile_node(req: CompileRequest):
    from utils.node_builder import compile_plan
    try:
        return await compile_plan(req.name, req.description, req.zone, req.applies_to)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


class ValidateRequest(BaseModel):
    nodes: list[dict] = Field(default_factory=list)
    validation_rules: list[dict] = Field(default_factory=list)


@router.post("/pipeline/nodes/validate")
async def validate_nodes(req: ValidateRequest):
    """Per-step problems, so the canvas can mark the exact card that needs fixing."""
    from utils.custom_nodes import normalize_node, check_node_fields, estimate_seconds, node_kind, MAX_NODES
    problems, normalized = {}, []
    for i, raw in enumerate(req.nodes):
        key = (raw or {}).get("id") or f"#{i + 1}"
        try:
            n = normalize_node(raw)
            issues = check_node_fields(n)
            if issues:
                problems[key] = issues
            normalized.append(n)
        except ValueError as e:
            problems[key] = [str(e)]
    if len(req.nodes) > MAX_NODES:
        problems["_pipeline"] = [f"At most {MAX_NODES} custom steps per pipeline."]

    # Customer validation rules — same node model, zone "validation".
    from utils.custom_nodes import MAX_VALIDATION_RULES
    from utils.validation_rules import normalize_validation_rule, validation_rule_problems
    rules = []
    for i, raw in enumerate(req.validation_rules):
        key = (raw or {}).get("id") or f"rule#{i + 1}"
        try:
            r = normalize_validation_rule(raw)
            issues = validation_rule_problems(r)
            if issues:
                problems[key] = issues
            rules.append(r)
        except ValueError as e:
            problems[key] = [str(e)]
    if len(req.validation_rules) > MAX_VALIDATION_RULES:
        problems["_validation"] = [f"At most {MAX_VALIDATION_RULES} validation rules."]

    return {
        "ok": not problems,
        "problems": problems,
        "estimate_seconds": estimate_seconds(normalized + rules),
        "kinds": {n["id"]: node_kind(n) for n in normalized + rules},
    }


class TestRequest(BaseModel):
    node: dict
    document_id: str


@router.post("/pipeline/nodes/test")
async def test_node(req: TestRequest):
    """Run one step against a document that already went through extraction. Saves nothing."""
    from sqlalchemy import select
    from db.database import AsyncSessionLocal
    from db.models import Document, ExtractedData
    from utils.custom_nodes import normalize_node, run_node

    try:
        node = normalize_node({**req.node, "enabled": True})
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))

    async with AsyncSessionLocal() as session:
        doc = (await session.execute(select(Document).where(Document.id == req.document_id))).scalar_one_or_none()
        if not doc:
            raise HTTPException(status_code=404, detail="Document not found")
        data = (await session.execute(
            select(ExtractedData).where(ExtractedData.document_id == req.document_id)
        )).scalar_one_or_none()

    fields = {}
    confidence = None
    if data is not None:
        fields = dict(data.validated_data or data.raw_extracted or {})
        confidence = data.confidence_score
    elif node["zone"] != "after_classification":
        raise HTTPException(status_code=400, detail="This document has no extracted data yet — pick a processed one.")

    ctx = {
        "document_id": doc.id,
        "file_path": doc.file_path,
        "doc_type": doc.doc_type,
        "fields": fields if node["zone"] != "after_classification" else {},
        "validation_errors": [],
        "system": {
            "doc_type": doc.doc_type,
            "confidence_score": confidence,
            "validation_error_count": 0 if data is not None else None,
        },
    }
    # A test should show what the step *would* do, so ignore "applies to".
    result = await run_node({**node, "applies_to": []}, ctx)
    return {"document": {"id": doc.id, "filename": doc.filename, "doc_type": doc.doc_type}, "result": result}


@router.get("/documents/{document_id}/custom-checks")
async def get_custom_checks(document_id: str):
    from utils.custom_nodes import load_results
    return {"document_id": document_id, "zones": load_results(document_id)}
