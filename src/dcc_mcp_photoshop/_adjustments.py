"""Validation, layer-eligibility checks, and ActionDescriptors for adjustments and transforms.

Pure-Python contracts shared by the typed ``photoshop-adjustment`` tools
(``adjust_brightness_contrast``, ``adjust_hue_saturation``, ``auto_levels``,
``invert``) and ``photoshop-layers`` (``transform_layer``). Keeping parameter
validation, target-layer guards, descriptor construction, and read-back
verification here lets the offline test suite pin down every contract without a
running Photoshop host.

Native end-to-end verification (real PSD fixture, pixel/bounds read-back, and
single-step undo) requires a live Photoshop session behind the adobepy broker
and is tracked separately from offline unit tests.
"""

from __future__ import annotations

import math
from typing import Any, Callable, Dict, List, Mapping, Optional, Tuple, Union

from adobe.dcc_mcp import AdobePythonError, adobe_error, adobe_exception, adobe_success

from dcc_mcp_photoshop._layer_effect import (
    DEFAULT_PER_AXIS,
    EffectProbeUnavailable,
    channel_delta,
    document_size,
    find_layer,
    grid_points,
    iter_layers,
    read_composite_colors,
)

# Structured error codes surfaced on error responses.
ERR_NO_DOCUMENT = "no_active_document"
ERR_LAYER_NOT_FOUND = "layer_not_found"
ERR_UNSUPPORTED_LAYER_KIND = "unsupported_layer_kind"
ERR_LAYER_LOCKED = "layer_locked"
ERR_INVALID_PARAMETER = "invalid_parameter"
ERR_NO_OP_TRANSFORM = "no_op_transform"

# Layer kinds that accept direct raster image adjustments.
_PIXEL_LAYER_KINDS = frozenset({"pixel", "normal"})

# Anchor point names mapped to Photoshop quadCenterState enum values.
ANCHOR_POINTS: Dict[str, str] = {
    "center": "QCSAverage",
    "top_left": "QCSCorner0",
    "top_center": "QCSSide0",
    "top_right": "QCSCorner1",
    "middle_left": "QCSSide3",
    "middle_right": "QCSSide1",
    "bottom_left": "QCSCorner3",
    "bottom_center": "QCSSide2",
    "bottom_right": "QCSCorner2",
}

# Interpolation names mapped to Photoshop interpolationType enum values.
INTERPOLATION_MODES: Dict[str, str] = {
    "bicubic": "bicubic",
    "bilinear": "bilinear",
    "nearest": "nearestNeighbor",
    "bicubic_smoother": "bicubicSmoother",
    "bicubic_sharper": "bicubicSharper",
    "bicubic_automatic": "bicubicAutomatic",
}


class AdjustmentError(ValueError):
    """Raised when an adjustment or transform argument or target layer is invalid."""

    def __init__(
        self, message: str, *, error_code: str = ERR_INVALID_PARAMETER, detail: Optional[Dict[str, Any]] = None
    ) -> None:
        super().__init__(message)
        self.error_code = error_code
        self.detail: Dict[str, Any] = dict(detail or {})


# ---------------------------------------------------------------------------
# Numeric validation
# ---------------------------------------------------------------------------


def _require_number(
    value: Any,
    name: str,
    *,
    minimum: Optional[float] = None,
    maximum: Optional[float] = None,
    strictly_positive: bool = False,
) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise AdjustmentError(
            f"{name} must be a finite number, got {type(value).__name__}",
            error_code=ERR_INVALID_PARAMETER,
        )
    parsed = float(value)
    if not math.isfinite(parsed):
        raise AdjustmentError(
            f"{name} must be finite, got {value!r}",
            error_code=ERR_INVALID_PARAMETER,
        )
    if strictly_positive and parsed <= 0.0:
        raise AdjustmentError(
            f"{name} must be > 0, got {parsed}",
            error_code=ERR_INVALID_PARAMETER,
        )
    if minimum is not None and parsed < minimum:
        raise AdjustmentError(
            f"{name} must be within [{minimum}, {maximum}], got {parsed}",
            error_code=ERR_INVALID_PARAMETER,
        )
    if maximum is not None and parsed > maximum:
        raise AdjustmentError(
            f"{name} must be within [{minimum}, {maximum}], got {parsed}",
            error_code=ERR_INVALID_PARAMETER,
        )
    return parsed


