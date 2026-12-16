"""
Pipeline configuration — per-step on/off switches, model and reasoning choice.
===============================================================================

Two layers, both stored as JSON under STORAGE_DIR like the other runtime settings:

  storage/pipeline_settings.json        the saved settings (Settings → Pipeline & Models)
  storage/pipeline_runs/<doc_id>.json   a snapshot taken when a document is submitted

Why a snapshot per document
---------------------------
The workflow runs on Mistral Studio (Temporal). An in-flight execution replays
its history, so the set of steps a document goes through must never change
while it is running. The snapshot is frozen at upload time and passed into the
workflow as input; editing the settings afterwards only affects new uploads.

Activities look up their model / reasoning override from the same snapshot,
keyed by document id (see platform_core/step_options.py).

Shape of a config (both the saved settings and a snapshot):

    {
      "apply_to_all": true,              # saved settings only — see below
      "steps": {
        "<step_key>": {
          "enabled": true,
          "model": "",                   # "" = the agent's own model
          "reasoning_effort": "",        # "" = model default; none|minimal|low|medium|high|xhigh
          "ocr_model": ""                # extraction only; "" = built-in default
        }
      },
      "custom_nodes": [...],             # Pipeline Builder steps (utils/custom_nodes.py)
      "validation_rules": [...]          # customer rules inside Validation (utils/validation_rules.py)
    }

`apply_to_all`: when true every upload uses the saved settings. When false the
Upload page asks for a per-upload config; uploads that send none (KYC, claims,
API callers) still fall back to the saved settings.
"""

from __future__ import annotations

import copy
import json
import logging
import os
import re
import threading

from config import settings

logger = logging.getLogger(__name__)

PIPELINE_SETTINGS_FILE = os.path.join(settings.STORAGE_DIR, "pipeline_settings.json")
PIPELINE_RUNS_DIR = os.path.join(settings.STORAGE_DIR, "pipeline_runs")

REASONING_VALUES = ("none", "minimal", "low", "medium", "high", "xhigh")

# Built-in OCR model used by utils/ocr.py when nothing is configured.
DEFAULT_OCR_MODEL = settings.OCR_MODEL

# ── Step catalogue ──────────────────────────────────────────────────────────
# `needs`     model capabilities (Mistral /v1/models `capabilities`) a model
#             must have to be offered for this step.
# `agent_env` the settings attribute holding the step's agent id. Model and
#             reasoning overrides apply only to calls made to this agent, so a
#             step that also calls helper agents (e.g. auto-verify → signature
#             and face agents) leaves those helpers untouched.
# `locked`    the step cannot be switched off — later steps depend on it.
# `feature`   only shown when that deployment feature flag is on.
STEPS: list[dict] = [
    {"key": "ingestion", "label": "Ingestion", "locked": True,
     "description": "Receives the file and checks for duplicates. No AI model."},
    {"key": "splitting", "label": "Document Splitting", "feature": "doc_splitting",
     "agent_env": "SPLITTER_AGENT_ID", "needs": ["completion_chat"],
     "description": "Detects several documents inside one file and splits them."},
    {"key": "quality_check", "label": "Quality Check", "agent_env": "PRE_VALIDATOR_AGENT_ID",
     "needs": ["completion_chat", "vision", "function_calling"],
     "description": "Blur, brightness, skew, readability and blank-page checks. Reads the page image."},
    {"key": "preprocessing", "label": "Pre Processing",
     "description": "Local image clean-up (skew, brightness, noise). No AI model."},
    {"key": "classification", "label": "Classification", "locked": True,
     "agent_env": "CLASSIFIER_AGENT_ID", "needs": ["completion_chat", "vision"],
     "description": "Decides the document type. Reads the page image."},
    {"key": "checklist", "label": "Checklist", "feature": "doc_checklist",
     "agent_env": "CHECKLIST_AGENT_ID", "needs": ["completion_chat"],
     "description": "Checks the upload batch has every required document type."},
    {"key": "fraud_check", "label": "Fraud Check", "kyc_only": True,
     "agent_env": "FRAUD_AGENT_ID", "needs": ["completion_chat", "function_calling"],
     "description": "Tampering and authenticity checks. KYC identity documents only."},
    {"key": "extraction", "label": "Extraction", "locked": True, "ocr": True,
     "agent_env": "GENERAL_EXTRACTOR_AGENT_ID", "needs": ["completion_chat", "function_calling"],
     "description": "OCR reads the document, then an LLM maps the text to template fields."},
    {"key": "validation", "label": "Validation", "agent_env": "VALIDATOR_AGENT_ID",
     "needs": ["completion_chat"],
     "description": "Checks the extracted fields against the template schema and business rules."},
    {"key": "auto_verify", "label": "Auto-Verification", "kyc_only": True,
     "agent_env": "AUTO_VERIFIER_AGENT_ID", "needs": ["completion_chat", "function_calling"],
     "description": "Signature and photo verification. KYC documents only."},
    {"key": "human_review", "label": "Human Review", "agent_env": "REVIEWER_AGENT_ID",
     "needs": ["completion_chat", "function_calling"],
     "description": "Scores the result and pauses for a reviewer below the threshold. Off = auto-approve."},
    {"key": "output", "label": "Output", "locked": True,
     "description": "Saves the final result. No AI model."},
]
STEP_BY_KEY = {s["key"]: s for s in STEPS}


