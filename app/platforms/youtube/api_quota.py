import hashlib
import time

from app.utils.log_redact import redact
from app.utils.logger import logger

_quota_blocks: dict[str, tuple[float, str]] = {}


def quota_error(response) -> str:
    try:
        data = response.json()
    except ValueError:
        return ""
    if not isinstance(data, dict):
        return ""
    error = data.get("error", {})
    reasons = {
        item.get("reason")
        for item in error.get("errors", [])
        if isinstance(item, dict)
    } if isinstance(error, dict) else set()
    if "quotaExceeded" in reasons:
        return str(error.get("message") or "YouTube Data API quota exceeded.")
    return ""


def mark_quota_exceeded(message: str, quota_key: str = "default") -> None:
    safe_message = redact(message)
    _quota_blocks[quota_key] = (time.monotonic() + 24 * 60 * 60, safe_message)
    project_fingerprint = hashlib.sha256(quota_key.encode("utf-8")).hexdigest()[:10]
    logger.error(
        f"YouTube Data API quota circuit for project fingerprint {project_fingerprint} opened for 24 hours: "
        f"{safe_message}"
    )


def ensure_quota_available(quota_key: str = "default") -> None:
    block = _quota_blocks.get(quota_key)
    if block and time.monotonic() < block[0]:
        remaining = int(block[0] - time.monotonic())
        raise RuntimeError(
            f"YouTube Data API quota is exhausted; requests paused for about {remaining // 3600}h "
            f"{(remaining % 3600) // 60}m. Last response: {block[1]}"
        )


def reset_quota_circuit(quota_key: str = "default") -> None:
    _quota_blocks.pop(quota_key, None)
