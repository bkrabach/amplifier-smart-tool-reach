"""Versioned, model-free computer action adapters over ordinary Amplifier Reach operations.

Sources checked 2026-11-29:
OpenAI /api/docs/guides/tools-computer-use-integration
Anthropic /docs/en/agents-and-tools/tool-use/computer-use-tool
No provider conversation loop or implicit approvals live in this module.
"""

from __future__ import annotations

import asyncio
import base64
import io
import math
from dataclasses import dataclass

from amplifier_reach.errors import AmplifierReachError

VERSIONS = {"openai": "computer", "anthropic": "computer_toolset_20260801"}
SUPPORTED = {
    "openai": ["click", "double_click", "scroll", "type", "wait", "keypress", "drag", "move", "screenshot"],
    "anthropic": [
        "left_click",
        "right_click",
        "middle_click",
        "double_click",
        "triple_click",
        "left_click_drag",
        "mouse_move",
        "scroll",
        "type",
        "key",
        "wait",
        "screenshot",
        "zoom",
    ],
}


def capabilities():
    return {
        "versions": dict(VERSIONS),
        "actions": SUPPORTED,
        "unsupported": {"anthropic": ["hold_key", "left_mouse_down", "left_mouse_up", "cursor_position"]},
        "limitations": "Explicit current screenshot coordinates are required; per-target input_features determine supported modifiers, paths, and scroll units. Agent calls this ordinary function adapter; it does not register a native provider computer tool.",
    }


_KEYS = {
    "+": "plus",
    "=": "equal",
    "PLUS": "plus",
    "CTRL": "Control",
    "CONTROL": "Control",
    "ALT": "Alt",
    "SHIFT": "Shift",
    "META": "Meta",
    "SUPER": "Meta",
    "CMD": "Meta",
    "COMMAND": "Meta",
    "RETURN": "Enter",
    "ENTER": "Enter",
    "ESC": "Escape",
    "ESCAPE": "Escape",
    "ARROWLEFT": "ArrowLeft",
    "LEFT": "ArrowLeft",
    "ARROWRIGHT": "ArrowRight",
    "RIGHT": "ArrowRight",
    "UP": "ArrowUp",
    "DOWN": "ArrowDown",
    "ARROWUP": "ArrowUp",
    "ARROWDOWN": "ArrowDown",
    "BACKSPACE": "Backspace",
    "TAB": "Tab",
    "SPACE": "Space",
    "DEL": "Delete",
    "DELETE": "Delete",
    "PAGEUP": "PageUp",
    "PAGEDOWN": "PageDown",
    "HOME": "Home",
    "END": "End",
}


def _number(value, label):
    if type(value) not in (float, int) or not math.isfinite(value):
        raise AmplifierReachError("invalid_provider_action", f"{label} must be a finite number.")
    return value


def keys(value, *, modifiers=False):
    items = value.split("+") if isinstance(value, str) else value
    if not isinstance(items, list) or any(not isinstance(v, str) or not v for v in items):
        raise AmplifierReachError(
            "invalid_provider_action", "Supply key names as an array or a + joined chord."
        )
    result = [_KEYS.get(v.upper(), v) for v in items]
    if modifiers and any(v not in {"Control", "Alt", "Shift", "Meta"} for v in result):
        raise AmplifierReachError(
            "unsupported_provider_action", "Mouse keys must be modifiers; no input was dispatched."
        )
    return result


@dataclass(frozen=True)
class Geometry:
    """Map full screenshot pixels to target-relative native/CSS coordinates.

    target_width/height are in the backend's declared input units. Offsets describe
    a deliberate crop; ordinary browser zoom never changes this transform. A zoom
    inspection image does not replace the full-image coordinate space.
    """

    image_width: float
    image_height: float
    target_width: float
    target_height: float
    offset_x: float = 0
    offset_y: float = 0

    def __post_init__(self):
        for name in ("image_width", "image_height", "target_width", "target_height"):
            if _number(getattr(self, name), name) <= 0:
                raise AmplifierReachError("invalid_geometry", "Image and target dimensions must be positive.")
        _number(self.offset_x, "offset_x")
        _number(self.offset_y, "offset_y")

    def point(self, point):
        if isinstance(point, dict):
            point = [point.get("x"), point.get("y")]
        if not isinstance(point, (list, tuple)) or len(point) != 2:
            raise AmplifierReachError("invalid_provider_action", "A coordinate must contain x and y.")
        x, y = (_number(point[0], "x"), _number(point[1], "y"))
        if not 0 <= x < self.image_width or not 0 <= y < self.image_height:
            raise AmplifierReachError(
                "coordinate_outside_image",
                "Coordinate is outside the observed full screenshot; reobserve and replan.",
            )
        return {
            "x": self.offset_x + x * self.target_width / self.image_width,
            "y": self.offset_y + y * self.target_height / self.image_height,
        }

    def delta(self, x, y):
        return {
            "delta_x": _number(x, "scroll_x") * self.target_width / self.image_width,
            "delta_y": _number(y, "scroll_y") * self.target_height / self.image_height,
        }


