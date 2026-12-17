"""Pure-Python contracts for layer-mask and vector-path tool scripts.

This module performs no host I/O.  It builds the ``batchPlay`` ActionDescriptors
and UXP JavaScript that skill scripts send through the adobepy facade, and it
parses the structured payloads those scripts read back.  Keeping the contract
here lets the offline suite pin request shapes, error handling, and the pixel
summary math without a running Photoshop host.

Native end-to-end acceptance requires a deployed, authenticated broker and a
loaded UXP bridge and is a separate gate.  This module never fabricates native
results: it only shapes requests and interprets host payloads.  The UXP scripts
below deliberately return structured ``{error: ...}`` objects instead of
throwing so a host without a given API degrades into an explicit tool error.
"""

from __future__ import annotations

import json
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

# Canonical mask source names exposed by ``create_layer_mask``.  The three
# ActionManager modes map to Photoshop's ``userMaskEnabled`` enum values.
# ``grayscale`` is handled by a separate descriptor sequence (mask + fill).
MASK_TYPES: Tuple[str, ...] = ("reveal-all", "hide-all", "selection", "grayscale")

_USER_MASK_MODE = {
    "reveal-all": "revealAll",
    "hide-all": "hideAll",
    "selection": "revealSelection",
}


class MaskPathError(ValueError):
    """Raised when an argument is invalid or a host payload is unusable."""


# ---------------------------------------------------------------------------
# Layer-mask ActionDescriptors (mutations go through ``batchPlay``)
# ---------------------------------------------------------------------------


def make_mask_descriptor(mask_type: str) -> Dict[str, Any]:
    """Build the recorded Photoshop user-mask ``make`` descriptor.

    The action structure follows Photoshop's "Add layer mask" recording:
    create a new ``channel`` (``new``), target the mask (``at``) and set
    ``using`` to ``userMaskEnabled`` with the corresponding reveal mode.
    ``grayscale`` is not a ``userMaskEnabled`` mode and is built by
    :func:`make_grayscale_mask_descriptors` instead.

    Args:
        mask_type: One of ``reveal-all``, ``hide-all``, ``selection``.

    Returns:
        An ActionDescriptor dict for the ``make`` operation.

    Raises:
        MaskPathError: If ``mask_type`` is not supported by this descriptor.
    """
    if mask_type == "grayscale":
        raise MaskPathError("grayscale mask requires the fill descriptor sequence")
    if mask_type not in _USER_MASK_MODE:
        raise MaskPathError(f"invalid mask type: {mask_type!r}")
    return {
        "_obj": "make",
        "new": {"_class": "channel"},
        "at": {"_ref": "channel", "_enum": "channel", "_value": "mask"},
        "using": {"_enum": "userMaskEnabled", "_value": _USER_MASK_MODE[mask_type]},
    }


def make_grayscale_mask_descriptors(fill: int = 128) -> List[Dict[str, Any]]:
    """Build the descriptor sequence for a flat grayscale-filled mask.

    A mask "from grayscale fill" is a reveal-all mask whose channel is then
    filled with a flat gray value.  Defining the pixel source here (rather than
    leaving it implicit) keeps the request shape honest.

    Args:
        fill: Gray level in ``[0, 255]`` written to the mask channel.

    Raises:
        MaskPathError: If ``fill`` is out of range.
    """
    try:
        gray = int(fill)
    except (TypeError, ValueError) as exc:
        raise MaskPathError("grayscale fill must be an integer within [0, 255]") from exc
    if not 0 <= gray <= 255:
        raise MaskPathError("grayscale fill must be within [0, 255]")
    return [
        make_mask_descriptor("reveal-all"),
        {
            "_obj": "fill",
            "at": {"_ref": "channel", "_enum": "channel", "_value": "mask"},
            "using": {"_enum": "fillContents", "_value": "color"},
            "color": {"_obj": "RGBColor", "red": gray, "green": gray, "blue": gray},
            "opacity": {"_unit": "percentUnit", "_value": 100},
            "mode": {"_enum": "blendMode", "_value": "normal"},
        },
    ]


