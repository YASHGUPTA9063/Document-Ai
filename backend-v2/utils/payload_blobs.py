"""
Keep large images out of workflow payloads.
===========================================

Mistral Studio runs the pipeline on Temporal, which rejects any activity
result or argument larger than 2 MB (error TMPRL1103). KYC extraction crops
the photo and signature as base64 PNGs and carries them in both `fields` and
`raw_extracted`, which pushes a high-resolution ID card past that limit.

So the images travel between steps as a short reference instead:

    "blob://<document_id>/<name>"   →   STORAGE_DIR/payload_blobs/<document_id>/<name>.b64

`stash_images` swaps base64 values for references (extractor, on the way out);
`restore_images` swaps them back (auto-verifier and output, on the way in).
The database and the UI therefore see exactly the base64 they saw before.
"""

from __future__ import annotations

import logging
import os
import re

from config import settings

logger = logging.getLogger(__name__)

BLOB_PREFIX = "blob://"
IMAGE_KEYS = ("signature_image", "photo_image")
_BLOB_DIR = os.path.join(settings.STORAGE_DIR, "payload_blobs")
_SAFE = re.compile(r"^[A-Za-z0-9_\-]{1,128}$")

# Small values stay inline; only big ones are worth a file round-trip.
_MIN_BYTES = 4096


def _path(document_id: str, name: str) -> str:
    if not (_SAFE.match(str(document_id)) and _SAFE.match(name)):
        raise ValueError(f"Unsafe blob key: {document_id!r}/{name!r}")
    return os.path.join(_BLOB_DIR, document_id, f"{name}.b64")


def is_ref(value) -> bool:
    return isinstance(value, str) and value.startswith(BLOB_PREFIX)


def stash(document_id: str, name: str, value: str) -> str:
    path = _path(document_id, name)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(value)
    os.replace(tmp, path)
    return f"{BLOB_PREFIX}{document_id}/{name}"


def load(ref: str) -> str | None:
    try:
        document_id, name = ref[len(BLOB_PREFIX):].split("/", 1)
        with open(_path(document_id, name), encoding="utf-8") as f:
            return f.read()
    except (OSError, ValueError) as e:
        logger.warning(f"[PayloadBlobs] Could not load {ref}: {e}")
        return None


def stash_images(document_id: str, *dicts: dict | None) -> None:
    """Replace large base64 image fields with references, in place."""
    for d in dicts:
        if not isinstance(d, dict):
            continue
        for key in IMAGE_KEYS:
            value = d.get(key)
            if isinstance(value, str) and not is_ref(value) and len(value) >= _MIN_BYTES:
                d[key] = stash(document_id, key, value)


def restore_images(data: dict | None) -> dict | None:
    """A copy of `data` with image references swapped back to base64."""
    if not isinstance(data, dict):
        return data
    out = dict(data)
    for key in IMAGE_KEYS:
        if is_ref(out.get(key)):
            out[key] = load(out[key])
    return out
