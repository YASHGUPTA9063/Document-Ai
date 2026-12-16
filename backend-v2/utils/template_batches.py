"""
Batch Template Generation
=========================
Builds extraction templates from a set of uploaded sample files in one go.

The customer uploads one or many files (PDF, image, DOCX) and ticks whether
they are all *related* (the same kind of document) or *unrelated*:

  related   -> every page of every file is a sample of ONE document type, so
               the whole upload produces exactly one template.
  unrelated -> the pages are sorted into categories first. Inside a single
               PDF, a business page and a sports page become two categories;
               across files, files of the same category are pooled. One
               template is proposed per category.

Nothing is written by the analysis. It produces a *proposal* (one group per
category, with the pages it came from and the generated fields) that the
customer reviews, renames or drops, and then saves (`apply_batch`).

Each upload is its own folder: saved templates live in that upload's
batch.json and are never merged with another upload's. Because the pipeline
can use only one template per document type, a folder template is also
*activated* (copied into templates.json) when the customer chooses "Use in
pipeline" — see the section at the end of this file.

Every upload is one "batch" — the slot the Templates page shows in its upload
history, with its upload time and file count. Each batch lives in its own
folder, `storage/template_batches/<batch_id>/`, holding the uploaded files and
`batch.json`. One folder per batch (rather than one shared JSON file) means two
API workers updating two different batches never overwrite each other.

The pure helpers (grouping, field validation, merging) do not touch the
network, so they are unit-tested in tests/test_template_batches.py.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import shutil
import threading
import uuid
from datetime import datetime, timedelta, timezone

from config import settings

logger = logging.getLogger(__name__)

BATCHES_DIR = os.path.join(settings.STORAGE_DIR, "template_batches")

# ─── Limits ──────────────────────────────────────────────────────────────────
MAX_FILES_PER_BATCH = 20
MAX_FILE_BYTES = 25 * 1024 * 1024          # 25 MB per sample file
MAX_TOTAL_PAGES = 100                      # across the whole upload; caps OCR + LLM cost
ALLOWED_EXTENSIONS = {".pdf", ".png", ".jpg", ".jpeg", ".webp", ".docx"}

PAGES_PER_CATEGORIZE_CALL = 8              # pages sent to the categoriser at once
PAGE_CHARS_FOR_CATEGORIZING = 1500         # enough to recognise a page's type
SAMPLE_CHARS = 6000                        # per sample sent to the field generator
MAX_SAMPLES_PER_GROUP = 4
MAX_SAMPLE_CHARS_TOTAL = 20000
FIELD_GENERATION_CONCURRENCY = 3

# A batch still "processing" this long after its last update was interrupted
# (the API process restarted mid-analysis). It is shown as failed so the slot
# does not spin forever.
STALE_AFTER = timedelta(minutes=15)

VALID_FIELD_TYPES = {"Text", "Number", "Date", "Boolean", "Array of Text", "Array of Objects"}

# Added to a template marked KYC, exactly as the single-file generator does.
KYC_IMAGE_FIELDS = [
    {"key": "signature_image", "label": "Signature", "type": "Image", "required": False,
     "description": "Handwritten signature extracted from the KYC document."},
    {"key": "photo_image", "label": "Photo", "type": "Image", "required": False,
     "description": "Cardholder photograph extracted from the KYC document."},
    {"key": "signature_detected", "label": "Signature Detected", "type": "Boolean", "required": False,
     "description": "Whether a handwritten signature was found in the document."},
    {"key": "photo_detected", "label": "Photo Detected", "type": "Boolean", "required": False,
     "description": "Whether a cardholder photo was found in the document."},
]

_lock = threading.Lock()


# ═════════════════════════════════════════════════════════════════════════════
# Pure helpers
# ═════════════════════════════════════════════════════════════════════════════

def normalize_key(name: str | None) -> str:
    """'Sports Match Report' -> 'sports_match_report' (the templates.json key form)."""
    text = (name or "").strip().lower()
    text = re.sub(r"[^a-z0-9]+", "_", text)
    return text.strip("_")


def label_from_key(key: str) -> str:
    return " ".join(w.capitalize() for w in (key or "").split("_") if w)


def validate_fields(raw_fields) -> list[dict]:
    """
    Clean an LLM-generated field list: drop malformed entries, snake_case the
    keys, coerce unknown types to Text, and de-duplicate keys (first one wins).
    """
    if not isinstance(raw_fields, list):
        return []
    out: list[dict] = []
    seen: set[str] = set()
    for f in raw_fields:
        if not isinstance(f, dict):
            continue
        key = normalize_key(str(f.get("key") or f.get("label") or ""))
        if not key or key in seen:
            continue
        t = str(f.get("type", "Text")).strip()
        if t not in VALID_FIELD_TYPES and t != "Image":
            t = "Text"
        seen.add(key)
        out.append({
            "key": key,
            "label": str(f.get("label") or label_from_key(key)).strip(),
            "type": t,
            "required": bool(f.get("required", False)),
            "description": str(f.get("description", "")).strip(),
        })
    return out


def merge_fields(existing: list[dict], incoming: list[dict]) -> tuple[list[dict], list[str]]:
    """
    Merge `incoming` into `existing` without touching existing fields.

    Existing fields keep every property the customer may have edited (label,
    weight, required, use_vlm …); only keys the template does not have yet are
    appended. Returns (merged_fields, added_keys).
    """
    merged = [dict(f) for f in (existing or [])]
    have = {f.get("key") for f in merged}
    added: list[str] = []
    for f in incoming or []:
        key = f.get("key")
        if key and key not in have:
            merged.append(dict(f))
            have.add(key)
            added.append(key)
    return merged, added


def build_segments(file_id: str, page_labels: list[dict]) -> list[dict]:
    """
    Cut one file's labelled pages into segments: runs of consecutive pages
    that form one sample document.

    A new segment starts on the first page, when the category changes, or when
    the categoriser says a page starts a new document (two invoices back to
    back are two samples of the same category, not one long invoice).

    page_labels: [{"page": 1-based, "category": str, "is_first_page": bool}]
    Returns:     [{"file_id", "category", "pages": [1-based ...]}]
    """
    segments: list[dict] = []
    for lab in sorted(page_labels, key=lambda p: p["page"]):
        cat = lab["category"]
        current = segments[-1] if segments else None
        if (current is None or current["category"] != cat or lab.get("is_first_page")):
            segments.append({"file_id": file_id, "category": cat, "pages": [lab["page"]]})
        else:
            current["pages"].append(lab["page"])
    return segments


def group_segments(segments: list[dict], aliases: dict[str, str] | None = None) -> dict[str, list[dict]]:
    """
    Pool segments from every file by (canonical) category.

    aliases maps a detected category to its canonical name (from the merge
    step); categories not in it map to themselves. Group order follows first
    appearance, so the proposal reads in upload order.
    """
    aliases = aliases or {}
    groups: dict[str, list[dict]] = {}
    for seg in segments:
        canonical = aliases.get(seg["category"], seg["category"])
        groups.setdefault(canonical, []).append(seg)
    return groups


def summarise_sources(segments: list[dict], files_by_id: dict[str, dict]) -> list[dict]:
    """One entry per file: which of its pages went into this group."""
    by_file: dict[str, list[int]] = {}
    for seg in segments:
        by_file.setdefault(seg["file_id"], []).extend(seg["pages"])
    out = []
    for file_id, pages in by_file.items():
        f = files_by_id.get(file_id, {})
        out.append({
            "file_id": file_id,
            "filename": f.get("filename", file_id),
            "pages": sorted(set(pages)),
            "page_count": f.get("page_count", 0),
        })
    return out


def parse_page_labels(raw, expected_pages: list[int], previous_category: str | None) -> list[dict]:
    """
    Turn the categoriser's JSON into one label per expected page.

    A page the model skipped inherits the previous page's category as a
    continuation, so one missing entry never splits a document in two.
    """
    entries = []
    if isinstance(raw, dict):
        entries = raw.get("pages") or []
    elif isinstance(raw, list):
        entries = raw
    by_page: dict[int, dict] = {}
    for e in entries:
        if not isinstance(e, dict):
            continue
        try:
            page = int(e.get("page"))
        except (TypeError, ValueError):
            continue
        by_page[page] = e

    labels = []
    prev = previous_category
    for page in expected_pages:
        e = by_page.get(page)
        cat = normalize_key(str(e.get("category"))) if e else ""
        if not cat:
            labels.append({
                "page": page, "category": prev or "uncategorized",
                "label": label_from_key(prev or "uncategorized"), "description": "",
                "is_first_page": prev is None,
            })
            continue
        labels.append({
            "page": page,
            "category": cat,
            "label": str(e.get("label") or label_from_key(cat)).strip(),
            "description": str(e.get("description") or "").strip(),
            "is_first_page": bool(e.get("is_first_page")) or prev is None,
        })
        prev = cat
    return labels


def parse_merge_groups(raw, detected: list[str], existing_keys: set[str]) -> tuple[dict[str, str], dict[str, str]]:
    """
    Turn the merger's JSON into (aliases, labels).

    Defensive: a detected category the model left out maps to itself; one it
    listed twice keeps its first group.
    """
    aliases: dict[str, str] = {}
    labels: dict[str, str] = {}
    groups = raw.get("groups") if isinstance(raw, dict) else None
    for g in groups or []:
        if not isinstance(g, dict):
            continue
        canonical = normalize_key(str(g.get("category") or ""))
        if not canonical:
            continue
        for m in g.get("members") or []:
            m = normalize_key(str(m))
            if m in detected and m not in aliases:
                aliases[m] = canonical
        labels.setdefault(canonical, str(g.get("label") or label_from_key(canonical)).strip())
    for d in detected:
        aliases.setdefault(d, d)
    return aliases, labels


# ═════════════════════════════════════════════════════════════════════════════
# Batch storage (one folder per batch)
# ═════════════════════════════════════════════════════════════════════════════

def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def batch_dir(batch_id: str) -> str:
    if not re.fullmatch(r"[a-f0-9]{32}", batch_id or ""):
        raise ValueError("Invalid batch id")
    return os.path.join(BATCHES_DIR, batch_id)


def _batch_file(batch_id: str) -> str:
    return os.path.join(batch_dir(batch_id), "batch.json")


def save_batch(record: dict) -> dict:
    record["updated_at"] = _now()
    path = _batch_file(record["id"])
    tmp = path + ".tmp"
    with _lock:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(record, f, indent=2)
        os.replace(tmp, path)
    return record


def _mark_stale(record: dict) -> dict:
    if record.get("status") != "processing":
        return record
    try:
        updated = datetime.fromisoformat(record.get("updated_at") or record.get("created_at"))
    except (TypeError, ValueError):
        return record
    if datetime.now(timezone.utc) - updated > STALE_AFTER:
        record["status"] = "failed"
        record["error"] = "Analysis was interrupted (the server restarted). Upload the files again."
        save_batch(record)
    return record


def load_batch(batch_id: str) -> dict | None:
    try:
        path = _batch_file(batch_id)
    except ValueError:
        return None
    if not os.path.exists(path):
        return None
    with open(path, encoding="utf-8") as f:
        return _mark_stale(json.load(f))


def list_batches() -> list[dict]:
    """Every upload slot, newest first. Discarded batches are gone (their folder is removed)."""
    if not os.path.isdir(BATCHES_DIR):
        return []
    out = []
    for name in os.listdir(BATCHES_DIR):
        try:
            rec = load_batch(name)
        except Exception as e:  # a half-written file must not break the whole list
            logger.warning(f"[TemplateBatch] Skipping unreadable batch {name}: {e}")
            continue
        if rec:
            out.append(rec)
    out.sort(key=lambda r: r.get("created_at") or "", reverse=True)
    return out


def delete_batch(batch_id: str) -> dict | None:
    """
    Delete an upload and everything that came from it:

      - its folder: sample files and its saved templates;
      - any of its templates the pipeline is using (live templates whose
        source_batch is this upload), even if they were edited since;
      - document types this upload added to the classifier, once no live
        template uses them. Types the customer configured by hand, or that
        another upload added, are never touched.

    Templates of the same type made by hand or from another upload stay.
    Returns what was removed, or None when there is no such upload.
    """
    path = batch_dir(batch_id)
    if not os.path.isdir(path):
        return None
    record = None
    try:
        with open(os.path.join(path, "batch.json"), encoding="utf-8") as f:
            record = json.load(f)
    except Exception as e:
        logger.warning(f"[TemplateBatch] {batch_id}: batch.json unreadable, removing folder only: {e}")

    removed_templates: list[str] = []
    removed_types: list[str] = []
    if record:
        from utils.templates import save_templates_to_file
        live = _live_templates()
        removed_templates = [k for k, v in live.items()
                             if isinstance(v, dict) and v.get("source_batch") == batch_id]
        if removed_templates:
            for k in removed_templates:
                live.pop(k, None)
            save_templates_to_file(live)

        mine = set(record.get("added_classifier_types") or [])
        drop = {k for k in mine if k not in live}
        if drop:
            from utils.classification_config import load_classification_config, save_classification_config
            doc_types = load_classification_config()
            kept = [t for t in doc_types if normalize_key(t) not in drop]
            removed_types = [t for t in doc_types if normalize_key(t) in drop]
            if removed_types:
                save_classification_config(kept)

    shutil.rmtree(path, ignore_errors=True)
    logger.info(f"[TemplateBatch] Deleted upload {batch_id}: templates removed from the pipeline "
                f"{removed_templates}, classifier types removed {removed_types}")
    return {"removed_templates": removed_templates, "removed_types": removed_types,
            "folder_templates": list((record or {}).get("templates") or {})}


def new_batch(related: bool, template_name: str | None) -> dict:
    batch_id = uuid.uuid4().hex
    os.makedirs(os.path.join(batch_dir(batch_id), "files"), exist_ok=True)
    record = {
        "id": batch_id,
        "created_at": _now(),
        "related": bool(related),
        "template_name": (template_name or "").strip() or None,
        "status": "processing",
        "progress": {"stage": "uploading", "done": 0, "total": 0, "message": "Saving files"},
        "files": [],
        "groups": [],
        "error": None,
        "applied_at": None,
        "applied_templates": [],
    }
    return save_batch(record)


def store_file(record: dict, filename: str, content: bytes) -> dict:
    """Write one uploaded sample into the batch folder and register it."""
    file_id = uuid.uuid4().hex[:12]
    safe = os.path.basename(filename or "upload") or "upload"
    stored = f"{file_id}_{safe}"
    with open(os.path.join(batch_dir(record["id"]), "files", stored), "wb") as f:
        f.write(content)
    entry = {"file_id": file_id, "filename": safe, "stored_name": stored,
             "size": len(content), "page_count": 0, "error": None}
    record["files"].append(entry)
    return entry


def _file_path(record: dict, entry: dict) -> str:
    return os.path.join(batch_dir(record["id"]), "files", entry["stored_name"])


# ═════════════════════════════════════════════════════════════════════════════
# LLM calls
# ═════════════════════════════════════════════════════════════════════════════

def _prompts():
    from platform_core.prompts.manager import PromptManager
    return PromptManager()


async def _llm_json(prompt: str) -> dict:
    """One JSON-mode chat completion on the text model, parsed defensively."""
    from platform_core.adapters.resilient_mistral import get_mistral_client
    from platform_core.agent_loop import _extract_text, _parse_json_response

    response = await get_mistral_client().chat.complete_async(
        model=settings.LLM_TEXT_MODEL,
        messages=[{"role": "user", "content": prompt}],
        response_format={"type": "json_object"},
        temperature=settings.LLM_TEMPERATURE,
        max_tokens=settings.LLM_MAX_TOKENS,
    )
    content = _extract_text(response.choices[0].message.content)
    parsed = _parse_json_response(content)
    return parsed if isinstance(parsed, (dict, list)) else {}


def _clip(text: str, limit: int) -> str:
    text = (text or "").strip()
    if len(text) <= limit:
        return text
    head = int(limit * 0.7)
    return text[:head] + "\n…\n" + text[-(limit - head):]


async def _categorize_file(filename: str, pages_md: list[str], known: dict[str, str]) -> list[dict]:
    """
    Label every page of one file with a category, in chunks of a few pages.

    `known` (category -> label) grows as pages are labelled and is passed into
    every later call, so the model reuses "invoice" instead of coining "bill"
    for the second file.
    """
    prompts = _prompts()
    total = len(pages_md)
    labels: list[dict] = []
    previous = None
    for start in range(0, total, PAGES_PER_CATEGORIZE_CALL):
        chunk = list(range(start + 1, min(start + PAGES_PER_CATEGORIZE_CALL, total) + 1))
        pages_text = "\n\n".join(
            f"=== Page {p} ===\n{_clip(pages_md[p - 1], PAGE_CHARS_FOR_CATEGORIZING) or '[no text on this page]'}"
            for p in chunk
        )
        known_text = "\n".join(f"- {k} ({v})" for k, v in known.items()) or "(none yet)"
        context = ""
        if previous:
            context = (f"The page just before page {chunk[0]} was categorised as "
                       f"\"{previous}\". Mark page {chunk[0]} is_first_page=false if it continues that document.")
        prompt = prompts.render(
            "template_page_categorizer",
            filename=filename, total_pages=total, known_categories=known_text,
            previous_page_context=context, pages_text=pages_text,
        )
        try:
            raw = await _llm_json(prompt)
        except Exception as e:
            logger.warning(f"[TemplateBatch] Categoriser failed for {filename} pages {chunk}: {e}")
            raw = {}
        chunk_labels = parse_page_labels(raw, chunk, previous)
        for lab in chunk_labels:
            known.setdefault(lab["category"], lab["label"])
        labels.extend(chunk_labels)
        previous = chunk_labels[-1]["category"] if chunk_labels else previous
    return labels


async def _merge_categories(detected: dict[str, dict], existing_keys: set[str]) -> tuple[dict, dict]:
    """Ask the model which detected categories are the same document type."""
    if len(detected) <= 1 and not (set(detected) & existing_keys):
        only = next(iter(detected), None)
        return ({only: only} if only else {}), ({only: detected[only]["label"]} if only else {})
    cat_text = "\n".join(
        f"- {k}: {v['label']} — {v['description']} | sample: {_clip(v['snippet'], 300)!r}"
        for k, v in detected.items()
    )
    prompt = _prompts().render(
        "template_category_merger",
        existing_templates="\n".join(f"- {k}" for k in sorted(existing_keys)) or "(none)",
        categories=cat_text,
    )
    try:
        raw = await _llm_json(prompt)
    except Exception as e:
        logger.warning(f"[TemplateBatch] Category merge failed, keeping categories as detected: {e}")
        raw = {}
    aliases, labels = parse_merge_groups(raw, list(detected), existing_keys)
    for k, v in detected.items():
        labels.setdefault(aliases[k], v["label"])
    return aliases, labels


async def _generate_group_fields(samples: list[str], name_hint: str | None) -> dict:
    """Generate one template (name + fields) from several samples of one document type."""
    budget = MAX_SAMPLE_CHARS_TOTAL
    blocks = []
    for i, text in enumerate(samples[:MAX_SAMPLES_PER_GROUP], 1):
        piece = _clip(text, min(SAMPLE_CHARS, budget))
        if not piece:
            continue
        budget -= len(piece)
        blocks.append(f"--- Sample {i} ---\n{piece}")
        if budget <= 500:
            break
    prompt = _prompts().render(
        "template_multi_generator",
        sample_count=len(blocks),
        name_hint=f" (a '{name_hint}' document)" if name_hint else "",
        samples="\n\n".join(blocks),
    )
    raw = await _llm_json(prompt)
    if isinstance(raw, list):           # model returned the bare field list
        raw = {"fields": raw}
    fields = raw.get("fields")
    if fields is None:                  # tolerate {"anything": [...]}
        fields = next((v for v in raw.values() if isinstance(v, list)), [])
    return {
        "name": normalize_key(str(raw.get("name") or "")),
        "label": str(raw.get("label") or "").strip(),
        "description": str(raw.get("description") or "").strip(),
        "has_photo_or_signature": bool(raw.get("has_photo_or_signature")),
        "fields": validate_fields(fields),
    }


# ═════════════════════════════════════════════════════════════════════════════
# The analysis job
# ═════════════════════════════════════════════════════════════════════════════

# Mistral OCR marks every picture it finds on a page as ![img-0.jpeg](img-0.jpeg).
_IMAGE_PLACEHOLDER = re.compile(r"!\[[^\]]*\]\([^)]*\)")


def _has_embedded_image(samples: list[str]) -> bool:
    """
    True when OCR found at least one picture in the samples. Guards the AI's
    "has a photo or signature" call: a typed "Signed by: …" line is not a
    signature image, so without a picture the KYC option is never pre-ticked.
    """
    return any(_IMAGE_PLACEHOLDER.search(s or "") for s in samples)


def _progress(record: dict, stage: str, done: int, total: int, message: str) -> None:
    record["progress"] = {"stage": stage, "done": done, "total": total, "message": message}
    save_batch(record)


async def analyze_batch(batch_id: str) -> None:
    """
    Background job: OCR every file, sort pages into categories (unrelated
    mode), and generate one proposed template per category. Leaves the batch
    at status "ready" for the customer to review, or "failed" with a reason.
    """
    record = load_batch(batch_id)
    if not record:
        return
    try:
        await _analyze(record)
    except Exception as e:
        logger.exception(f"[TemplateBatch] Analysis of {batch_id} failed")
        record["status"] = "failed"
        record["error"] = str(e) or e.__class__.__name__
        save_batch(record)


async def _analyze(record: dict) -> None:
    from utils.ocr import extract_with_ocr
    from utils.templates import load_templates

    files = record["files"]
    files_by_id = {f["file_id"]: f for f in files}

    # ── 1. OCR every file, page by page ──────────────────────────────────────
    pages_by_file: dict[str, list[str]] = {}
    total_pages = 0
    for i, entry in enumerate(files):
        _progress(record, "reading", i, len(files), f"Reading {entry['filename']}")
        try:
            ocr = await asyncio.to_thread(extract_with_ocr, _file_path(record, entry), "unknown")
            pages = sorted(ocr.get("pages") or [], key=lambda p: p.get("index", 0))
            md = [p.get("markdown", "") or "" for p in pages]
            if not any(t.strip() for t in md):
                raise ValueError("no readable text was found")
        except Exception as e:
            logger.warning(f"[TemplateBatch] OCR failed for {entry['filename']}: {e}")
            entry["error"] = f"Could not read this file: {e}"
            continue
        if total_pages + len(md) > MAX_TOTAL_PAGES:
            entry["error"] = (f"Skipped: the upload is over the {MAX_TOTAL_PAGES}-page limit "
                              f"for template generation.")
            continue
        entry["page_count"] = len(md)
        total_pages += len(md)
        pages_by_file[entry["file_id"]] = md

    if not pages_by_file:
        # Surface the first real cause (an expired API key, a corrupt PDF …)
        # so the slot says what went wrong, not just that something did.
        reasons = [f["error"] for f in files if f.get("error")]
        detail = reasons[0].replace("Could not read this file: ", "") if reasons else ""
        raise ValueError("None of the uploaded files could be read" + (f": {detail}" if detail else "."))

    existing = load_templates() or {}
    existing_keys = {normalize_key(k) for k in existing}

    # ── 2. Decide the groups ─────────────────────────────────────────────────
    if record["related"]:
        segments = [
            {"file_id": fid, "category": "_all", "pages": list(range(1, len(md) + 1))}
            for fid, md in pages_by_file.items()
        ]
        grouped = {"_all": segments}
        labels: dict[str, str] = {}
    else:
        known: dict[str, str] = {k: label_from_key(k) for k in sorted(existing_keys)}
        all_segments: list[dict] = []
        detected: dict[str, dict] = {}
        done = 0
        for fid, md in pages_by_file.items():
            entry = files_by_id[fid]
            _progress(record, "sorting", done, total_pages,
                      f"Sorting the pages of {entry['filename']} into categories")
            page_labels = await _categorize_file(entry["filename"], md, known)
            done += len(md)
            for lab in page_labels:
                d = detected.setdefault(lab["category"], {
                    "label": lab["label"], "description": lab["description"],
                    "snippet": md[lab["page"] - 1],
                })
                if not d["description"] and lab["description"]:
                    d["description"] = lab["description"]
            all_segments.extend(build_segments(fid, page_labels))

        _progress(record, "grouping", 0, 1, "Matching categories across files")
        aliases, labels = await _merge_categories(detected, existing_keys)
        grouped = group_segments(all_segments, aliases)

    # ── 3. One proposed template per group ───────────────────────────────────
    sem = asyncio.Semaphore(FIELD_GENERATION_CONCURRENCY)
    group_items = list(grouped.items())
    finished = 0

    async def build(category: str, segs: list[dict]) -> dict:
        nonlocal finished
        samples = [
            "\n\n".join(pages_by_file[s["file_id"]][p - 1] for p in s["pages"])
            for s in segs
        ]
        hint = record.get("template_name") if record["related"] else labels.get(category)
        async with sem:
            try:
                gen = await _generate_group_fields(samples, hint)
                error = None if gen["fields"] else "The AI returned no usable fields for these pages."
            except Exception as e:
                logger.warning(f"[TemplateBatch] Field generation failed for {category}: {e}")
                gen, error = {"name": "", "label": "", "description": "",
                              "has_photo_or_signature": False, "fields": []}, str(e)
        finished += 1
        _progress(record, "generating", finished, len(group_items), "Designing template fields")

        if record["related"]:
            key = normalize_key(record.get("template_name") or "") or gen["name"] or "new_template"
            label = record.get("template_name") or gen["label"] or label_from_key(key)
        else:
            key = category if category in existing_keys else (category or gen["name"])
            label = labels.get(category) or gen["label"] or label_from_key(key)
        existing_fields = (existing.get(key) or {}).get("fields", []) if key in existing_keys else []
        _, new_keys = merge_fields(existing_fields, gen["fields"])
        return {
            "group_id": uuid.uuid4().hex[:8],
            "key": key,
            "name": label,
            "description": gen["description"],
            "exists": key in existing_keys,
            "existing_field_count": len(existing_fields),
            "new_field_keys": new_keys,
            "sources": summarise_sources(segs, files_by_id),
            "sample_count": len(segs),
            "page_count": sum(len(s["pages"]) for s in segs),
            "fields": gen["fields"],
            # Pre-ticks "KYC document" (photo / signature cropping) when the AI
            # sees a person's photo or signature in the samples — any ID-like
            # document, no type names hard-coded. The customer can untick it.
            "is_kyc": bool((existing.get(key) or {}).get("is_kyc")) or (
                gen.get("has_photo_or_signature", False) and _has_embedded_image(samples)),
            "use_vlm": bool((existing.get(key) or {}).get("use_vlm")) if key in existing_keys else False,
            "error": error,
        }

    _progress(record, "generating", 0, len(group_items), "Designing template fields")
    groups = await asyncio.gather(*(build(c, s) for c, s in group_items))

    record["groups"] = list(groups)
    record["status"] = "ready"
    record["progress"] = {"stage": "ready", "done": 1, "total": 1,
                          "message": f"{len(groups)} template(s) ready for review"}
    save_batch(record)
    logger.info(f"[TemplateBatch] {record['id']} ready: {[g['key'] for g in groups]}")


# ═════════════════════════════════════════════════════════════════════════════
# Saving a reviewed proposal: per-upload folders + the active set
# ═════════════════════════════════════════════════════════════════════════════
#
# Every upload is its own folder: the templates it produced are stored in its
# batch.json under "templates", and never mixed with another upload's.
#
# The pipeline, though, can use only ONE template per document type (it looks
# a template up by the classified doc_type in templates.json). So a folder's
# template is either *active* — copied into templates.json, used for real
# documents — or kept only in its folder. It is activated on save when the
# customer leaves "Use in pipeline" ticked (the default when no other upload
# has that type yet), or later with activate_template(). Activating replaces
# whatever template of that type was active; it never merges two uploads.

def _live_templates() -> dict:
    from utils.templates import load_templates
    return load_templates() or {}


def _ensure_classifier_types(keys, record: dict | None = None) -> list[str]:
    """
    A template whose type the classifier can never output is never used.
    Types this call adds are remembered on the upload's record, so deleting
    that upload can take them away again (and only them).
    """
    from utils.classification_config import load_classification_config, save_classification_config
    doc_types = load_classification_config()
    have = {normalize_key(t) for t in doc_types}
    added = [k for k in keys if k not in have]
    if added:
        save_classification_config(doc_types + added)
        logger.info(f"[TemplateBatch] Added classifier types: {added}")
        if record is not None:
            mine = record.setdefault("added_classifier_types", [])
            mine.extend(k for k in added if k not in mine)
    return added


def _activate_into(live: dict, record: dict, key: str) -> None:
    """Copy one folder template into the live set, replacing that type."""
    import copy
    tpl = copy.deepcopy(record["templates"][key])
    tpl["source_batch"] = record["id"]
    tpl["activated_at"] = _now()
    for f in tpl.get("fields", []):
        if f.get("weight") is None:
            f["weight"] = 80
    live[key] = tpl


def annotate_active(record: dict, live: dict | None = None) -> dict:
    """
    Mark each of the folder's templates with `active` (it is the one the
    pipeline uses) and `active_elsewhere` (that type is active from another
    upload, or from a hand-made template).
    """
    templates = record.get("templates") or {}
    if not templates:
        return record
    live = _live_templates() if live is None else live
    for key, tpl in templates.items():
        current = live.get(key)
        mine = isinstance(current, dict) and current.get("source_batch") == record["id"]
        tpl["active"] = bool(mine)
        tpl["active_elsewhere"] = bool(current) and not mine
    return record


def apply_batch(record: dict, decisions: list[dict]) -> list[dict]:
    """
    Save the reviewed groups as this upload's own templates.

    decisions: [{group_id, include, name, fields, is_kyc, use_vlm,
                 use_in_pipeline}] — the customer's edited version of each
    proposed group. Groups of this upload renamed to the same name are
    combined into one template of this folder; nothing is merged with any
    other upload.

    use_in_pipeline (default: true when no template of that type is active
    yet) copies the template into templates.json so real documents use it.
    """
    from utils.templates import save_templates_to_file

    proposals = {g["group_id"]: g for g in record.get("groups") or []}
    live = _live_templates()
    folder: dict[str, dict] = {}
    activate: set[str] = set()
    stamp = _now()

    for d in decisions or []:
        g = proposals.get(d.get("group_id"))
        if not g or not d.get("include", True):
            continue
        name = (d.get("name") or g.get("name") or g["key"]).strip()
        key = normalize_key(name)
        if not key:
            raise ValueError("Every included template needs a name.")
        fields = validate_fields(d.get("fields", g["fields"]))
        is_kyc = bool(d.get("is_kyc", g.get("is_kyc")))
        use_vlm = bool(d.get("use_vlm", g.get("use_vlm")))
        if is_kyc:
            fields, _ = merge_fields(fields, KYC_IMAGE_FIELDS)
        if not fields:
            raise ValueError(f"Template '{name}' has no fields.")
        sources = [
            {"batch_id": record["id"], "filename": s["filename"], "pages": s["pages"],
             "page_count": s.get("page_count", 0), "added_at": stamp}
            for s in g.get("sources", [])
        ]

        if key in folder:   # two groups of THIS upload given the same name
            tpl = folder[key]
            tpl["fields"], _ = merge_fields(tpl["fields"], fields)
            tpl["is_kyc"] = tpl["is_kyc"] or is_kyc
            tpl["use_vlm"] = tpl["use_vlm"] or use_vlm
            tpl["sources"].extend(sources)
        else:
            folder[key] = {
                "name": name, "fields": fields, "is_kyc": is_kyc, "use_vlm": use_vlm,
                "id_marker": None, "description": g.get("description", ""),
                "sources": sources, "saved_at": stamp,
            }

        wants = d.get("use_in_pipeline")
        if wants is None:
            wants = key not in live
        if wants:
            activate.add(key)

    if not folder:
        raise ValueError("Select at least one template to save.")

    record["templates"] = folder
    if activate:
        for key in activate:
            _activate_into(live, record, key)
        save_templates_to_file(live)
        _ensure_classifier_types(activate, record)

    result = [{"key": k, "name": v["name"], "action": "activated" if k in activate else "saved"}
              for k, v in folder.items()]
    record["status"] = "applied"
    record["applied_at"] = stamp
    record["applied_templates"] = result
    save_batch(record)
    annotate_active(record, live)
    return result


def activate_template(record: dict, key: str) -> dict:
    """Make this folder's template the one the pipeline uses for its type."""
    from utils.templates import save_templates_to_file

    if key not in (record.get("templates") or {}):
        raise KeyError(key)
    live = _live_templates()
    _activate_into(live, record, key)
    save_templates_to_file(live)
    if _ensure_classifier_types([key], record):
        save_batch(record)
    return annotate_active(record, live)
