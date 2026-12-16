"""
Batch template generation (utils/template_batches.py).

The grouping rules are tested as pure functions; the full analyse -> apply
path runs with OCR and the LLM replaced by fakes, against the real files under
the test STORAGE_DIR.
"""

import json
import os

import pytest

from utils import template_batches as tb


# ─── Pure helpers ────────────────────────────────────────────────────────────

def test_normalize_key():
    assert tb.normalize_key("Sports Match Report") == "sports_match_report"
    assert tb.normalize_key("  Bank-Statement (v2) ") == "bank_statement_v2"
    assert tb.normalize_key(None) == ""


def test_build_segments_splits_on_category_change_and_new_document():
    labels = [
        {"page": 1, "category": "invoice", "is_first_page": True},
        {"page": 2, "category": "invoice", "is_first_page": False},   # continues
        {"page": 3, "category": "invoice", "is_first_page": True},    # a second invoice
        {"page": 4, "category": "sports_report", "is_first_page": False},  # type change
    ]
    segs = tb.build_segments("f1", labels)
    assert [s["pages"] for s in segs] == [[1, 2], [3], [4]]
    assert [s["category"] for s in segs] == ["invoice", "invoice", "sports_report"]


def test_group_segments_pools_across_files_with_aliases():
    segs = [
        {"file_id": "a", "category": "invoice", "pages": [1]},
        {"file_id": "b", "category": "bill", "pages": [1, 2]},
        {"file_id": "b", "category": "sports_report", "pages": [3]},
    ]
    groups = tb.group_segments(segs, {"bill": "invoice"})
    assert list(groups) == ["invoice", "sports_report"]
    assert len(groups["invoice"]) == 2


def test_parse_page_labels_fills_skipped_pages_as_continuations():
    raw = {"pages": [
        {"page": 1, "category": "Business Proposal", "is_first_page": True, "label": "Business Proposal"},
        {"page": 3, "category": "sports_report", "is_first_page": True},
    ]}
    labels = tb.parse_page_labels(raw, [1, 2, 3], None)
    assert [l["category"] for l in labels] == ["business_proposal", "business_proposal", "sports_report"]
    assert labels[1]["is_first_page"] is False


def test_parse_merge_groups_defaults_missing_members_to_themselves():
    raw = {"groups": [{"category": "invoice", "label": "Invoice", "members": ["invoice", "bill"]}]}
    aliases, labels = tb.parse_merge_groups(raw, ["invoice", "bill", "sports_report"], set())
    assert aliases == {"invoice": "invoice", "bill": "invoice", "sports_report": "sports_report"}
    assert labels["invoice"] == "Invoice"


def test_validate_fields_cleans_and_dedupes():
    out = tb.validate_fields([
        {"key": "Invoice Date", "label": "Invoice Date", "type": "Date", "required": True},
        {"key": "invoice_date", "label": "dup"},
        {"key": "total", "type": "Money"},
        "junk",
    ])
    assert [f["key"] for f in out] == ["invoice_date", "total"]
    assert out[1]["type"] == "Text"


def test_merge_fields_keeps_existing_edits():
    existing = [{"key": "a", "label": "Edited A", "weight": 95}]
    merged, added = tb.merge_fields(existing, [{"key": "a", "label": "A"}, {"key": "b", "label": "B"}])
    assert merged[0]["label"] == "Edited A" and merged[0]["weight"] == 95
    assert added == ["b"]


# ─── Full path with fakes ────────────────────────────────────────────────────

PAGES = {
    "mixed.pdf": ["INVOICE #1 total 500", "Match report: Team A 2 - 1 Team B", "INVOICE #2 total 900"],
    "bill.pdf": ["BILL no 77 amount due 120"],
}


def _fake_ocr(path, _doc_type):
    name = os.path.basename(path).split("_", 1)[1]
    return {"pages": [{"index": i, "markdown": t} for i, t in enumerate(PAGES[name])]}


async def _fake_llm(prompt: str):
    if "sorting the pages" in prompt:
        out = []
        for line in prompt.splitlines():
            if line.startswith("=== Page "):
                page = int(line.split()[2])
                out.append({"page": page})
            elif out and "category" not in out[-1] and line.strip():
                cat = "sports_report" if "Match" in line else ("bill" if "BILL" in line else "invoice")
                out[-1].update({"category": cat, "is_first_page": True, "label": tb.label_from_key(cat)})
        return {"pages": out}
    if "cleaning up a list of document categories" in prompt:
        return {"groups": [
            {"category": "invoice", "label": "Invoice", "members": ["invoice", "bill"]},
            {"category": "sports_report", "label": "Sports Report", "members": ["sports_report"]},
        ]}
    if "Match report" in prompt:
        return {"name": "sports_report", "fields": [{"key": "home_team", "label": "Home Team", "type": "Text"}]}
    return {"name": "invoice", "fields": [
        {"key": "invoice_number", "label": "Invoice Number", "type": "Text", "required": True},
        {"key": "total_amount", "label": "Total Amount", "type": "Number"},
    ]}