def normalize(provider, item, geometry, *, version=None):
    """Translate one official provider action without executing it."""
    if provider not in VERSIONS or (version is not None and version != VERSIONS[provider]):
        raise AmplifierReachError(
            "unsupported_provider_version", "Use openai/computer or anthropic/computer_toolset_20260801."
        )
    if not isinstance(item, dict):
        raise AmplifierReachError("invalid_provider_action", "Each provider action must be an object.")
    if provider == "anthropic":
        if item.get("type") != "tool_use" or item.get("toolset_name") != "computer":
            raise AmplifierReachError(
                "wrong_toolset", "Only computer tool_use blocks belong to this adapter."
            )
        action, args = item.get("name"), item.get("input", {})
    else:
        action, args = item.get("type"), item
    if not isinstance(args, dict):
        raise AmplifierReachError("invalid_provider_action", "Provider input must be an object.")
    modifiers = (
        keys(args.get("keys", []), modifiers=True)
        if provider == "openai" and action in {"click", "double_click", "drag", "move", "scroll"}
        else keys(args.get("text", "").split("+") if args.get("text") else [], modifiers=True)
        if action
        in {
            "left_click",
            "right_click",
            "middle_click",
            "double_click",
            "triple_click",
            "left_click_drag",
            "scroll",
        }
        else []
    )
    point = args.get("coordinate") if provider == "anthropic" else {"x": args.get("x"), "y": args.get("y")}
    click_names = {"click", "left_click", "right_click", "middle_click", "double_click", "triple_click"}
    if action in click_names:
        button = args.get("button", {"right_click": "right", "middle_click": "middle"}.get(action, "left"))
        button = "middle" if button == "wheel" else button
        if button not in {"left", "middle", "right", "back", "forward"}:
            raise AmplifierReachError(
                "unsupported_provider_action", "Unsupported mouse button; no input was dispatched."
            )
        if point is None:
            raise AmplifierReachError(
                "fresh_coordinate_required",
                "This target-scoped adapter requires an explicit current screenshot coordinate.",
            )
        return "click", {
            **geometry.point(point),
            "button": button,
            "count": 2 if action == "double_click" else 3 if action == "triple_click" else 1,
            "modifiers": modifiers,
        }
    if action in {"drag", "left_click_drag"}:
        path = (
            args.get("path")
            if provider == "openai"
            else [args.get("start_coordinate"), args.get("coordinate")]
        )
        if not isinstance(path, list) or len(path) < 2:
            raise AmplifierReachError(
                "invalid_provider_action", "A drag requires at least its start and end coordinates."
            )
        return "drag", {"path": [geometry.point(p) for p in path], "modifiers": modifiers}
    if action in {"move", "mouse_move"}:
        return "hover", {**geometry.point(point), "modifiers": modifiers}
    if action == "scroll":
        if point is None:
            raise AmplifierReachError(
                "fresh_coordinate_required", "Scroll needs a current target coordinate."
            )
        if provider == "openai":
            return "scroll", {
                **geometry.delta(args.get("scroll_x", 0), args.get("scroll_y", 0)),
                "origin": geometry.point(point),
                "modifiers": modifiers,
                "unit": "pixels",
            }
        amount = _number(args.get("scroll_amount"), "scroll_amount")
        if amount < 0 or args.get("scroll_direction") not in {"up", "down", "left", "right"}:
            raise AmplifierReachError(
                "invalid_provider_action",
                "Scroll requires a nonnegative amount and up/down/left/right direction.",
            )
        # Wheel clicks are not interchangeable with pixels. Keep the unit explicit.
        return "scroll", {
            "direction": args["scroll_direction"],
            "amount": amount,
            "unit": "wheel_clicks",
            "origin": geometry.point(point),
            "modifiers": modifiers,
        }
    if action == "type":
        if not isinstance(args.get("text"), str):
            raise AmplifierReachError("invalid_provider_action", "Typing requires literal text.")
        return "type", {"text": args["text"]}
    if action in {"key", "keypress"}:
        repeat = args.get("repeat", 1)
        if type(repeat) is not int or not 1 <= repeat <= 100:
            raise AmplifierReachError(
                "invalid_provider_action", "Provider key repeat must be an integer from 1 to 100."
            )
        return "keys", {
            "keys": "+".join(keys(args.get("keys") if provider == "openai" else args.get("text"))),
            "repeat": repeat,
        }
    if action == "wait":
        duration = _number(args.get("duration", 1), "duration")
        if not 0 <= duration <= 300:
            raise AmplifierReachError(
                "invalid_provider_action", "Provider waits must be between zero and 300 seconds."
            )
        return "wait", {"seconds": duration}
    if action == "screenshot":
        return "observe", {}
    if action == "zoom" and provider == "anthropic":
        region = args.get("region")
        if not isinstance(region, list) or len(region) != 4:
            raise AmplifierReachError("invalid_provider_action", "Zoom requires [left, top, right, bottom].")
        left, top, right, bottom = region
        geometry.point([left, top])
        if not left < right <= geometry.image_width or not top < bottom <= geometry.image_height:
            raise AmplifierReachError(
                "invalid_provider_action", "Zoom region must be nonempty and inside the full screenshot."
            )
        return "zoom", {"region": region}
    raise AmplifierReachError(
        "unsupported_provider_action",
        f"{action!r} is not implemented atomically on this target. No substitute or input was dispatched.",
    )