def _require_bool(value: Any, name: str) -> bool:
    if not isinstance(value, bool):
        raise AdjustmentError(
            f"{name} must be a boolean, got {type(value).__name__}",
            error_code=ERR_INVALID_PARAMETER,
        )
    return value


def validate_brightness_contrast(
    brightness: Any,
    contrast: Any,
    use_legacy: Any = False,
) -> Tuple[float, float, bool]:
    """Validate Brightness/Contrast parameters."""
    b = _require_number(brightness, "brightness", minimum=-150.0, maximum=150.0)
    c = _require_number(contrast, "contrast", minimum=-50.0, maximum=100.0)
    legacy = _require_bool(use_legacy, "use_legacy")
    return b, c, legacy


def validate_hue_saturation(
    hue: Any = 0.0,
    saturation: Any = 0.0,
    lightness: Any = 0.0,
    colorize: Any = False,
) -> Tuple[float, float, float, bool]:
    """Validate Hue/Saturation parameters.

    Hue accepts ``[-180, 180]`` in standard relative mode and ``[0, 360]``
    when ``colorize`` is ``True``.
    """
    col = _require_bool(colorize, "colorize")
    hue_min, hue_max = (0.0, 360.0) if col else (-180.0, 180.0)
    h = _require_number(hue, "hue", minimum=hue_min, maximum=hue_max)
    s = _require_number(saturation, "saturation", minimum=-100.0, maximum=100.0)
    l_val = _require_number(lightness, "lightness", minimum=-100.0, maximum=100.0)
    return h, s, l_val, col


def validate_transform(
    dx: Any = 0.0,
    dy: Any = 0.0,
    scale_x: Any = 100.0,
    scale_y: Any = 100.0,
    angle: Any = 0.0,
    anchor: str = "center",
    interpolation: str = "bicubic",
) -> Dict[str, Any]:
    """Validate layer transform arguments and reject identity no-ops."""
    off_x = _require_number(dx, "dx")
    off_y = _require_number(dy, "dy")
    sx = _require_number(scale_x, "scale_x", strictly_positive=True)
    sy = _require_number(scale_y, "scale_y", strictly_positive=True)
    ang = _require_number(angle, "angle", minimum=-360.0, maximum=360.0)
    if not isinstance(anchor, str) or anchor not in ANCHOR_POINTS:
        raise AdjustmentError(
            f"anchor must be one of: {', '.join(sorted(ANCHOR_POINTS))}",
            error_code=ERR_INVALID_PARAMETER,
        )
    if not isinstance(interpolation, str) or interpolation not in INTERPOLATION_MODES:
        raise AdjustmentError(
            f"interpolation must be one of: {', '.join(sorted(INTERPOLATION_MODES))}",
            error_code=ERR_INVALID_PARAMETER,
        )
    if off_x == 0.0 and off_y == 0.0 and sx == 100.0 and sy == 100.0 and ang == 0.0:
        raise AdjustmentError(
            "Transform is an identity no-op; specify at least one non-zero offset, non-100 scale, or non-zero angle.",
            error_code=ERR_NO_OP_TRANSFORM,
        )
    return {
        "dx": off_x,
        "dy": off_y,
        "scale_x": sx,
        "scale_y": sy,
        "angle": ang,
        "anchor": anchor,
        "interpolation": interpolation,
    }


# ---------------------------------------------------------------------------
# ActionDescriptor builders
# ---------------------------------------------------------------------------


def select_layer_descriptor(name: str, layer_id: Optional[Union[int, str]] = None) -> Dict[str, Any]:
    """Build a descriptor selecting a layer by stable id when available, else name."""
    target: Dict[str, Any] = (
        {"_ref": "layer", "_id": layer_id} if layer_id is not None else {"_ref": "layer", "_name": name}
    )
    return {"_obj": "select", "_target": [target], "makeVisible": False}


def build_brightness_contrast_descriptor(
    brightness: float,
    contrast: float,
    use_legacy: bool = False,
) -> Dict[str, Any]:
    """Build a direct ``brightnessEvent`` ActionDescriptor for the active layer."""
    return {
        "_obj": "brightnessEvent",
        "brightness": brightness,
        "center": contrast,
        "useLegacy": bool(use_legacy),
    }