def build_mask_descriptors(mask_type: str, fill: int = 128) -> List[Dict[str, Any]]:
    """Return the full descriptor list for a mask source type."""
    if mask_type == "grayscale":
        return make_grayscale_mask_descriptors(fill)
    return [make_mask_descriptor(mask_type)]


def set_mask_enabled_descriptor(enabled: bool) -> Dict[str, Any]:
    """Build the descriptor that enables or disables the active layer mask."""
    return {
        "_obj": "set",
        "_target": [{"_ref": "channel", "_enum": "channel", "_value": "mask"}],
        "to": {"_obj": "channel", "enabled": bool(enabled)},
    }


def delete_mask_descriptor() -> Dict[str, Any]:
    """Build the descriptor that deletes the active layer mask."""
    return {"_obj": "delete", "_target": [{"_ref": "channel", "_enum": "channel", "_value": "mask"}]}


# ---------------------------------------------------------------------------
# UXP JavaScript (reads; built as strings so they stay unit-testable)
# ---------------------------------------------------------------------------

# ActionManager reads of document state must run inside executeAsModal in UXP.
# The scripts select a layer from ``doc.activeLayers`` (the supported UXP
# collection) and read mask state via ActionManager ``hasUserMask`` /
# ``userMaskEnabled`` rather than the unsupported ``maskType`` / ``maskVisible``
# layer properties.
_READ_MASK_JS = """(async function () {
  var result = await require("photoshop").core.executeAsModal(async function () {
    var ps = require("photoshop");
    var doc = ps.app.activeDocument;
    if (!doc) { return { error: "no-active-document" }; }
    var active = doc.activeLayers || [];
    if (!active.length) { return { error: "no-active-layer" }; }
    var layer = active[0];
    var props = await ps.action.batchPlay([
      {_obj: "get", _target: [{_ref: "layer", _id: layer.id}], _property: "hasUserMask"},
      {_obj: "get", _target: [{_ref: "layer", _id: layer.id}], _property: "userMaskEnabled"}
    ], {});
    var hasMask = !!(props[0] && props[0].hasUserMask);
    var enabled = props[1] ? !!props[1].userMaskEnabled : null;
    return {
      layerId: layer.id,
      layerName: layer.name,
      hasMask: hasMask,
      maskEnabled: hasMask ? enabled : null
    };
  }, { commandName: "Read layer mask state" });
  return result;
})()"""

_READ_MASK_SUMMARY_JS = """(async function () {
  var result = await require("photoshop").core.executeAsModal(async function () {
    var ps = require("photoshop");
    var doc = ps.app.activeDocument;
    if (!doc) { return { error: "no-active-document" }; }
    var active = doc.activeLayers || [];
    if (!active.length) { return { error: "no-active-layer" }; }
    var layer = active[0];
    var state = await ps.action.batchPlay([
      {_obj: "get", _target: [{_ref: "layer", _id: layer.id}], _property: "hasUserMask"}
    ], {});
    if (!state.length || !state[0].hasUserMask) { return { error: "no-layer-mask" }; }
    // Read the selected layer's user mask through ActionManager.  The
    // channel/mask target resolves to the active layer's mask.  Scanning
    // doc.channels by kind cannot work: documented ChannelType values are
    // component/maskedAreas/selectedAreas/spot, so such a scan would wrongly
    // report mask-channel-unavailable for every layer that has a user mask.
    var maskTarget = [{_ref: "channel", _enum: "channel", _value: "mask"}];
    var histogram = null;
    var bounds = null;
    try {
      var props = await ps.action.batchPlay([
        {_obj: "get", _target: maskTarget, _property: "histogram"},
        {_obj: "get", _target: maskTarget, _property: "bounds"}
      ], {});
      histogram = props[0] ? props[0].histogram : null;
      var b = props[1] ? props[1].bounds : null;
      if (b) { bounds = { top: b.top, left: b.left, bottom: b.bottom, right: b.right }; }
    } catch (e) {
      return { error: "histogram-unavailable", message: String(e) };
    }
    if (!histogram || !histogram.length) { return { error: "histogram-unavailable" }; }
    return { bounds: bounds, samples: Array.prototype.slice.call(histogram), source: "histogram" };
  }, { commandName: "Read mask summary" });
  return result;
})()"""

