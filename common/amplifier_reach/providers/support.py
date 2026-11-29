"""Provider error and image handling shared by intelligence transports."""

from __future__ import annotations

import base64
import hashlib
import io
import os
import re


def safe_error(error, provider=None):
    """Preserve actionable causes without serializing SDK requests or credentials."""
    code = str(getattr(error, "code", None) or "provider_unavailable")
    message = str(getattr(error, "message", None) or error)[:2000]
    remedy = str(getattr(error, "remedy", "") or "")[:1000]
    for name, value in os.environ.items():
        if (
            value
            and len(value) > 7
            and any(part in name.upper() for part in ("KEY", "TOKEN", "SECRET", "PASSWORD"))
        ):
            message, remedy = message.replace(value, "[redacted]"), remedy.replace(value, "[redacted]")
    for pattern in (r"(?i)Bearer\s+[^\s,;]+", r"\bsk-[A-Za-z0-9_-]+", r"https?://[^\s/@]+:[^\s/@]+@"):
        message = re.sub(pattern, "[redacted]", message)
        remedy = re.sub(pattern, "[redacted]", remedy)
    credential = {"openai": "OPENAI_API_KEY", "anthropic": "ANTHROPIC_API_KEY"}.get(provider)
    if not remedy:
        remedy = (
            f"Configure {credential} or the selected provider's credentials; check provider/model in models.json."
            if credential
            else "Choose a provider/model in models.json or the invocation config and configure that provider's credentials."
        )
    return {"code": code, "message": message or "The model provider could not initialize.", "remedy": remedy}


def image_parts(value, api, *, enabled=True, deliveries=None):
    """Validate actual images, attach native Agent parts, and preserve geometry.

    The provider and Agent still decide whether the selected model accepts images.
    No model-name heuristic is treated as proof of image support.
    """
    parts = []

    def visit(item):
        if isinstance(item, dict):
            media = item.get("media_type", item.get("mime_type", ""))
            data = item.get("base64", item.get("data"))
            if isinstance(media, str) and media.startswith("image/") and isinstance(data, str):
                metadata = {k: visit(v) for k, v in item.items() if k not in {"base64", "data"}}
                if enabled:
                    from PIL import Image

                    raw = base64.b64decode(data, validate=True)
                    with Image.open(io.BytesIO(raw)) as image:
                        width, height = image.size
                        expected = Image.MIME.get(image.format)
                        image.verify()
                    if expected != media:
                        raise ValueError(
                            "Screenshot MIME type does not match its bytes; capture a fresh image."
                        )
                    identity = hashlib.sha256(raw).hexdigest()
                    parts.append(api.ImagePart(media_type=media, data=data))
                    metadata.update(width=width, height=height, sha256=identity)
                    if deliveries is not None:
                        deliveries.append(
                            {"sha256": identity, "width": width, "height": height, "media_type": media}
                        )
                metadata["image_attached"] = enabled
                return metadata
            return {k: visit(v) for k, v in item.items()}
        if isinstance(item, list):
            return [visit(v) for v in item]
        return item

    return visit(value), parts