@pytest.fixture
def fakes(monkeypatch):
    import utils.ocr
    monkeypatch.setattr(utils.ocr, "extract_with_ocr", _fake_ocr)
    monkeypatch.setattr(tb, "_llm_json", _fake_llm)
    os.makedirs(tb.settings.STORAGE_DIR, exist_ok=True)
    tpl_path = os.path.join(tb.settings.STORAGE_DIR, "templates.json")
    cls_path = os.path.join(tb.settings.STORAGE_DIR, "classification_config.json")
    with open(tpl_path, "w") as f:
        json.dump({"invoice": {"fields": [{"key": "invoice_number", "label": "My Edited Label", "weight": 90}]}}, f)
    with open(cls_path, "w") as f:
        json.dump(["invoice", "others"], f)
    yield tpl_path, cls_path
    for p in (tpl_path, cls_path):
        if os.path.exists(p):
            os.remove(p)


def _make_batch(related, name=None):
    rec = tb.new_batch(related, name)
    for fname, pages in PAGES.items():
        tb.store_file(rec, fname, b"%PDF fake")
    tb.save_batch(rec)
    return rec


@pytest.mark.asyncio
async def test_unrelated_upload_is_its_own_folder(fakes):
    tpl_path, cls_path = fakes
    rec = _make_batch(related=False)
    await tb.analyze_batch(rec["id"])
    rec = tb.load_batch(rec["id"])

    assert rec["status"] == "ready", rec.get("error")
    by_key = {g["key"]: g for g in rec["groups"]}
    assert set(by_key) == {"invoice", "sports_report"}
    inv = by_key["invoice"]
    assert inv["exists"] is True                         # a live "invoice" already exists
    assert inv["sample_count"] == 3                      # two invoices in mixed.pdf + the bill
    assert {s["filename"] for s in inv["sources"]} == {"mixed.pdf", "bill.pdf"}
    assert by_key["sports_report"]["sources"][0]["pages"] == [2]

    applied = tb.apply_batch(rec, [{"group_id": g["group_id"]} for g in rec["groups"]])
    # invoice: a live one exists, so by default it is only kept in this folder
    assert {a["key"]: a["action"] for a in applied} == {"invoice": "saved", "sports_report": "activated"}

    rec = tb.load_batch(rec["id"])
    assert set(rec["templates"]) == {"invoice", "sports_report"}
    assert [f["key"] for f in rec["templates"]["invoice"]["fields"]] == ["invoice_number", "total_amount"]

    saved = json.load(open(tpl_path))
    assert saved["invoice"]["fields"][0]["label"] == "My Edited Label"      # live one untouched
    assert saved["sports_report"]["source_batch"] == rec["id"]
    assert json.load(open(cls_path)) == ["invoice", "others", "sports_report"]

    tb.annotate_active(rec)
    assert rec["templates"]["sports_report"]["active"] is True
    assert rec["templates"]["invoice"]["active"] is False
    assert rec["templates"]["invoice"]["active_elsewhere"] is True

    # "Use in pipeline" switches the live invoice to this folder's version
    tb.activate_template(rec, "invoice")
    saved = json.load(open(tpl_path))
    assert saved["invoice"]["source_batch"] == rec["id"]
    assert [f["key"] for f in saved["invoice"]["fields"]] == ["invoice_number", "total_amount"]
    assert rec["templates"]["invoice"]["active"] is True
    tb.delete_batch(rec["id"])


@pytest.mark.asyncio
async def test_second_upload_of_same_type_does_not_touch_the_first(fakes):
    tpl_path, _ = fakes
    first = _make_batch(related=True, name="Pack")
    await tb.analyze_batch(first["id"])
    first = tb.load_batch(first["id"])
    tb.apply_batch(first, [{"group_id": first["groups"][0]["group_id"]}])

    second = _make_batch(related=True, name="Pack")
    await tb.analyze_batch(second["id"])
    second = tb.load_batch(second["id"])
    g = second["groups"][0]
    edited = [dict(f, label="Second Upload Label") for f in g["fields"]]
    tb.apply_batch(second, [{"group_id": g["group_id"], "fields": edited}])

    first, second = tb.load_batch(first["id"]), tb.load_batch(second["id"])
    assert first["templates"]["pack"]["fields"][0]["label"] != "Second Upload Label"   # untouched
    assert second["templates"]["pack"]["fields"][0]["label"] == "Second Upload Label"  # its own copy
    assert json.load(open(tpl_path))["pack"]["fields"][0]["label"] != "Second Upload Label"
    assert json.load(open(tpl_path))["pack"]["source_batch"] == first["id"]
    assert tb.annotate_active(second)["templates"]["pack"]["active_elsewhere"] is True
    tb.delete_batch(first["id"]); tb.delete_batch(second["id"])