def _body(result):
    while isinstance(result, dict) and isinstance(result.get("result"), dict):
        result = result["result"]
    return result


def _pictured(observation):
    """An observation whose picture a provider action relies on: its coordinates and screenshots come from it."""
    missing = _body(observation).get("screenshot_error")
    if missing:
        raise AmplifierReachError(
            missing.get("code", "screenshot_failed"), missing.get("message", "The picture was not taken. Observe again.")
        )
    return observation


def observation_geometry(observation):
    body = _body(observation)
    shot = body.get("screenshot", {})
    rect = body.get("geometry", body.get("target", {}).get("geometry", {}))
    offset_x = offset_y = 0
    if body.get("target", {}).get("kind") == "browser":
        # A crop/full-page image can start away from the viewport origin. Only
        # explicitly declared target_rect offsets are input coordinates; native
        # window geometry x/y are desktop positions and remain target-relative.
        declared = rect.get("target_rect")
        if declared:
            rect = declared
            offset_x, offset_y = rect.get("x", 0), rect.get("y", 0)
        elif body.get("viewport"):
            rect = body["viewport"]
        elif "viewport_width" in rect:
            rect = {"width": rect["viewport_width"], "height": rect["viewport_height"]}
    return Geometry(
        shot.get("width"), shot.get("height"), rect.get("width"), rect.get("height"), offset_x, offset_y
    )


def _require_features(action, params, advertised):
    features = advertised.get("input_features", {})
    needed = []
    if params.get("modifiers"):
        needed.append("modifiers")
    if params.get("count", 1) > 1:
        needed.append("click_count")
    if params.get("repeat", 1) > 1:
        needed.append("key_repeat")
    if action == "drag":
        needed.append("drag_path")
    if action == "hover":
        needed.append("hover")
    if action == "scroll":
        needed.append("scroll_origin")
        if params.get("unit") not in features.get("scroll_units", []):
            raise AmplifierReachError(
                "unsupported_input_unit",
                f"This target does not advertise {params.get('unit')} scrolling. Use a target/route with that exact unit; no approximation was sent.",
            )
    absent = [name for name in needed if features.get(name) is not True]
    if absent:
        raise AmplifierReachError(
            "unsupported_input_features",
            f"This target does not advertise {', '.join(absent)}. Update its helper or select a compatible route; no input was sent.",
        )


