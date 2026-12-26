"""Offline unit tests for typed adjustment tools and transform_layer.

These tests verify parameter validation, target-layer guards (missing, text,
smart object, group, locked), ActionDescriptor shapes, single-step undo batch
calls, and honest tri-state read-back verification without a live Photoshop
host. Native end-to-end verification on a real PSD fixture is a separate gate.
"""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any, Dict, List, Optional
from unittest.mock import Mock

import pytest

from dcc_mcp_photoshop import _adjustments as adj

_SKILLS_ROOT = Path(__file__).parent.parent / "src" / "dcc_mcp_photoshop" / "skills"
_ADJ_SCRIPTS = _SKILLS_ROOT / "photoshop-adjustment" / "scripts"
_LAYER_SCRIPTS = _SKILLS_ROOT / "photoshop-layers" / "scripts"


def _load(directory: Path, filename: str) -> ModuleType:
    path = directory / filename
    spec = importlib.util.spec_from_file_location(f"skill_adj_{path.stem}", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _make_layer(
    name: str = "Photo",
    *,
    layer_id: int = 12,
    kind: str = "pixel",
    visible: bool = True,
    opacity: float = 100.0,
    is_smart_object: bool = False,
    has_children: bool = False,
    layers: Optional[List[Any]] = None,
    payload: Optional[Dict[str, Any]] = None,
) -> SimpleNamespace:
    return SimpleNamespace(
        id=layer_id,
        name=name,
        kind=kind,
        visible=visible,
        opacity=opacity,
        is_smart_object=is_smart_object,
        has_children=has_children,
        layers=list(layers or []),
        _payload=dict(payload or {}),
    )


def _make_app(
    layers: Optional[List[Any]] = None,
    *,
    active_layer: Optional[Any] = None,
    has_document: bool = True,
    bounds_seq: Optional[List[Optional[Dict[str, Any]]]] = None,
    locking_payload: Optional[Dict[str, bool]] = None,
    color_seq: Optional[List[List[List[float]]]] = None,
) -> Mock:
    app = Mock()
    layer_list = list(layers if layers is not None else [_make_layer()])
    app.activeDocument = SimpleNamespace(layers=layer_list) if has_document else None
    app.activeLayer = active_layer if active_layer is not None else (layer_list[0] if layer_list else None)

    bounds_iter = iter(bounds_seq or [])
    colors_iter = iter(color_seq or [])

    def _batch_play(descriptors, options=None, modal=True, command_name=None):
        first = descriptors[0] if descriptors else {}
        if first.get("_obj") == "get":
            target = first.get("_target", [])
            prop = target[0].get("_property") if target else None
            if prop == "bounds":
                try:
                    b = next(bounds_iter)
                except StopIteration:
                    return []
                return [{"bounds": b}] if b is not None else []
            if prop == "layerLocking":
                return [{"layerLocking": dict(locking_payload)}] if locking_payload else []
        return [{"ok": True}]

    def _eval_js(source):
        try:
            colors = next(colors_iter)
        except StopIteration:
            return json.dumps({"error": "color-samplers-unavailable"})
        return json.dumps({"colors": colors})

    app.batch_play.side_effect = _batch_play
    app.eval_js.side_effect = _eval_js
    return app


def _mutation_calls(app: Mock) -> List[List[Dict[str, Any]]]:
    calls = []
    for call in app.batch_play.call_args_list:
        descriptors = call.args[0]
        if descriptors and descriptors[0].get("_obj") != "get":
            calls.append(descriptors)
    return calls


# ---------------------------------------------------------------------------
# Pure validation tests
# ---------------------------------------------------------------------------


class TestValidation:
    @pytest.mark.parametrize(
        ("brightness", "contrast", "use_legacy"),
        [
            (-151, 0, False),
            (151, 0, False),
            (0, -51, False),
            (0, 101, False),
            (float("nan"), 0, False),
            (0, float("inf"), False),
            (True, 0, False),
            (0, False, False),
            ("10", 0, False),
            (0, 0, "yes"),
        ],
    )
    def test_brightness_contrast_rejects_invalid(self, brightness, contrast, use_legacy):
        with pytest.raises(adj.AdjustmentError) as exc_info:
            adj.validate_brightness_contrast(brightness, contrast, use_legacy)
        assert exc_info.value.error_code == adj.ERR_INVALID_PARAMETER

    @pytest.mark.parametrize(
        ("hue", "saturation", "lightness", "colorize"),
        [
            (-181, 0, 0, False),
            (181, 0, 0, False),
            (-1, 0, 0, True),
            (361, 0, 0, True),
            (0, -101, 0, False),
            (0, 101, 0, False),
            (0, 0, -101, False),
            (0, 0, 101, False),
            (float("nan"), 0, 0, False),
            (True, 0, 0, False),
            (0, 0, 0, 1),
        ],
    )
    def test_hue_saturation_rejects_invalid(self, hue, saturation, lightness, colorize):
        with pytest.raises(adj.AdjustmentError) as exc_info:
            adj.validate_hue_saturation(hue, saturation, lightness, colorize)
        assert exc_info.value.error_code == adj.ERR_INVALID_PARAMETER

    def test_hue_saturation_colorize_accepts_full_circle(self):
        h, s, l_val, col = adj.validate_hue_saturation(240, 35, -10, True)
        assert (h, s, l_val, col) == (240.0, 35.0, -10.0, True)

    @pytest.mark.parametrize(
        "kwargs",
        [
            {"scale_x": 0},
            {"scale_y": -50},
            {"angle": 361},
            {"angle": -361},
            {"dx": float("inf")},
            {"dy": True},
            {"anchor": "invalid_corner"},
            {"interpolation": "lanczos"},
        ],
    )
    def test_transform_rejects_invalid(self, kwargs):
        with pytest.raises(adj.AdjustmentError) as exc_info:
            adj.validate_transform(**kwargs)
        assert exc_info.value.error_code == adj.ERR_INVALID_PARAMETER

    def test_transform_rejects_identity_noop(self):
        with pytest.raises(adj.AdjustmentError) as exc_info:
            adj.validate_transform()
        assert exc_info.value.error_code == adj.ERR_NO_OP_TRANSFORM


# ---------------------------------------------------------------------------
# Descriptor contract tests
# ---------------------------------------------------------------------------


class TestDescriptors:
    def test_brightness_contrast_descriptor(self):
        desc = adj.build_brightness_contrast_descriptor(25.0, -10.0, use_legacy=True)
        assert desc == {
            "_obj": "brightnessEvent",
            "brightness": 25.0,
            "center": -10.0,
            "useLegacy": True,
        }

    def test_hue_saturation_descriptor(self):
        desc = adj.build_hue_saturation_descriptor(15.0, 20.0, -5.0, colorize=False)
        assert desc["_obj"] == "hueSaturation"
        assert desc["colorize"] is False
        assert desc["presetKind"]["_value"] == "presetKindCustom"
        assert desc["adjustment"] == [
            {"_obj": "hueSatAdjustmentV2", "hue": 15.0, "saturation": 20.0, "lightness": -5.0}
        ]

    def test_auto_levels_and_invert_descriptors(self):
        assert adj.build_auto_levels_descriptor() == {"_obj": "levels", "auto": True}
        assert adj.build_invert_descriptor() == {"_obj": "invert"}

    def test_transform_descriptor_omits_identity_components(self):
        params = adj.validate_transform(
            dx=40.0, dy=-15.0, scale_x=150.0, angle=30.0, anchor="top_left", interpolation="nearest"
        )
        desc = adj.build_transform_descriptor(params)
        assert desc["_obj"] == "transform"
        assert desc["freeTransformCenterState"]["_value"] == "QCSCorner0"
        assert desc["interfaceIconFrameDimmed"]["_value"] == "nearestNeighbor"
        assert desc["offset"] == {
            "_obj": "offset",
            "horizontal": {"_unit": "pixelsUnit", "_value": 40.0},
            "vertical": {"_unit": "pixelsUnit", "_value": -15.0},
        }
        assert desc["width"] == {"_unit": "percentUnit", "_value": 150.0}
        assert "height" not in desc
        assert desc["angle"] == {"_unit": "angleUnit", "_value": 30.0}


# ---------------------------------------------------------------------------
# Adjustment skills — guards, execution, and read-back verification
# ---------------------------------------------------------------------------


class TestAdjustmentSkillScripts:
    def test_brightness_contrast_verified_changed(self, monkeypatch):
        mod = _load(_ADJ_SCRIPTS, "adjust_brightness_contrast.py")
        bounds = {"left": 0, "top": 0, "right": 100, "bottom": 100}
        before = [[100, 100, 100]] * 9
        after = [[140, 140, 140]] * 9
        app = _make_app(bounds_seq=[bounds, bounds], color_seq=[before, after])
        monkeypatch.setattr(mod, "Photoshop", lambda: app)

        result = mod.adjust_brightness_contrast(brightness=40, contrast=10, layer_name="Photo")

        assert result["success"] is True
        ctx = result["context"]
        assert ctx["layer_name"] == "Photo"
        assert ctx["undoable"] is True
        assert ctx["verification"]["status"] == "verified_changed"
        assert ctx["verification"]["changed"] is True
        assert ctx["verification"]["max_delta"] == 40.0
        assert ctx["verification"]["layer_present"] is True

        mutations = _mutation_calls(app)
        assert len(mutations) == 1
        assert mutations[0][0] == {"_obj": "select", "_target": [{"_ref": "layer", "_id": 12}], "makeVisible": False}
        assert mutations[0][1]["_obj"] == "brightnessEvent"

    def test_hue_saturation_metadata_only_when_sampler_unavailable(self, monkeypatch):
        mod = _load(_ADJ_SCRIPTS, "adjust_hue_saturation.py")
        app = _make_app(bounds_seq=[{"left": 0, "top": 0, "right": 50, "bottom": 50}])
        monkeypatch.setattr(mod, "Photoshop", lambda: app)

        result = mod.adjust_hue_saturation(hue=30, saturation=25, lightness=-5)

        assert result["success"] is True
        assert result["context"]["verification"]["status"] == "metadata_only"
        assert result["context"]["verification"]["changed"] is None

    def test_auto_levels_verified_unchanged(self, monkeypatch):
        mod = _load(_ADJ_SCRIPTS, "auto_levels.py")
        bounds = {"left": 0, "top": 0, "right": 100, "bottom": 100}
        same = [[128, 128, 128]] * 9
        app = _make_app(bounds_seq=[bounds, bounds], color_seq=[same, same])
        monkeypatch.setattr(mod, "Photoshop", lambda: app)

        result = mod.auto_levels(layer_name="Photo")

        assert result["success"] is True
        assert result["context"]["verification"]["status"] == "verified_unchanged"
        assert result["context"]["verification"]["changed"] is False
        assert result["context"]["verification"]["max_delta"] == 0.0

    def test_invert_skip_verify(self, monkeypatch):
        mod = _load(_ADJ_SCRIPTS, "invert.py")
        app = _make_app()
        monkeypatch.setattr(mod, "Photoshop", lambda: app)

        result = mod.invert(layer_name="Photo", verify=False)

        assert result["success"] is True
        assert "verification" not in result["context"]
        mutations = _mutation_calls(app)
        assert len(mutations) == 1
        assert mutations[0][1] == {"_obj": "invert"}

    @pytest.mark.parametrize(
        ("script", "kwargs"),
        [
            ("adjust_brightness_contrast.py", {"brightness": 999}),
            ("adjust_hue_saturation.py", {"saturation": -200}),
        ],
    )
    def test_invalid_params_fail_before_host_call(self, monkeypatch, script, kwargs):
        mod = _load(_ADJ_SCRIPTS, script)
        app = _make_app()
        monkeypatch.setattr(mod, "Photoshop", lambda: app)

        result = mod.main(**kwargs)

        assert result["success"] is False
        assert result["context"]["error_code"] == adj.ERR_INVALID_PARAMETER
        app.batch_play.assert_not_called()

    def test_rejects_no_active_document(self, monkeypatch):
        mod = _load(_ADJ_SCRIPTS, "invert.py")
        app = _make_app(has_document=False)
        monkeypatch.setattr(mod, "Photoshop", lambda: app)

        result = mod.invert()

        assert result["success"] is False
        assert result["context"]["error_code"] == adj.ERR_NO_DOCUMENT
        app.batch_play.assert_not_called()

    def test_rejects_missing_layer(self, monkeypatch):
        mod = _load(_ADJ_SCRIPTS, "auto_levels.py")
        app = _make_app()
        monkeypatch.setattr(mod, "Photoshop", lambda: app)

        result = mod.auto_levels(layer_name="Missing")

        assert result["success"] is False
        assert result["context"]["error_code"] == adj.ERR_LAYER_NOT_FOUND
        assert result["context"]["layer_name"] == "Missing"
        assert _mutation_calls(app) == []

    @pytest.mark.parametrize(
        "layer",
        [
            _make_layer("Title", kind="text"),
            _make_layer("Logo", kind="smartobject", is_smart_object=True),
            _make_layer("Vector", kind="shape"),
            _make_layer("Folder", kind="group", has_children=True),
        ],
    )
    def test_rejects_non_pixel_layer_without_rasterizing(self, monkeypatch, layer):
        mod = _load(_ADJ_SCRIPTS, "adjust_brightness_contrast.py")
        app = _make_app(layers=[layer])
        monkeypatch.setattr(mod, "Photoshop", lambda: app)

        result = mod.adjust_brightness_contrast(brightness=10, layer_name=layer.name)

        assert result["success"] is False
        assert result["context"]["error_code"] == adj.ERR_UNSUPPORTED_LAYER_KIND
        assert _mutation_calls(app) == []

    @pytest.mark.parametrize(
        ("payload", "locking_payload"),
        [
            ({"locked": True}, None),
            ({"allLocked": True}, None),
            ({"pixelsLocked": True}, None),
            ({}, {"protectPixels": True}),
            ({}, {"protectAll": True}),
        ],
    )
    def test_rejects_locked_layer(self, monkeypatch, payload, locking_payload):
        mod = _load(_ADJ_SCRIPTS, "invert.py")
        layer = _make_layer("Locked", payload=payload)
        app = _make_app(layers=[layer], locking_payload=locking_payload)
        monkeypatch.setattr(mod, "Photoshop", lambda: app)

        result = mod.invert(layer_name="Locked")

        assert result["success"] is False
        assert result["context"]["error_code"] == adj.ERR_LAYER_LOCKED
        assert _mutation_calls(app) == []


# ---------------------------------------------------------------------------
# transform_layer skill — guards, unit-dict bounds read-back, undo batch
# ---------------------------------------------------------------------------


class TestTransformLayerSkill:
    def test_transform_layer_verifies_unit_dict_bounds_change(self, monkeypatch):
        mod = _load(_LAYER_SCRIPTS, "transform_layer.py")
        before = {
            "left": {"_unit": "pixelsUnit", "_value": 100},
            "top": {"_unit": "pixelsUnit", "_value": 100},
            "right": {"_unit": "pixelsUnit", "_value": 300},
            "bottom": {"_unit": "pixelsUnit", "_value": 300},
        }
        after = {
            "left": {"_unit": "pixelsUnit", "_value": 150},
            "top": {"_unit": "pixelsUnit", "_value": 120},
            "right": {"_unit": "pixelsUnit", "_value": 350},
            "bottom": {"_unit": "pixelsUnit", "_value": 320},
        }
        app = _make_app(bounds_seq=[before, after])
        monkeypatch.setattr(mod, "Photoshop", lambda: app)

        result = mod.transform_layer(name="Photo", dx=50, dy=20)

        assert result["success"] is True
        ctx = result["context"]
        assert ctx["undoable"] is True
        assert ctx["bounds_before"] == {"left": 100.0, "top": 100.0, "right": 300.0, "bottom": 300.0}
        assert ctx["bounds_after"] == {"left": 150.0, "top": 120.0, "right": 350.0, "bottom": 320.0}
        assert ctx["verification"] == {"status": "verified_changed", "bounds_changed": True}
        mutations = _mutation_calls(app)
        assert len(mutations) == 1
        assert mutations[0][0]["_obj"] == "select"
        assert mutations[0][1]["_obj"] == "transform"

    def test_transform_layer_allows_text_layer(self, monkeypatch):
        mod = _load(_LAYER_SCRIPTS, "transform_layer.py")
        text_layer = _make_layer("Title", layer_id=200, kind="text")
        app = _make_app(layers=[text_layer])
        monkeypatch.setattr(mod, "Photoshop", lambda: app)

        result = mod.transform_layer(name="Title", scale_x=120, scale_y=120, angle=15)

        assert result["success"] is True
        assert result["context"]["verification"]["status"] == "metadata_only"
        assert result["context"]["verification"]["bounds_changed"] is None

    def test_transform_layer_rejects_position_locked_layer(self, monkeypatch):
        mod = _load(_LAYER_SCRIPTS, "transform_layer.py")
        layer = _make_layer("Pinned", layer_id=300)
        app = _make_app(layers=[layer], locking_payload={"protectPosition": True})
        monkeypatch.setattr(mod, "Photoshop", lambda: app)

        result = mod.transform_layer(name="Pinned", dx=10)

        assert result["success"] is False
        assert result["context"]["error_code"] == adj.ERR_LAYER_LOCKED
        assert _mutation_calls(app) == []

    def test_transform_layer_rejects_identity_noop(self, monkeypatch):
        mod = _load(_LAYER_SCRIPTS, "transform_layer.py")
        app = _make_app()
        monkeypatch.setattr(mod, "Photoshop", lambda: app)

        result = mod.transform_layer(name="Photo")

        assert result["success"] is False
        assert result["context"]["error_code"] == adj.ERR_NO_OP_TRANSFORM
        app.batch_play.assert_not_called()

    def test_transform_layer_rejects_empty_name(self, monkeypatch):
        mod = _load(_LAYER_SCRIPTS, "transform_layer.py")
        app = _make_app()
        monkeypatch.setattr(mod, "Photoshop", lambda: app)

        result = mod.transform_layer(name="   ", dx=10)

        assert result["success"] is False
        assert result["context"]["error_code"] == adj.ERR_INVALID_PARAMETER
        assert _mutation_calls(app) == []


# ---------------------------------------------------------------------------
# Review regression tests — read-back resilience, adobepy diagnostics, dedup
# ---------------------------------------------------------------------------


class TestReviewRegressions:
    def test_after_layer_readback_error_preserves_success_and_unknown_presence(self, monkeypatch):
        from adobe.dcc_mcp import BrokerConnectionError

        mod = _load(_ADJ_SCRIPTS, "invert.py")
        bounds = {"left": 0, "top": 0, "right": 100, "bottom": 100}
        layer = _make_layer("Photo", layer_id=12)

        class _FlakyDoc:
            def __init__(self):
                self._reads = 0

            @property
            def layers(self):
                self._reads += 1
                if self._reads > 1:
                    raise BrokerConnectionError("broker dropped after commit")
                return [layer]

        app = _make_app(layers=[layer], bounds_seq=[bounds, bounds])
        app.activeDocument = _FlakyDoc()
        app.activeLayer = layer
        monkeypatch.setattr(mod, "Photoshop", lambda: app)

        result = mod.invert(layer_name="Photo", verify=True)

        assert result["success"] is True
        ctx = result["context"]
        assert ctx["after_layer"] is None
        assert ctx["verification"]["layer_present"] is None
        assert len(_mutation_calls(app)) == 1

    def test_duplicate_layer_names_readback_matches_active_layer_id(self, monkeypatch):
        mod = _load(_ADJ_SCRIPTS, "adjust_brightness_contrast.py")
        first = _make_layer("Photo", layer_id=10, opacity=30.0)
        active = _make_layer("Photo", layer_id=20, opacity=85.0)
        bounds = {"left": 0, "top": 0, "right": 100, "bottom": 100}
        app = _make_app(layers=[first, active], active_layer=active, bounds_seq=[bounds, bounds])
        monkeypatch.setattr(mod, "Photoshop", lambda: app)

        result = mod.adjust_brightness_contrast(brightness=15, contrast=5, layer_name=None, verify=True)

        assert result["success"] is True
        ctx = result["context"]
        assert ctx["layer_id"] == 20
        assert ctx["after_layer"]["id"] == 20
        assert ctx["after_layer"]["opacity"] == 85.0
        assert ctx["verification"]["layer_present"] is True

    def test_duplicate_layer_names_missing_id_does_not_fallback_to_other_layer(self):
        other = _make_layer("Photo", layer_id=10)
        app = _make_app(layers=[other])
        assert adj._find_layer_by_id_or_name(app, "Photo", layer_id=20) is None
        assert adj._find_layer_by_id_or_name(app, "Photo", layer_id=None) is other

    @pytest.mark.parametrize(
        ("directory", "script", "kwargs"),
        [
            (_ADJ_SCRIPTS, "adjust_brightness_contrast.py", {"brightness": 10}),
            (_ADJ_SCRIPTS, "adjust_hue_saturation.py", {"hue": 15}),
            (_ADJ_SCRIPTS, "auto_levels.py", {}),
            (_ADJ_SCRIPTS, "invert.py", {}),
            (_LAYER_SCRIPTS, "transform_layer.py", {"name": "Photo", "dx": 10}),
        ],
    )
    def test_resolve_target_layer_adobepy_error_preserves_diagnostics(self, monkeypatch, directory, script, kwargs):
        from adobe.dcc_mcp import BrokerConnectionError

        mod = _load(directory, script)
        app = _make_app()
        monkeypatch.setattr(mod, "Photoshop", lambda: app)

        def _raise(*args, **kwargs):
            raise BrokerConnectionError("cannot reach host broker")

        monkeypatch.setattr(adj, "resolve_target_layer", _raise)

        result = mod.main(**kwargs)

        assert result["success"] is False
        ctx = result["context"]
        assert ctx["adobepy"]["error_type"] == "BrokerConnectionError"
        assert ctx["adobepy"]["retryable"] is True
        assert "error_code" in ctx["adobepy"]
        assert ctx.get("possible_solutions")

    def test_sample_bounds_colors_clamps_to_document_size(self):
        bounds = {"left": -50.0, "top": -20.0, "right": 150.0, "bottom": 120.0}
        app = _make_app(color_seq=[[[10, 20, 30]] * 9])
        app.activeDocument.width = 100
        app.activeDocument.height = 80

        sampled = adj._sample_bounds_colors(app, bounds)

        assert sampled is not None
        points, _ = sampled
        assert all(0.0 <= x <= 99.0 and 0.0 <= y <= 79.0 for x, y in points)