def _default_enabled(step_key: str) -> bool:
    # Pre-processing keeps its .env default so existing deployments behave the same.
    if step_key == "preprocessing":
        return bool(settings.ENABLE_PREPROCESSING)
    return True


def default_step(step_key: str) -> dict:
    return {"enabled": _default_enabled(step_key), "model": "", "reasoning_effort": "", "ocr_model": ""}


def default_config() -> dict:
    return {"apply_to_all": True, "steps": {s["key"]: default_step(s["key"]) for s in STEPS},
            "custom_nodes": [], "validation_rules": []}


_MODEL_ID_RE = re.compile(r"^[A-Za-z0-9._:\-/]{0,128}$")


def normalize(config: dict | None, *, keep_apply_to_all: bool = True) -> dict:
    """Validate and fill a config. Unknown keys are dropped; locked steps forced on."""
    config = config or {}
    if not isinstance(config, dict):
        raise ValueError("Pipeline config must be a JSON object.")
    raw_steps = config.get("steps") or {}
    if not isinstance(raw_steps, dict):
        raise ValueError("'steps' must be an object keyed by step.")

    out_steps = {}
    for step in STEPS:
        key = step["key"]
        raw = raw_steps.get(key) or {}
        if not isinstance(raw, dict):
            raise ValueError(f"Step '{key}' must be an object.")
        cur = default_step(key)

        if "enabled" in raw:
            cur["enabled"] = bool(raw["enabled"])
        if step.get("locked"):
            cur["enabled"] = True

        if step.get("agent_env"):
            model = str(raw.get("model") or "").strip()
            if not _MODEL_ID_RE.match(model):
                raise ValueError(f"Invalid model id for step '{key}': {model!r}")
            cur["model"] = model
            effort = str(raw.get("reasoning_effort") or "").strip().lower()
            if effort in ("default", "auto"):
                effort = ""
            if effort and effort not in REASONING_VALUES:
                raise ValueError(
                    f"Invalid reasoning_effort for step '{key}': {effort!r}. "
                    f"Use one of {', '.join(REASONING_VALUES)} or leave empty."
                )
            cur["reasoning_effort"] = effort

        if step.get("ocr"):
            ocr_model = str(raw.get("ocr_model") or "").strip()
            if not _MODEL_ID_RE.match(ocr_model):
                raise ValueError(f"Invalid OCR model id: {ocr_model!r}")
            cur["ocr_model"] = ocr_model

        out_steps[key] = cur

    # Customer-built steps (Pipeline Builder canvas) — utils/custom_nodes.py.
    from utils.custom_nodes import normalize_nodes
    from utils.validation_rules import normalize_validation_rules
    result = {
        "steps": out_steps,
        "custom_nodes": normalize_nodes(config.get("custom_nodes")),
        # Customer validation rules (Pipeline Builder -> Validation step).
        "validation_rules": normalize_validation_rules(config.get("validation_rules")),
    }
    if keep_apply_to_all:
        result["apply_to_all"] = bool(config.get("apply_to_all", True))
    return result


# ── Saved settings ──────────────────────────────────────────────────────────

_lock = threading.Lock()


def load_pipeline_settings() -> dict:
    if os.path.exists(PIPELINE_SETTINGS_FILE):
        try:
            with open(PIPELINE_SETTINGS_FILE, encoding="utf-8") as f:
                return normalize(json.load(f))
        except Exception as e:
            logger.error(f"[Pipeline] Could not read {PIPELINE_SETTINGS_FILE}, using defaults: {e}")
    return default_config()