async def execute_provider_actions(
    provider, actions, target, executor, *, geometry=None, version=None, work=None
):
    """Execute in order, stop at the first failure, and account for every item.

    Returned ordered receipts are available to a provider loop owned by a
    caller. Agent uses the same ordinary adapter as a function tool. This does
    not advertise that Agent exposes native computer tool registration.
    """
    if isinstance(actions, dict):
        if actions.get("pending_safety_checks"):
            raise AmplifierReachError(
                "provider_confirmation_required",
                "Provider confirmation checks are pending; resolve them through the calling provider protocol before dispatch.",
            )
        actions = actions.get("actions")
    if not isinstance(actions, list):
        raise AmplifierReachError("invalid_provider_action", "Supply an ordered actions array.")
    prefix = "browser" if target.get("kind") == "browser" else "desktop"
    advertised = _body(await executor("system.capabilities", {})).get(
        "browser" if prefix == "browser" else "native", {}
    )
    observed = await executor(f"{prefix}.observe", {"target": target, "screenshot": True})
    work = work or _body(observed).get("work")
    geometry = (
        Geometry(**geometry) if isinstance(geometry, dict) else geometry or observation_geometry(_pictured(observed))
    )
    results = []
    stopped = False
    for index, item in enumerate(actions):
        row = {"index": index, "id": item.get("id") if isinstance(item, dict) else None}
        if stopped:
            results.append(
                {
                    **row,
                    "status": "not_started",
                    "effect": "none",
                    "error": {
                        "code": "prior_action_failed",
                        "message": "Not executed because an earlier action did not complete.",
                    },
                }
            )
            continue
        try:
            action, params = normalize(provider, item, geometry, version=version)
            _require_features(action, params, advertised)
            if action in {"observe", "zoom"}:
                value = _pictured(await executor(f"{prefix}.observe", {"target": target, "screenshot": True}))
                if action == "zoom":
                    from PIL import Image

                    shot = _body(value)["screenshot"]
                    with Image.open(io.BytesIO(base64.b64decode(shot["base64"], validate=True))) as image:
                        # Resize only for the original full-image model coordinate space.
                        left, top, right, bottom = params["region"]
                        crop = image.crop(
                            (
                                round(left * image.width / geometry.image_width),
                                round(top * image.height / geometry.image_height),
                                round(right * image.width / geometry.image_width),
                                round(bottom * image.height / geometry.image_height),
                            )
                        )
                        buffer = io.BytesIO()
                        crop.save(buffer, format="PNG")
                    value = {
                        "screenshot": {
                            "mime_type": "image/png",
                            "base64": base64.b64encode(buffer.getvalue()).decode(),
                            "width": crop.width,
                            "height": crop.height,
                        },
                        "zoom_region": params["region"],
                        "coordinates_remain": "full_screenshot_pixels",
                    }
            else:
                # Native wheel semantics and held modifiers must be implemented by
                # the common operation; never silently approximate in the adapter.
                if action == "wait":
                    # Interrupts remain responsive during a provider-requested wait;
                    # every readiness check uses the same operation generation.
                    elapsed = 0.0
                    while True:
                        value = await executor(
                            "control.wait_ready",
                            {
                                "target": target,
                                "route": prefix,
                                "work": work,
                                "wait_seconds": 0,
                                "screenshot": elapsed >= params["seconds"],
                            },
                        )
                        if elapsed >= params["seconds"]:
                            break
                        pause = min(0.2, params["seconds"] - elapsed)
                        await asyncio.sleep(pause)
                        elapsed += pause
                    # A provider's wait ends in a picture of the result, and is not done without it.
                    _pictured(_body(value).get("observation") or {})
                    value = {"status": "returned", "observation": value}
                else:
                    value = await executor(
                        f"{prefix}.action",
                        {"target": target, "action": action, "params": params, "work": work},
                    )
            body = _body(value)
            status = body.get("status", "returned") if isinstance(body, dict) else "returned"
            if status in {"not_started", "failed", "partial", "uncertain"} or (
                isinstance(body, dict) and body.get("outcome") == "unknown"
            ):
                stopped = True
            results.append({**row, "status": status, "result": value})
        except Exception as exc:
            stopped = True
            results.append(
                {
                    **row,
                    "status": "failed",
                    "error": exc.as_dict()
                    if isinstance(exc, AmplifierReachError)
                    else {"code": "action_failed", "message": str(exc)},
                }
            )
    return {
        "status": "partial" if stopped else "completed",
        "provider": provider,
        "version": version or VERSIONS.get(provider),
        "results": results,
        "work": work,
    }