def build_hue_saturation_descriptor(
    hue: float = 0.0,
    saturation: float = 0.0,
    lightness: float = 0.0,
    colorize: bool = False,
) -> Dict[str, Any]:
    """Build a direct ``hueSaturation`` ActionDescriptor for the active layer."""
    return {
        "_obj": "hueSaturation",
        "presetKind": {"_enum": "presetKindType", "_value": "presetKindCustom"},
        "colorize": bool(colorize),
        "adjustment": [
            {
                "_obj": "hueSatAdjustmentV2",
                "hue": hue,
                "saturation": saturation,
                "lightness": lightness,
            }
        ],
    }


def build_auto_levels_descriptor() -> Dict[str, Any]:
    """Build a direct Auto Levels (``levels`` with ``auto=True``) ActionDescriptor."""
    return {"_obj": "levels", "auto": True}


def build_invert_descriptor() -> Dict[str, Any]:
    """Build a direct ``invert`` ActionDescriptor for the active layer."""
    return {"_obj": "invert"}


def build_transform_descriptor(params: Mapping[str, Any]) -> Dict[str, Any]:
    """Build a ``transform`` ActionDescriptor from validated transform parameters."""
    descriptor: Dict[str, Any] = {
        "_obj": "transform",
        "_target": [{"_ref": "layer", "_enum": "ordinal", "_value": "targetEnum"}],
        "freeTransformCenterState": {
            "_enum": "quadCenterState",
            "_value": ANCHOR_POINTS[params["anchor"]],
        },
        "interfaceIconFrameDimmed": {
            "_enum": "interpolationType",
            "_value": INTERPOLATION_MODES[params["interpolation"]],
        },
    }
    dx = float(params["dx"])
    dy = float(params["dy"])
    if dx != 0.0 or dy != 0.0:
        descriptor["offset"] = {
            "_obj": "offset",
            "horizontal": {"_unit": "pixelsUnit", "_value": dx},
            "vertical": {"_unit": "pixelsUnit", "_value": dy},
        }
    scale_x = float(params["scale_x"])
    scale_y = float(params["scale_y"])
    if scale_x != 100.0:
        descriptor["width"] = {"_unit": "percentUnit", "_value": scale_x}
    if scale_y != 100.0:
        descriptor["height"] = {"_unit": "percentUnit", "_value": scale_y}
    angle = float(params["angle"])
    if angle != 0.0:
        descriptor["angle"] = {"_unit": "angleUnit", "_value": angle}
    return descriptor


# ---------------------------------------------------------------------------
# Layer resolution, eligibility guards, and read-back helpers
# ---------------------------------------------------------------------------


def _layer_payload(layer: Any) -> Mapping[str, Any]:
    payload = getattr(layer, "_payload", None)
    return payload if isinstance(payload, Mapping) else {}


def _extract_unit_number(raw: Any) -> Optional[float]:
    if isinstance(raw, Mapping) and "_value" in raw:
        raw = raw["_value"]
    if isinstance(raw, bool):
        return None
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return None
    return value if math.isfinite(value) else None


def read_layer_bounds(app: Any, name: str, layer_id: Optional[Union[int, str]] = None) -> Optional[Dict[str, float]]:
    """Return ``{left, top, right, bottom}`` in pixels, handling unit dicts."""
    target: Dict[str, Any] = (
        {"_ref": "layer", "_id": layer_id} if layer_id is not None else {"_ref": "layer", "_name": name}
    )
    try:
        result = app.batch_play(
            [
                {
                    "_obj": "get",
                    "_target": [{"_ref": "property", "_property": "bounds"}, target],
                }
            ],
            modal=True,
            command_name="Get layer bounds",
        )
    except Exception:  # noqa: BLE001 - optional read-back must not abort callers
        return None

    payload = result[0] if isinstance(result, list) and result else result
    bounds = payload.get("bounds") if isinstance(payload, Mapping) else None
    if not isinstance(bounds, Mapping):
        return None
    parsed: Dict[str, float] = {}
    for key in ("left", "top", "right", "bottom"):
        val = _extract_unit_number(bounds.get(key))
        if val is None:
            return None
        parsed[key] = val
    return parsed