def save_pipeline_settings(config: dict) -> dict:
    cfg = normalize(config)
    os.makedirs(settings.STORAGE_DIR, exist_ok=True)
    with _lock:
        tmp = PIPELINE_SETTINGS_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(cfg, f, indent=2)
        os.replace(tmp, PIPELINE_SETTINGS_FILE)
    logger.info("[Pipeline] Settings saved")
    return cfg


# ── Per-document snapshots ──────────────────────────────────────────────────

_SAFE_ID_RE = re.compile(r"^[A-Za-z0-9_\-]{1,128}$")


def _snapshot_path(document_id: str) -> str:
    if not _SAFE_ID_RE.match(str(document_id)):
        raise ValueError(f"Unsafe document id for pipeline snapshot: {document_id!r}")
    return os.path.join(PIPELINE_RUNS_DIR, f"{document_id}.json")


def write_snapshot(document_id: str, config: dict | None = None) -> dict:
    """Freeze the config a document will run with. None = the saved settings."""
    saved = load_pipeline_settings()
    if config is None:
        snap = {"steps": saved["steps"], "custom_nodes": saved.get("custom_nodes", []),
                "validation_rules": saved.get("validation_rules", [])}
    else:
        had_nodes = isinstance(config, dict) and "custom_nodes" in config
        had_rules = isinstance(config, dict) and "validation_rules" in config
        snap = normalize(config, keep_apply_to_all=False)
        if not had_nodes:
            # A per-upload choice only covers built-in steps; custom steps
            # always come from the saved pipeline.
            snap["custom_nodes"] = saved.get("custom_nodes", [])
        if not had_rules:
            # Same for the customer's validation rules.
            snap["validation_rules"] = saved.get("validation_rules", [])
    os.makedirs(PIPELINE_RUNS_DIR, exist_ok=True)
    path = _snapshot_path(document_id)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(snap, f, indent=2)
    os.replace(tmp, path)
    return snap


def read_snapshot(document_id: str) -> dict | None:
    try:
        path = _snapshot_path(document_id)
    except ValueError:
        return None
    if not os.path.exists(path):
        return None
    try:
        with open(path, encoding="utf-8") as f:
            return normalize(json.load(f), keep_apply_to_all=False)
    except Exception as e:
        logger.warning(f"[Pipeline] Unreadable snapshot for {document_id}: {e}")
        return None


def ensure_snapshot(document_id: str) -> dict:
    """The document's snapshot, taking one from the saved settings if it has none."""
    return read_snapshot(document_id) or write_snapshot(document_id)


def copy_snapshot(src_document_id: str, dst_document_id: str) -> dict:
    """Split children run with their parent's settings."""
    snap = read_snapshot(src_document_id)
    return write_snapshot(dst_document_id, copy.deepcopy(snap) if snap else None)


def delete_snapshot(document_id: str) -> None:
    try:
        os.remove(_snapshot_path(document_id))
    except (OSError, ValueError):
        pass


def step_options(document_id: str | None, step_key: str | None) -> dict | None:
    """Model / reasoning options for one step of one document, or None."""
    if not document_id or not step_key:
        return None
    snap = read_snapshot(document_id)
    if not snap:
        return None
    return snap["steps"].get(step_key)


def workflow_input(snapshot: dict) -> dict:
    """
    The compact form passed to the workflow: {step_key: enabled}, plus
    "custom.<slot>": True for every slot holding an enabled custom step. The
    workflow only needs to know *whether* to run a slot; the activity reads
    the node definitions from the snapshot itself.
    """
    out = {k: bool(v.get("enabled", True)) for k, v in snapshot["steps"].items()}
    for node in snapshot.get("custom_nodes") or []:
        if node.get("enabled", True):
            out[f"custom.{node['zone']}"] = True
    if any(r.get("enabled", True) for r in snapshot.get("validation_rules") or []):
        # Only whether to run them; the activity reads the rules from the snapshot.
        out["validation_rules"] = True
    return out


def custom_nodes_for(document_id: str) -> list[dict]:
    snap = read_snapshot(document_id)
    return (snap or {}).get("custom_nodes") or []


def parse_upload_config(raw: str | None) -> dict | None:
    """Parse the optional `pipeline_config` JSON sent with an upload."""
    if raw is None or not str(raw).strip():
        return None
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as e:
        raise ValueError(f"pipeline_config is not valid JSON: {e}")
    return normalize(data, keep_apply_to_all=False)
