"""Typed OpenAI Decisions adapter, separate from the Agent conversation runtime.

Protocol: https://developers.openai.com/api/docs/guides/decisions (2026-11-29).
This is a single typed inference, not an independent agent runner.
"""

from __future__ import annotations

import copy
import hashlib
import importlib.util
import json
import math
import time

from .support import image_parts, safe_error


def available():
    if importlib.util.find_spec("openai") is None:
        return False
    try:
        from openai import AsyncOpenAI
        from openai.resources import AsyncDecisions
    except ImportError:
        return False

    return callable(getattr(AsyncDecisions, "create", None)) and hasattr(AsyncOpenAI, "__init__")


class DecisionCache:
    """Explicit in-memory reuse for evidence with a caller-supplied state revision.

    The caller must invalidate/revise evidence after activity or device mutations.
    A timestamp alone is not a state identity. Amplifier Reach's task integration invalidates
    this cache before every mutation, including failures with uncertain effects.
    """

    def __init__(self):
        self._entries = {}

    def invalidate(self):
        self._entries.clear()

    @staticmethod
    def key(request, selection, evidence):
        if not isinstance(evidence, dict) or not evidence.get("revision") or not evidence.get("target_id"):
            return None
        return hashlib.sha256(
            json.dumps([request, selection, evidence], sort_keys=True, allow_nan=False).encode()
        ).hexdigest()

    def get(self, key):
        return copy.deepcopy(self._entries.get(key)) if key else None

    def put(self, key, result):
        if key and result.get("status") in {"answered", "inconclusive"}:
            self._entries[key] = copy.deepcopy(result)


def _probability(value):
    if type(value) not in (int, float) or not math.isfinite(value) or not 0 <= value <= 1:
        raise ValueError("Provider returned an invalid probability; no typed decision was accepted.")
    return float(value)


def _question(request):
    kind = request["kind"]
    result = {"name": "decision", "type": kind, "instructions": request["question"]}
    if kind == "choice":
        if not 2 <= len(request["choices"]) <= 255:
            raise ValueError(
                "OpenAI Decisions requires 2–255 choices; use backend agent for a different shape."
            )
        result["choices"] = [{"value": k, "description": str(v)} for k, v in request["choices"].items()]
    elif kind == "score":
        levels = request.get("levels")
        if not isinstance(levels, list) or not 2 <= len(levels) <= 10:
            raise ValueError(
                "OpenAI Decisions scores require 2–10 ordered rubric levels; supply levels or use backend agent."
            )
        result["levels"] = []
        for index, level in enumerate(levels):
            if isinstance(level, str) and level.strip():
                result["levels"].append({"label": str(index), "description": level})
            elif isinstance(level, dict) and isinstance(level.get("label"), str) and level["label"]:
                result["levels"].append(
                    {"label": level["label"], "description": str(level.get("description", ""))}
                )
            else:
                raise ValueError("Each score level needs a description or a label/description object.")
    if kind == "predicate":
        _probability(request.get("threshold", 0.5))
    return result


async def evaluate(request, selection, *, remaining=None):
    if not available():
        raise ValueError(
            "The installed OpenAI SDK has no Decisions API; restore the locked environment or select backend agent."
        )
    from openai import AsyncOpenAI

    model = selection.get("model") or "gpt-6-luna"
    provider = selection.get("provider", "openai")
    if provider != "openai":
        raise ValueError(
            "Backend openai-decisions requires provider openai; configure a separate decision purpose."
        )
    question = _question(request)
    # Use the same standard OpenAI credential environment that Agent accepts.
    environment = selection.get("environment") or {}
    options = {"max_retries": 0}
    if environment.get("OPENAI_API_KEY"):
        options["api_key"] = environment["OPENAI_API_KEY"]
    if environment.get("OPENAI_BASE_URL"):
        options["base_url"] = environment["OPENAI_BASE_URL"]
    if remaining is not None:
        options["timeout"] = remaining
    started = time.monotonic()
    try:
        async with AsyncOpenAI(**options) as client:
            content = request.get("input", {})

            # Images use the exact validated bytes shared with Agent; no remote fetch.
            class Parts:
                @staticmethod
                def ImagePart(**kwargs):
                    return kwargs

            clean, images = image_parts(content, Parts)
            text = clean if isinstance(clean, str) else json.dumps(clean, ensure_ascii=False)
            supplied = text
            if images:
                supplied = [
                    {
                        "role": "user",
                        "content": [
                            {"type": "input_text", "text": text},
                            *[
                                {
                                    "type": "input_image",
                                    "image_url": f"data:{image['media_type']};base64,{image['data']}",
                                }
                                for image in images
                            ],
                        ],
                    }
                ]
            response = await client.decisions.create(model=model, input=supplied, questions=[question])
            data = response.model_dump(mode="json")
        rows = data.get("answers", [])
        if len(rows) != 1 or rows[0].get("name") != "decision":
            raise ValueError("Provider returned an unmatched decision answer; no value was accepted.")
        row = rows[0]
        answer = {"status": "inconclusive", "value": None, "reason": "provider_refusal"}
        if row.get("type") != "refusal":
            if row.get("type") != request["kind"]:
                raise ValueError("Provider returned the wrong decision kind.")
            answer = {"status": "answered", "reason": "native_typed_decision"}
            if request["kind"] == "predicate":
                probability = _probability(row["probability"])
                threshold = request.get("threshold", 0.5)
                answer.update(value=probability >= threshold, probability=probability, threshold=threshold)
            elif request["kind"] == "choice":
                if row.get("choice") not in request["choices"]:
                    raise ValueError("Provider returned an unknown choice.")
                answer.update(
                    value=row["choice"],
                    confidence=_probability(row["confidence"]),
                    probabilities=row.get("probabilities"),
                )
            else:
                score = row["score"]
                if (
                    type(score) not in (int, float)
                    or not math.isfinite(score)
                    or not 0 <= score <= len(question["levels"]) - 1
                ):
                    raise ValueError("Provider returned an invalid score.")
                low, high = request["minimum"], request["maximum"]
                value = low + score / (len(question["levels"]) - 1) * (high - low)
                answer.update(
                    value=value,
                    native_score=score,
                    levels=question["levels"],
                    confidence=_probability(row["confidence"]),
                    probabilities=row.get("probabilities"),
                )
        return {
            "status": answer["status"],
            "answer": answer,
            "selection": {
                "provider": provider,
                "model": data.get("model", model),
                "backend": "openai-decisions",
            },
            "usage": data.get("usage"),
            "error": None,
            "elapsed_seconds": time.monotonic() - started,
        }
    except Exception as exc:
        return {
            "status": "failed",
            "answer": None,
            "selection": {"provider": provider, "model": model, "backend": "openai-decisions"},
            "usage": None,
            "error": safe_error(exc, provider),
            "elapsed_seconds": time.monotonic() - started,
        }
