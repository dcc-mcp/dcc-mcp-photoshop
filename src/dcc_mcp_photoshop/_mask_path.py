"""Pure-Python contracts for layer-mask and vector-path tool scripts.

This module performs no host I/O.  It builds the ``batchPlay`` ActionDescriptors
and UXP JavaScript that skill scripts send through the adobepy facade, and it
parses the structured payloads those scripts read back.  Keeping the contract
here lets the offline suite pin request shapes, error handling, and the pixel
summary math without a running Photoshop host.

Native end-to-end acceptance requires a deployed, authenticated broker and a
loaded UXP bridge and is a separate gate.  This module never fabricates native
results: it only shapes requests and interprets host payloads.
"""

from __future__ import annotations

import json
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

# Canonical mask source names exposed by ``create_layer_mask``.  The mapping
# translates them to Photoshop ActionManager ``maskMode`` values.
MASK_TYPES: Tuple[str, ...] = ("reveal-all", "hide-all", "selection", "grayscale")

_MASK_MODE = {
    "reveal-all": "revealAll",
    "hide-all": "hideAll",
    "selection": "revealSelection",
    "grayscale": "grayscale",
}


class MaskPathError(ValueError):
    """Raised when an argument is invalid or a host payload is unusable."""


# ---------------------------------------------------------------------------
# Layer-mask ActionDescriptors (mutations go through ``batchPlay``)
# ---------------------------------------------------------------------------


def make_mask_descriptor(mask_type: str) -> Dict[str, Any]:
    """Build the ``batchPlay`` descriptor that adds a layer mask.

    Args:
        mask_type: One of :data:`MASK_TYPES`.

    Returns:
        An ActionDescriptor dict for the ``make`` channel/mask operation.

    Raises:
        MaskPathError: If ``mask_type`` is not supported.
    """
    if mask_type not in MASK_TYPES:
        raise MaskPathError(f"invalid mask type: {mask_type!r}")
    return {
        "_obj": "make",
        "_target": [{"_ref": "channel"}],
        "using": {"_enum": "channel", "_value": "mask"},
        "newMode": {"_enum": "maskMode", "_value": _MASK_MODE[mask_type]},
    }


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

_READ_MASK_JS = """(function () {
  try {
    var ps = require("photoshop");
    var doc = ps.app.activeDocument;
    if (!doc) { return { error: "no-active-document" }; }
    var layer = doc.activeLayer;
    if (!layer) { return { error: "no-active-layer" }; }
    var mt = layer.maskType;
    var hasMask = mt !== undefined && mt !== null && String(mt) !== "0";
    var visible = layer.maskVisible;
    return {
      layerId: layer.id,
      layerName: layer.name,
      hasMask: !!hasMask,
      maskType: hasMask ? String(mt) : null,
      maskEnabled: visible === undefined ? null : !!visible
    };
  } catch (e) {
    return { error: "host-exception", message: String(e && e.message ? e.message : e) };
  }
})()"""

_READ_MASK_SUMMARY_JS = """(function () {
  try {
    var ps = require("photoshop");
    var doc = ps.app.activeDocument;
    if (!doc) { return { error: "no-active-document" }; }
    var layer = doc.activeLayer;
    if (!layer) { return { error: "no-active-layer" }; }
    var mt = layer.maskType;
    if (mt === undefined || mt === null || String(mt) === "0") {
      return { error: "no-layer-mask" };
    }
    var bounds = null;
    if (layer.bounds) {
      var b = layer.bounds;
      bounds = { top: b[0], left: b[1], bottom: b[2], right: b[3] };
    }
    var samples = [];
    var channels = doc.channels || [];
    for (var i = 0; i < channels.length; i++) {
      var ch = channels[i];
      if (ch.kind === "mask" && typeof ch.getHistogram === "function") {
        var hist = ch.getHistogram();
        if (hist && hist.length) { samples = Array.prototype.slice.call(hist); }
        break;
      }
    }
    return { bounds: bounds, samples: samples, source: samples.length ? "histogram" : "unavailable" };
  } catch (e) {
    return { error: "host-exception", message: String(e && e.message ? e.message : e) };
  }
})()"""

_CREATE_PATH_JS = """(function () {
  var args = __ARGS_JSON__;
  try {
    var ps = require("photoshop");
    var doc = ps.app.activeDocument;
    if (!doc) { return { error: "no-active-document" }; }
    if (!doc.pathItems || typeof doc.pathItems.add !== "function") {
      return { error: "path-api-unavailable" };
    }
    var pts = args.anchors.map(function (p) {
      return { anchor: [p[0], p[1]], leftDirection: [p[0], p[1]],
               rightDirection: [p[0], p[1]], kind: "smooth" };
    });
    var subpath = { operation: "shape", closed: args.closed, entireSubPath: pts };
    var path = doc.pathItems.add(args.name, [subpath]);
    return {
      created: true,
      name: path.name,
      anchorCount: pts.length,
      closed: args.closed
    };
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
        var count = 0;
        try {
          var subpaths = item.subPaths || [];
          for (var s = 0; s < subpaths.length; s++) {
            count += (subpaths[s].pathPoints || []).length;
          }
        } catch (e) { count = 0; }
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
    """Return UXP JS that reads mask bounds and a coarse pixel histogram."""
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
    """Read mask bounds plus a reviewable pixel summary from the host."""
    payload = parse_result(app.eval_js(build_read_mask_summary_js()), context="mask summary")
    return summarize_samples(payload.get("samples") or [], payload.get("bounds"))


def summarize_samples(samples: Sequence[Any], bounds: Optional[Mapping[str, Any]] = None) -> Dict[str, Any]:
    """Compute a reviewable pixel summary from a mask histogram.

    ``samples`` are gray-level counts/bins from the mask histogram; values are
    clamped to ``[0, 255]``.  ``coverage`` is the fraction of non-zero samples,
    a cheap "how much is revealed" signal that is stable across hosts.
    """
    values: List[int] = []
    for sample in samples or []:
        try:
            value = int(sample)
        except (TypeError, ValueError):
            continue
        values.append(max(0, min(255, value)))
    summary: Dict[str, Any] = {
        "bounds": dict(bounds) if isinstance(bounds, Mapping) else None,
        "sample_count": len(values),
        "min": None,
        "max": None,
        "mean": None,
        "coverage": None,
    }
    if not values:
        return summary
    summary["min"] = min(values)
    summary["max"] = max(values)
    summary["mean"] = round(float(sum(values)) / len(values), 2)
    summary["coverage"] = round(float(sum(1 for value in values if value > 0)) / len(values), 4)
    return summary