_CREATE_PATH_JS = """(async function () {
  var args = __ARGS_JSON__;
  try {
    var ps = require("photoshop");
    var doc = ps.app.activeDocument;
    if (!doc) { return { error: "no-active-document" }; }
    if (!doc.pathItems || typeof doc.pathItems.add !== "function") {
      return { error: "path-api-unavailable" };
    }
    return await ps.core.executeAsModal(async function () {
      var PointKind = ps.constants.PointKind;
      var ShapeOperation = ps.constants.ShapeOperation;
      var pts = args.anchors.map(function (p) {
        return { anchor: [p[0], p[1]], leftDirection: [p[0], p[1]],
                 rightDirection: [p[0], p[1]], kind: PointKind.SMOOTHPOINT };
      });
      var subpath = { operation: ShapeOperation.SHAPEADD, closed: args.closed, entireSubPath: pts };
      var path = doc.pathItems.add(args.name, [subpath]);
      return {
        created: true,
        name: path.name,
        anchorCount: pts.length,
        closed: args.closed
      };
    }, { commandName: "Create vector path" });
  } catch (e) {
    return { error: "host-exception", message: String(e && e.message ? e.message : e) };
  }
})()"""

_READ_PATH_JS = """(function () {
  var name = __NAME_JSON__;
  try {
    var ps = require("photoshop");
    var doc = ps.app.activeDocument;
    if (!doc) { return { error: "no-active-document" }; }
    if (!doc.pathItems) { return { error: "path-api-unavailable" }; }
    for (var i = 0; i < doc.pathItems.length; i++) {
      var item = doc.pathItems[i];
      if (item.name === name) {
        var subpaths = item.subPathItems;
        if (!subpaths) { return { error: "subpaths-unavailable", name: name }; }
        var count = 0;
        try {
          for (var s = 0; s < subpaths.length; s++) {
            var points = subpaths[s].pathPoints;
            if (!points) { return { error: "path-points-unavailable", name: name }; }
            count += points.length;
          }
        } catch (e) {
          return { error: "anchor-count-unavailable", name: name, message: String(e) };
        }
        return { exists: true, name: item.name, anchorCount: count };
      }
    }
    return { exists: false, name: name };
  } catch (e) {
    return { error: "host-exception", message: String(e && e.message ? e.message : e) };
  }
})()"""


def build_read_mask_js() -> str:
    """Return UXP JS that reads the active layer's mask state."""
    return _READ_MASK_JS


def build_read_mask_summary_js() -> str:
    """Return UXP JS that reads mask bounds and a gray-level histogram."""
    return _READ_MASK_SUMMARY_JS


def build_create_path_js(name: str, anchors: Sequence[Sequence[float]], closed: bool = True) -> str:
    """Build UXP JS that creates a vector path from anchor points.

    Args:
        name: Path name (non-empty).
        anchors: At least three ``[x, y]`` points.
        closed: Whether the subpath is closed.

    Raises:
        MaskPathError: If the name or anchors are invalid.
    """
    clean_name = validate_path_name(name)
    clean_anchors = validate_anchors(anchors)
    args = {"name": clean_name, "anchors": clean_anchors, "closed": bool(closed)}
    return _CREATE_PATH_JS.replace("__ARGS_JSON__", json.dumps(args))


def build_read_path_js(name: str) -> str:
    """Build UXP JS that reads back a named path."""
    return _READ_PATH_JS.replace("__NAME_JSON__", json.dumps(validate_path_name(name)))


# ---------------------------------------------------------------------------
# Validation and parsing helpers
# ---------------------------------------------------------------------------


def validate_path_name(name: str) -> str:
    """Return a non-empty string path name, or raise :class:`MaskPathError`."""
    if not isinstance(name, str) or not name.strip():
        raise MaskPathError("path name must be a non-empty string")
    return name


