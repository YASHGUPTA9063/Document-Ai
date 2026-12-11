"""
batch_helper.py
───────────────
Thin wrapper around the Mistral Batch API.

Supports both inline batching (< 10K requests) and file-based batching.
All batch LLM steps use /v1/chat/completions — no agents, no /v1/conversations.
"""

import io
import json
import time
import logging
from mistralai import Mistral
from config import settings

logger = logging.getLogger(__name__)


def _get_client() -> Mistral:
    return Mistral(api_key=settings.MISTRAL_API_KEY)


class MistralBatchHelper:
    """Manages Mistral Batch API lifecycle: upload → create → poll → download."""

    def __init__(self):
        self.client = _get_client()

    # ── File upload ──────────────────────────────────────────────────────
    def upload_jsonl(self, requests: list[dict]) -> str:
        """Build JSONL buffer from request dicts, upload, return file ID."""
        buf = io.BytesIO()
        for req in requests:
            buf.write(json.dumps(req).encode("utf-8"))
            buf.write(b"\n")
        buf.seek(0)
        uploaded = self.client.files.upload(
            file=("batch_input.jsonl", buf, "application/jsonl"),
            purpose="batch",
        )
        logger.info(f"Uploaded JSONL ({len(requests)} requests) → file_id={uploaded.id}")
        return uploaded.id

    # ── Job creation ─────────────────────────────────────────────────────
    def create_job(self, file_id: str, model: str, endpoint: str, metadata: dict = None):
        """Create a file-based batch job."""
        job = self.client.batch.jobs.create(
            input_files=[file_id],
            model=model,
            endpoint=endpoint,
            metadata=metadata or {},
        )
        logger.info(f"Created batch job {job.id} (model={model}, endpoint={endpoint})")
        return job

    def create_inline_job(self, requests: list[dict], model: str, endpoint: str, metadata: dict = None):
        """Create an inline batch job (no file upload, < 10K requests)."""
        job = self.client.batch.jobs.create(
            input_files=[],
            model=model,
            endpoint=endpoint,
            metadata=metadata or {},
            requests=requests,
        )
        logger.info(f"Created inline batch job {job.id} ({len(requests)} requests)")
        return job

    # ── Polling ──────────────────────────────────────────────────────────
    def poll_until_done(self, job_id: str, interval: int = 10, max_wait: int = 3600):
        """Poll batch job status until terminal state. Returns completed job."""
        elapsed = 0
        backoff = interval
        while elapsed < max_wait:
            job = self.client.batch.jobs.get(job_id=job_id)
            status = job.status
            logger.info(f"Batch job {job_id}: status={status} (elapsed={elapsed}s)")
            if status in ("SUCCESS", "COMPLETED"):
                return job
            if status in ("FAILED", "CANCELLED", "EXPIRED"):
                raise RuntimeError(f"Batch job {job_id} ended with status={status}")
            time.sleep(backoff)
            elapsed += backoff
            # ponytail: simple linear backoff capped at 30s
            backoff = min(backoff + 5, 30)
        raise TimeoutError(f"Batch job {job_id} did not complete within {max_wait}s")

    # ── Results download ─────────────────────────────────────────────────
    def download_results(self, job) -> list[dict]:
        """Download and parse output JSONL from a completed batch job."""
        if not job.output_file:
            logger.warning(f"Batch job {job.id} has no output_file")
            return []
        content = self.client.files.download(file_id=job.output_file)
        results = []
        for line in content.decode("utf-8").strip().split("\n"):
            if line.strip():
                results.append(json.loads(line))
        logger.info(f"Downloaded {len(results)} results from batch job {job.id}")
        return results

    def download_errors(self, job) -> list[dict]:
        """Download error file if present."""
        if not getattr(job, "error_file", None):
            return []
        content = self.client.files.download(file_id=job.error_file)
        errors = []
        for line in content.decode("utf-8").strip().split("\n"):
            if line.strip():
                errors.append(json.loads(line))
        logger.warning(f"Downloaded {len(errors)} errors from batch job {job.id}")
        return errors

    # ── Convenience: submit + poll + download ────────────────────────────
    def run_batch(
        self,
        requests: list[dict],
        model: str,
        endpoint: str,
        metadata: dict = None,
        inline_threshold: int = 10000,
    ) -> list[dict]:
        """
        End-to-end: submit requests as a batch job, poll, return results.
        Uses inline batching if len(requests) < inline_threshold, else file-based.
        """
        if not requests:
            return []

        if len(requests) < inline_threshold:
            job = self.create_inline_job(requests, model, endpoint, metadata)
        else:
            file_id = self.upload_jsonl(requests)
            job = self.create_job(file_id, model, endpoint, metadata)

        job = self.poll_until_done(job.id)
        return self.download_results(job)