def _read_layer_locking(app: Any, layer: Any) -> Dict[str, bool]:
    """Inspect layer locking flags from payload and, when missing, host metadata."""
    payload = _layer_payload(layer)
    flags: Dict[str, bool] = {}

    if isinstance(getattr(layer, "locked", None), bool):
        flags["locked"] = bool(layer.locked)
    if isinstance(payload.get("locked"), bool):
        flags["locked"] = bool(payload["locked"])
    if isinstance(payload.get("allLocked"), bool):
        flags["protectAll"] = bool(payload["allLocked"])
    if isinstance(payload.get("pixelsLocked"), bool):
        flags["protectPixels"] = bool(payload["pixelsLocked"])
    if isinstance(payload.get("positionLocked"), bool):
        flags["protectPosition"] = bool(payload["positionLocked"])

    locking = payload.get("layerLocking")
    if isinstance(locking, Mapping):
        for key in ("protectAll", "protectPixels", "protectPosition"):
            if isinstance(locking.get(key), bool):
                flags[key] = bool(locking[key])

    if flags:
        return flags

    layer_id = getattr(layer, "id", None)
    name = getattr(layer, "name", None)
    if layer_id is None and not name:
        return flags
    target: Dict[str, Any] = (
        {"_ref": "layer", "_id": layer_id} if layer_id is not None else {"_ref": "layer", "_name": name}
    )
    try:
        result = app.batch_play(
            [
                {
                    "_obj": "get",
                    "_target": [{"_ref": "property", "_property": "layerLocking"}, target],
                }
            ],
            modal=True,
            command_name="Get layer locking",
        )
    except Exception:  # noqa: BLE001 - optional guard fallback on limited mocks/hosts
        return flags

    item = result[0] if isinstance(result, list) and result else result
    host_locking = item.get("layerLocking") if isinstance(item, Mapping) else None
    if isinstance(host_locking, Mapping):
        for key in ("protectAll", "protectPixels", "protectPosition"):
            if isinstance(host_locking.get(key), bool):
                flags[key] = bool(host_locking[key])
    return flags


def layer_snapshot(layer: Any, bounds: Optional[Dict[str, float]] = None) -> Dict[str, Any]:
    """Build a serializable metadata snapshot for a layer."""
    info: Dict[str, Any] = {
        "id": getattr(layer, "id", None),
        "name": getattr(layer, "name", None),
        "kind": getattr(layer, "kind", None),
        "visible": getattr(layer, "visible", None),
        "opacity": getattr(layer, "opacity", None),
    }
    if bounds is not None:
        info["bounds"] = bounds
    return info


def resolve_target_layer(
    app: Any,
    layer_name: Optional[str] = None,
    *,
    require_pixel: bool = False,
    lock_check: str = "pixels",
) -> Any:
    """Resolve and validate the target layer before executing any mutation.

    Args:
        app: Connected :class:`adobe.photoshop.Photoshop` session.
        layer_name: Explicit target layer name. When ``None``, uses the active layer.
        require_pixel: When ``True``, rejects non-pixel layers (text, smart object,
            group, adjustment, shape/fill) without rasterizing.
        lock_check: ``"pixels"`` for image adjustments or ``"position"`` for transforms.

    Raises:
        AdjustmentError: With a structured ``error_code`` and diagnostic ``detail``.
    """
    if getattr(app, "activeDocument", None) is None:
        raise AdjustmentError(
            "No active document is open in Photoshop.",
            error_code=ERR_NO_DOCUMENT,
        )

    if layer_name is not None:
        if not isinstance(layer_name, str) or not layer_name.strip():
            raise AdjustmentError(
                "layer_name must be a non-empty string.",
                error_code=ERR_INVALID_PARAMETER,
            )
        layer = find_layer(app, layer_name)
        if layer is None:
            raise AdjustmentError(
                f"Layer '{layer_name}' was not found in the active document.",
                error_code=ERR_LAYER_NOT_FOUND,
                detail={"layer_name": layer_name},
            )
    else:
        layer = getattr(app, "activeLayer", None)
        if layer is None:
            raise AdjustmentError(
                "No active layer is selected in the active document.",
                error_code=ERR_LAYER_NOT_FOUND,
            )

    name = getattr(layer, "name", None) or layer_name or ""
    kind = str(getattr(layer, "kind", "") or "").strip().lower()
    is_smart_object = bool(getattr(layer, "is_smart_object", False))
    has_children = bool(getattr(layer, "has_children", False))

    if require_pixel:
        if is_smart_object:
            raise AdjustmentError(
                f"Layer '{name}' is a smart object and cannot be adjusted destructively; "
                "use a non-destructive adjustment layer or rasterize it explicitly first.",
                error_code=ERR_UNSUPPORTED_LAYER_KIND,
                detail={"layer_name": name, "layer_kind": kind or "smart_object"},
            )
        if has_children:
            raise AdjustmentError(
                f"Layer '{name}' is a layer group and cannot be adjusted directly; "
                "select an unlocked pixel layer inside the group.",
                error_code=ERR_UNSUPPORTED_LAYER_KIND,
                detail={"layer_name": name, "layer_kind": kind or "group"},
            )
        if kind and kind not in _PIXEL_LAYER_KINDS:
            raise AdjustmentError(
                f"Layer '{name}' has kind '{kind}', which does not support direct pixel adjustments; "
                "this tool never rasterizes layers automatically.",
                error_code=ERR_UNSUPPORTED_LAYER_KIND,
                detail={"layer_name": name, "layer_kind": kind},
            )

    locking = _read_layer_locking(app, layer)
    blocked_by = None
    if locking.get("locked") or locking.get("protectAll"):
        blocked_by = "all"
    elif lock_check == "pixels" and locking.get("protectPixels"):
        blocked_by = "pixels"
    elif lock_check == "position" and locking.get("protectPosition"):
        blocked_by = "position"

    if blocked_by is not None:
        raise AdjustmentError(
            f"Layer '{name}' is locked ({blocked_by}) and cannot be modified; unlock it first.",
            error_code=ERR_LAYER_LOCKED,
            detail={"layer_name": name, "layer_kind": kind or None, "lock_type": blocked_by},
        )

    return layer