def validate_anchors(anchors: Sequence[Sequence[float]]) -> List[List[float]]:
    """Validate and normalise ``[x, y]`` anchor points.

    At least three anchors are required to form a closed vector subpath — this
    is the minimum closed loop promised by the tool contract.
    """
    if not isinstance(anchors, (list, tuple)) or len(anchors) < 3:
        raise MaskPathError("anchors must contain at least three [x, y] points")
    cleaned: List[List[float]] = []
    for point in anchors:
        if not isinstance(point, (list, tuple)) or len(point) != 2:
            raise MaskPathError("each anchor must be an [x, y] pair")
        try:
            x, y = float(point[0]), float(point[1])
        except (TypeError, ValueError) as exc:
            raise MaskPathError("anchor coordinates must be numbers") from exc
        cleaned.append([x, y])
    return cleaned


def parse_result(raw: Any, *, context: str = "host result") -> Dict[str, Any]:
    """Parse a UXP ``evalJs`` payload into a plain dict.

    Accepts either a JSON string or an already-decoded mapping.  A structured
    ``error`` from the host is converted into :class:`MaskPathError` so callers
    never mistake a host failure for a successful read.
    """
    payload: Any = raw
    if isinstance(payload, (str, bytes, bytearray)):
        try:
            payload = json.loads(payload)
        except (TypeError, ValueError) as exc:
            raise MaskPathError(f"{context} was not valid JSON: {raw!r}") from exc
    if not isinstance(payload, Mapping):
        raise MaskPathError(f"{context} must be an object, got {type(raw).__name__}")
    error = payload.get("error")
    if error:
        raise MaskPathError(f"{context}: {error}")
    return dict(payload)


# ---------------------------------------------------------------------------
# Host-read helpers (I/O is delegated to the supplied facade session)
# ---------------------------------------------------------------------------


def active_document_error(app: Any) -> Optional[str]:
    """Return a clear error string when no active document is available."""
    try:
        if app.activeDocument is None:
            return "No active document"
    except Exception as exc:  # noqa: BLE001 - host transport errors vary
        return f"Could not read the active document: {exc}"
    return None


def active_layer_error(app: Any) -> Optional[str]:
    """Return a clear error string when no active layer is available."""
    try:
        if app.activeLayer is None:
            return "No active layer"
    except Exception as exc:  # noqa: BLE001 - host transport errors vary
        return f"Could not read the active layer: {exc}"
    return None


def read_mask_state(app: Any) -> Dict[str, Any]:
    """Read the active layer's mask state via the host UXP bridge."""
    return parse_result(app.eval_js(build_read_mask_js()), context="mask state")


def read_mask_summary(app: Any) -> Dict[str, Any]:
    """Read mask bounds plus a reviewable weighted histogram summary."""
    payload = parse_result(app.eval_js(build_read_mask_summary_js()), context="mask summary")
    return summarize_samples(payload.get("samples") or [], payload.get("bounds"))


def summarize_samples(samples: Sequence[Any], bounds: Optional[Mapping[str, Any]] = None) -> Dict[str, Any]:
    """Compute gray-level statistics from a mask histogram.

    A Photoshop histogram is a 256-bin array where the **bin index** is the
    gray level and the **bin count** is the number of pixels at that level.
    The mean is therefore weighted by counts and ``coverage`` is the fraction
    of pixels in non-zero bins.  Counts are never clamped to 255 (that would
    silently corrupt the statistics); negative counts are treated as zero.
    """
    bins: List[Tuple[int, int]] = []
    for index, sample in enumerate(samples or []):
        try:
            count = int(sample)
        except (TypeError, ValueError):
            continue
        bins.append((index, max(0, count)))
    total = sum(count for _, count in bins)
    summary: Dict[str, Any] = {
        "bounds": dict(bounds) if isinstance(bounds, Mapping) else None,
        "sample_count": len(bins),
        "total_pixels": total,
        "min_gray": None,
        "max_gray": None,
        "mean_gray": None,
        "coverage": None,
    }
    if total <= 0:
        return summary
    occupied = [(index, count) for index, count in bins if count > 0]
    summary["min_gray"] = min(index for index, _ in occupied)
    summary["max_gray"] = max(index for index, _ in occupied)
    summary["mean_gray"] = round(float(sum(index * count for index, count in bins)) / total, 2)
    summary["coverage"] = round(float(sum(count for index, count in bins if index > 0)) / total, 4)
    return summary