@pytest.mark.asyncio
async def test_related_upload_makes_one_template(fakes):
    tpl_path, _ = fakes
    rec = _make_batch(related=True, name="Mixed Pack")
    await tb.analyze_batch(rec["id"])
    rec = tb.load_batch(rec["id"])

    assert rec["status"] == "ready", rec.get("error")
    assert len(rec["groups"]) == 1
    g = rec["groups"][0]
    assert g["key"] == "mixed_pack" and g["page_count"] == 4 and g["exists"] is False

    tb.apply_batch(rec, [{"group_id": g["group_id"], "name": "Renamed Pack", "is_kyc": True}])
    saved = json.load(open(tpl_path))
    assert "renamed_pack" in saved
    assert "photo_image" in [f["key"] for f in saved["renamed_pack"]["fields"]]
    assert tb.load_batch(rec["id"])["templates"]["renamed_pack"]["name"] == "Renamed Pack"
    tb.delete_batch(rec["id"])


@pytest.mark.asyncio
async def test_unreadable_files_fail_the_batch(fakes, monkeypatch):
    import utils.ocr

    def boom(*_a, **_k):
        raise RuntimeError("ocr down")

    monkeypatch.setattr(utils.ocr, "extract_with_ocr", boom)
    rec = _make_batch(related=False)
    await tb.analyze_batch(rec["id"])
    rec = tb.load_batch(rec["id"])
    assert rec["status"] == "failed"
    assert all(f["error"] for f in rec["files"])
    tb.delete_batch(rec["id"])


def test_apply_rejects_empty_selection(fakes):
    rec = tb.new_batch(False, None)
    rec["groups"] = [{"group_id": "x", "key": "a", "fields": [{"key": "f", "label": "F"}], "sources": []}]
    with pytest.raises(ValueError):
        tb.apply_batch(rec, [{"group_id": "x", "include": False}])
    tb.delete_batch(rec["id"])


def test_batch_id_is_validated():
    assert tb.load_batch("../../etc") is None
    with pytest.raises(ValueError):
        tb.batch_dir("../x")


# ─── HTTP surface ────────────────────────────────────────────────────────────

def test_batch_endpoints(fakes, monkeypatch):
    from unittest.mock import AsyncMock, MagicMock, patch
    from fastapi.testclient import TestClient

    # Keep the background analysis out of this test: the routes are the subject.
    monkeypatch.setattr(tb, "analyze_batch", AsyncMock(return_value=None))
    patches = [
        patch("main.init_platform", new=AsyncMock(return_value={})),
        patch("main.shutdown_platform", new=AsyncMock(return_value=None)),
        patch("main.assert_agent_bindings", new=MagicMock()),
        patch("main.assert_workflow_binding", new=MagicMock()),
        patch("main.platform_state", new=MagicMock(return_value={})),
    ]
    for p in patches:
        p.start()
    try:
        from main import app
        with TestClient(app) as c:
            bad = c.post("/api/v1/templates/batches",
                         files=[("files", ("notes.exe", b"x", "application/octet-stream"))])
            assert bad.status_code == 400

            r = c.post("/api/v1/templates/batches",
                       files=[("files", ("a.pdf", b"%PDF", "application/pdf")),
                              ("files", ("b.png", b"png", "image/png"))],
                       data={"related": "true", "template_name": "Pack"})
            assert r.status_code == 200, r.text
            batch = r.json()
            assert batch["related"] is True and len(batch["files"]) == 2

            listed = c.get("/api/v1/templates/batches").json()
            assert listed[0]["id"] == batch["id"]
            assert c.get(f"/api/v1/templates/batches/{batch['id']}").status_code == 200
            # Still processing, so it cannot be applied yet.
            assert c.post(f"/api/v1/templates/batches/{batch['id']}/apply",
                          json={"groups": []}).status_code == 409
            # /templates itself still answers (route order).
            assert c.get("/api/v1/templates").status_code == 200
            assert c.delete(f"/api/v1/templates/batches/{batch['id']}").status_code == 200
            assert c.get(f"/api/v1/templates/batches/{batch['id']}").status_code == 404
    finally:
        for p in reversed(patches):
            p.stop()