def _safe_document_size(app: Any) -> Optional[Tuple[float, float]]:
    try:
        return document_size(app)
    except Exception:  # noqa: BLE001 - optional canvas clamp must not abort sampling
        return None


def _find_layer_by_id_or_name(
    app: Any,
    layer_name: str,
    layer_id: Optional[Union[int, str]] = None,
) -> Optional[Any]:
    """Locate a layer by stable ``id`` when known, falling back to ``name`` only if ``id`` is absent."""
    if layer_id is None:
        return find_layer(app, layer_name)
    document = getattr(app, "activeDocument", None)
    if document is None:
        return None
    for candidate in iter_layers(getattr(document, "layers", None)):
        if getattr(candidate, "id", None) == layer_id:
            return candidate
    return None


def _sample_bounds_colors(
    app: Any,
    bounds: Optional[Dict[str, float]],
    per_axis: int = DEFAULT_PER_AXIS,
) -> Optional[Tuple[List[Tuple[float, float]], List[List[float]]]]:
    if not bounds:
        return None
    if bounds["right"] <= bounds["left"] or bounds["bottom"] <= bounds["top"]:
        return None
    try:
        points = grid_points(bounds, per_axis=per_axis, limit=_safe_document_size(app))
        colors = read_composite_colors(app, points)
    except (ValueError, EffectProbeUnavailable):
        return None
    return points, colors


def _compare_samples(
    before: Optional[List[List[float]]],
    after: Optional[List[List[float]]],
) -> Dict[str, Any]:
    if before is None or after is None or len(before) != len(after) or not before:
        return {
            "status": "metadata_only",
            "changed": None,
            "reason": "Composite color sampling was unavailable for pixel read-back.",
        }
    deltas = [channel_delta(b, a) for b, a in zip(before, after)]
    max_delta = round(max(deltas), 3)
    changed = max_delta > 0.0
    return {
        "status": "verified_changed" if changed else "verified_unchanged",
        "changed": changed,
        "max_delta": max_delta,
        "sample_count": len(deltas),
    }


