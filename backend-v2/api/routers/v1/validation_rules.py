"""
Validation Rules API — customer-defined rules inside the Validation step.

  GET  /validation-rules/meta                severities, operators, limits, the slot's fields
  GET  /validation-rules                     the saved rules
  PUT  /validation-rules                     replace the saved rules (rest of the pipeline untouched)
  POST /validation-rules/compile             name + description → plan (rules and/or AI checks)
  POST /validation-rules/test                run one rule against a processed document
  GET  /documents/{id}/validation-rules      the rule results recorded for a document

The Pipeline Builder saves rules together with the rest of the pipeline
through PUT /settings/pipeline (`validation_rules`); these endpoints are the
same model for API callers and for editing rules on their own. Either way,
every upload's pipeline snapshot freezes the rules it runs with.
"""

import logging

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

logger = logging.getLogger(__name__)
router = APIRouter(tags=["Validation Rules"])


@router.get("/validation-rules/meta")
async def get_validation_rules_meta():
    from utils.custom_nodes import OPERATORS, MAX_VALIDATION_RULES, MAX_RULES, MAX_AI_CHECKS, VALIDATION_ZONE
    from utils.validation_rules import SEVERITIES
    return {
        "zone": VALIDATION_ZONE,
        "severities": SEVERITIES,
        "operators": OPERATORS,
        "limits": {"rules": MAX_VALIDATION_RULES, "checks_per_rule": MAX_RULES, "ai_checks_per_rule": MAX_AI_CHECKS},
    }


@router.get("/validation-rules")
async def list_validation_rules():
    from utils.pipeline_config import load_pipeline_settings
    return {"rules": load_pipeline_settings().get("validation_rules", [])}


class SaveRulesRequest(BaseModel):
    rules: list[dict] = Field(default_factory=list)


@router.put("/validation-rules")
async def save_validation_rules(req: SaveRulesRequest):
    from utils.pipeline_config import load_pipeline_settings, save_pipeline_settings
    try:
        saved = save_pipeline_settings({**load_pipeline_settings(), "validation_rules": req.rules})
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return {"rules": saved.get("validation_rules", [])}


class CompileRuleRequest(BaseModel):
    name: str = ""
    description: str
    applies_to: list[str] = Field(default_factory=list)


@router.post("/validation-rules/compile")
async def compile_validation_rule(req: CompileRuleRequest):
    """Turn the description into code rules where possible and AI checks only where needed."""
    from utils.node_builder import compile_plan
    from utils.custom_nodes import VALIDATION_ZONE_KEY
    try:
        return await compile_plan(req.name, req.description, VALIDATION_ZONE_KEY, req.applies_to)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


class TestRuleRequest(BaseModel):
    rule: dict
    document_id: str


@router.post("/validation-rules/test")
async def test_validation_rule(req: TestRuleRequest):
    """Run one rule against a document's saved extracted data. Saves nothing."""
    from sqlalchemy import select
    from db.database import AsyncSessionLocal
    from db.models import Document, ExtractedData
    from utils.custom_nodes import run_node
    from utils.validation_rules import build_context, normalize_validation_rule

    try:
        rule = normalize_validation_rule({**req.rule, "enabled": True})
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))

    async with AsyncSessionLocal() as session:
        doc = (await session.execute(select(Document).where(Document.id == req.document_id))).scalar_one_or_none()
        if not doc:
            raise HTTPException(status_code=404, detail="Document not found")
        data = (await session.execute(
            select(ExtractedData).where(ExtractedData.document_id == req.document_id)
        )).scalar_one_or_none()
    if data is None:
        raise HTTPException(status_code=400, detail="This document has no extracted data yet — pick a processed one.")

    ctx = build_context(doc.id, doc.file_path, doc.doc_type, dict(data.validated_data or data.raw_extracted or {}))
    # A test shows what the rule *would* do, so "applies to" is ignored.
    result = await run_node({**rule, "applies_to": []}, ctx)
    return {"document": {"id": doc.id, "filename": doc.filename, "doc_type": doc.doc_type}, "result": result}


@router.get("/documents/{document_id}/validation-rules")
async def get_document_validation_rules(document_id: str):
    from utils.custom_nodes import load_results, VALIDATION_ZONE_KEY
    zone = next((z for z in load_results(document_id) if z.get("zone") == VALIDATION_ZONE_KEY), None)
    return {
        "document_id": document_id,
        "decision": (zone or {}).get("decision"),
        "results": (zone or {}).get("results", []),
        "at": (zone or {}).get("at"),
    }