def test_ocr_inlines_tables_into_page_text():
    from types import SimpleNamespace as NS
    from utils.ocr import inline_tables
    page = NS(markdown="INVOICE\n\n[tbl-0.md](tbl-0.md)\n\nThanks",
              tables=[NS(id="tbl-0.md", content="| Item | Amount |\n|---|---|\n| Boxes | 500 |")])
    text = inline_tables(page)
    assert "| Boxes | 500 |" in text and "[tbl-0.md]" not in text
    assert inline_tables(NS(markdown="plain", tables=None)) == "plain"


# ─── Any document type ───────────────────────────────────────────────────────

def test_ocr_payload_type_follows_the_file():
    from utils.file_handler import ocr_document
    assert ocr_document("data:image/jpeg;base64,AAA")["type"] == "image_url"
    assert ocr_document("data:image/png;base64,AAA")["image_url"].startswith("data:image/png")
    assert ocr_document("data:application/pdf;base64,AAA")["type"] == "document_url"
    assert ocr_document("https://x.test/pan_card.JPG?sig=1")["type"] == "image_url"
    assert ocr_document("https://x.test/form.pdf")["type"] == "document_url"


def test_docx_tables_are_read_in_order(tmp_path):
    import docx
    from utils.ocr import extract_with_ocr
    d = docx.Document()
    d.add_paragraph("TAX INVOICE")
    t = d.add_table(rows=2, cols=2)
    t.cell(0, 0).text, t.cell(0, 1).text = "Item", "Amount"
    t.cell(1, 0).text, t.cell(1, 1).text = "Boxes", "500"
    d.add_paragraph("Grand Total 500")
    path = tmp_path / "inv.docx"
    d.save(path)
    out = extract_with_ocr(str(path), "unknown")
    text = out["pages"][0]["markdown"]
    assert text.index("TAX INVOICE") < text.index("| Boxes | 500 |") < text.index("Grand Total")
    assert out["raw_text"] == text


@pytest.mark.asyncio
async def test_photo_id_is_pre_marked_kyc(fakes, monkeypatch):
    async def id_llm(prompt):
        if "Design ONE extraction template" in prompt or "extraction template" in prompt:
            return {"name": "identity_card", "has_photo_or_signature": True,
                    "fields": [{"key": "id_number", "label": "ID Number", "type": "Text"}]}
        return await _fake_llm(prompt)
    monkeypatch.setattr(tb, "_llm_json", id_llm)
    import utils.ocr

    def ocr_with_photo(path, _t):
        return {"pages": [{"index": 0, "markdown": "INCOME TAX DEPARTMENT\n![img-0.jpeg](img-0.jpeg)\nName RAVI"}]}

    # The AI says "photo/signature" but OCR found no picture (a typed "Signed by"):
    # not pre-marked KYC.
    rec = _make_batch(related=True, name="Identity Card")
    await tb.analyze_batch(rec["id"])
    assert tb.load_batch(rec["id"])["groups"][0]["is_kyc"] is False
    tb.delete_batch(rec["id"])

    # With a real picture on the page it is.
    monkeypatch.setattr(utils.ocr, "extract_with_ocr", ocr_with_photo)
    rec = _make_batch(related=True, name="Identity Card")
    await tb.analyze_batch(rec["id"])
    assert tb.load_batch(rec["id"])["groups"][0]["is_kyc"] is True
    tb.delete_batch(rec["id"])


@pytest.mark.asyncio
async def test_deleting_a_folder_removes_everything_from_it(fakes):
    tpl_path, cls_path = fakes
    rec = _make_batch(related=False)
    await tb.analyze_batch(rec["id"])
    rec = tb.load_batch(rec["id"])
    tb.apply_batch(rec, [{"group_id": g["group_id"]} for g in rec["groups"]])
    # sports_report went live from this upload and was added to the classifier;
    # invoice was already live from elsewhere, so this upload's copy stayed in its folder.
    assert "sports_report" in json.load(open(tpl_path))
    assert "sports_report" in json.load(open(cls_path))

    removed = tb.delete_batch(rec["id"])
    assert removed["removed_templates"] == ["sports_report"]
    assert removed["removed_types"] == ["sports_report"]
    assert set(removed["folder_templates"]) == {"invoice", "sports_report"}

    live = json.load(open(tpl_path))
    assert "sports_report" not in live
    assert live["invoice"]["fields"][0]["label"] == "My Edited Label"     # not this upload's: kept
    assert json.load(open(cls_path)) == ["invoice", "others"]              # hand-configured types kept
    assert tb.load_batch(rec["id"]) is None
    assert tb.delete_batch(rec["id"]) is None