def apply_pixel_adjustment(
    app: Any,
    layer: Any,
    descriptor: Dict[str, Any],
    *,
    command_name: str,
    verify: bool = True,
    parameters: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Select ``layer``, apply ``descriptor`` as one undoable step, and verify read-back."""
    layer_name = str(getattr(layer, "name", "") or "")
    layer_id = getattr(layer, "id", None)
    bounds_before = read_layer_bounds(app, layer_name, layer_id) if verify else None
    before_snap = layer_snapshot(layer, bounds_before)

    before_samples = _sample_bounds_colors(app, bounds_before) if verify else None

    result = app.batch_play(
        [select_layer_descriptor(layer_name, layer_id), descriptor],
        modal=True,
        command_name=command_name,
    )

    payload: Dict[str, Any] = {
        "layer_name": layer_name,
        "layer_id": layer_id,
        "layer": before_snap,
        "parameters": dict(parameters or {}),
        "undoable": True,
        "result": result,
    }
    if verify:
        bounds_after = read_layer_bounds(app, layer_name, layer_id)
        after_layer_info: Optional[Dict[str, Any]] = None
        layer_present: Optional[bool] = None
        try:
            after_layer = _find_layer_by_id_or_name(app, layer_name, layer_id)
            if after_layer is not None:
                after_layer_info = layer_snapshot(after_layer, bounds_after)
                layer_present = True
            else:
                layer_present = False
        except Exception:  # noqa: BLE001 - optional read-back must not fail a committed mutation
            after_layer_info = None
            layer_present = None
        payload["after_layer"] = after_layer_info
        after_colors = None
        if before_samples is not None:
            points, before_colors = before_samples
            try:
                after_colors = read_composite_colors(app, points)
            except EffectProbeUnavailable:
                after_colors = None
            payload["verification"] = _compare_samples(before_colors, after_colors)
        else:
            payload["verification"] = _compare_samples(None, None)
        payload["verification"]["layer_present"] = layer_present
    return payload


def apply_layer_transform(
    app: Any,
    layer: Any,
    params: Mapping[str, Any],
    *,
    command_name: str = "Transform layer",
    verify: bool = True,
) -> Dict[str, Any]:
    """Select ``layer``, apply ``transform`` as one undoable step, and read back bounds."""
    layer_name = str(getattr(layer, "name", "") or "")
    layer_id = getattr(layer, "id", None)
    bounds_before = read_layer_bounds(app, layer_name, layer_id) if verify else None
    descriptor = build_transform_descriptor(params)

    result = app.batch_play(
        [select_layer_descriptor(layer_name, layer_id), descriptor],
        modal=True,
        command_name=command_name,
    )

    payload: Dict[str, Any] = {
        "layer_name": layer_name,
        "layer_id": layer_id,
        "transform": dict(params),
        "undoable": True,
        "result": result,
    }
    if verify:
        bounds_after = read_layer_bounds(app, layer_name, layer_id)
        if bounds_before is not None and bounds_after is not None:
            changed = any(abs(bounds_after[k] - bounds_before[k]) > 1e-3 for k in ("left", "top", "right", "bottom"))
            verification: Dict[str, Any] = {
                "status": "verified_changed" if changed else "verified_unchanged",
                "bounds_changed": changed,
            }
        else:
            verification = {
                "status": "metadata_only",
                "bounds_changed": None,
                "reason": "Layer bounds were unavailable for transform read-back.",
            }
        payload["bounds_before"] = bounds_before
        payload["bounds_after"] = bounds_after
        payload["verification"] = verification
    return payload


def format_error_response(exc: AdjustmentError, title: str) -> Tuple[str, str, Dict[str, Any]]:
    """Extract ``(title, error_message, context)`` for :func:`adobe.dcc_mcp.adobe_error`."""
    context: Dict[str, Any] = {"error_code": exc.error_code}
    context.update(exc.detail)
    return title, str(exc), context


def run_adobe_layer_operation(
    app_factory: Callable[[], Any],
    *,
    layer_name: Optional[str],
    require_pixel: bool,
    lock_check: str,
    resolve_error_title: str,
    build_message: Callable[[str], str],
    execute: Callable[[Any, Any], Dict[str, Any]],
    prompt: str,
    failure_message: str = "Adobe operation failed",
) -> Dict[str, Any]:
    """Run session lookup, target-layer validation, and mutation under adobepy diagnostics.

    Maps :class:`AdjustmentError` to :func:`adobe.dcc_mcp.adobe_error` and any
    :class:`adobe.dcc_mcp.AdobePythonError` raised during connection, target
    resolution, or mutation to :func:`adobe.dcc_mcp.adobe_exception` so callers
    always receive structured ``context["adobepy"]`` and recovery suggestions.
    """
    try:
        app = app_factory()
        layer = resolve_target_layer(app, layer_name, require_pixel=require_pixel, lock_check=lock_check)
        payload = execute(app, layer)
    except AdjustmentError as exc:
        title, msg, ctx = format_error_response(exc, resolve_error_title)
        return adobe_error(title, msg, **ctx)
    except AdobePythonError as exc:
        return adobe_exception(exc, message=failure_message, prompt=prompt)

    display_name = str(payload.get("layer_name") or getattr(layer, "name", "") or layer_name or "")
    return adobe_success(build_message(display_name), prompt=prompt, **payload)
