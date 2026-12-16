"""Opt-in native input validation shared by the engine and native adapters.

No backend discovery or effects here. Calls without extension parameters retain
legacy validation and dispatch exactly as before.
"""

import math

from amplifier_reach.errors import AmplifierReachError

INPUT_PROTOCOL_FEATURES = (
    "bounded-cross-window-drag", "leased-input-holds", "provenance-jitter-filter",
)
INPUT_OPTIONS = frozenset({
    "end_target", "coordinate_space", "duration_ms", "steps", "jitter_tolerance_px", "denylist",
})


def _invalid(message):
    raise AmplifierReachError("invalid_request", message, details={"effect": "none"})


def _integer(arguments, name, minimum, maximum):
    if name not in arguments:
        return
    value = arguments[name]
    if isinstance(value, bool) or not isinstance(value, int) or not minimum <= value <= maximum:
        _invalid(f"{name} must be an integer between {minimum} and {maximum}.")


def _coordinate(mapping, name):
    value = mapping.get(name)
    if (isinstance(value, bool) or not isinstance(value, (int, float))
            or (isinstance(value, float) and not math.isfinite(value))):
        _invalid(f"{name} must be a finite coordinate.")
    try:
        float(value)
    except OverflowError:
        _invalid(f"{name} is outside the native coordinate range.")


def _hold(arguments):
    if "duration_ms" not in arguments:
        _invalid("hold requires duration_ms (50 to 5000).")
    if "steps" in arguments or "end_target" in arguments:
        _invalid("steps and end_target are drag-only parameters.")
    kind = arguments.get("kind")
    if kind == "key":
        if not isinstance(arguments.get("key"), str) or not arguments["key"].strip():
            _invalid("Key hold requires a key name.")
        if "coordinate_space" in arguments or "jitter_tolerance_px" in arguments:
            _invalid("Key holds do not accept pointer parameters.")
    elif kind == "mouse":
        _coordinate(arguments, "x")
        _coordinate(arguments, "y")
        if arguments.get("button", "left") not in ("left", "right"):
            _invalid("Mouse hold button must be left or right.")
    else:
        _invalid("hold kind must be key or mouse.")


def _drag(arguments, space, tolerance):
    bounded = bool({"end_target", "duration_ms", "steps", "denylist"}.intersection(arguments))
    bounded = bounded or space == "display" or tolerance > 0
    if not bounded:
        return False
    if "path" in arguments or "duration" in arguments:
        _invalid("Bounded drag uses endpoints and duration_ms, not legacy path/duration.")
    origin = arguments.get("origin", arguments)
    if not isinstance(origin, dict):
        _invalid("drag origin must be an object.")
    _coordinate(origin, "from_x" if "from_x" in origin else "x")
    _coordinate(origin, "from_y" if "from_y" in origin else "y")
    _coordinate(arguments, "to_x")
    _coordinate(arguments, "to_y")
    return True


def _destination(arguments, space):
    if "end_target" not in arguments:
        return
    end = arguments["end_target"]
    if not isinstance(end, dict) or not (end.get("id") or end.get("window_id")):
        _invalid("end_target must be a public desktop window target object.")
    if end.get("kind", "window") != "window" or space != "window":
        _invalid("end_target requires window coordinate_space and a window target.")


def input_requirements(action, arguments):
    """Return required capability flags after validating only opt-in extensions."""
    if not isinstance(arguments, dict):
        _invalid("params must be an object.")
    if action != "hold" and not INPUT_OPTIONS.intersection(arguments):
        return set()
    if action not in ("drag", "hold"):
        _invalid("Extended input parameters require drag or hold.")
    _integer(arguments, "duration_ms", 50, 5000)
    _integer(arguments, "steps", 2, 120)
    tolerance = arguments.get("jitter_tolerance_px", 0.0)
    if isinstance(tolerance, bool) or not isinstance(tolerance, (int, float)) or not 0 <= tolerance <= 8:
        _invalid("jitter_tolerance_px must be a finite number between 0 and 8.")
    space = arguments.get("coordinate_space", "window")
    if space not in ("window", "display"):
        _invalid("coordinate_space must be window or display.")
    _destination(arguments, space)
    denylist = arguments.get("denylist")
    if denylist is not None and (
        not isinstance(denylist, (list, tuple, set)) or not all(isinstance(item, str) for item in denylist)
    ):
        _invalid("denylist must be a list of strings.")
    requirements = set()
    if action == "hold":
        _hold(arguments)
        requirements.add("leased_hold")
    elif _drag(arguments, space, tolerance):
        requirements.add("bounded_drag")
    if tolerance > 0:
        requirements.add("provenance_jitter_filter")
    return requirements
