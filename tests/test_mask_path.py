"""Offline regression tests for the layer-mask and vector-path tool contracts.

These tests pin the ActionDescriptor / UXP JavaScript shapes and the pure result
parsing used by the ``photoshop-mask`` and ``photoshop-path`` skills, plus the
public tool functions against a fake adobepy session.  Native end-to-end
acceptance on a real host is a separate gate and is not fabricated here.
"""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
from types import ModuleType
from unittest.mock import Mock

import pytest

from dcc_mcp_photoshop import _mask_path as contract

_SKILLS_ROOT = Path(__file__).parents[1] / "src" / "dcc_mcp_photoshop" / "skills"
_MASK_SCRIPTS = _SKILLS_ROOT / "photoshop-mask" / "scripts"
_PATH_SCRIPTS = _SKILLS_ROOT / "photoshop-path" / "scripts"


def _load_script(scripts_dir: Path, name: str) -> ModuleType:
    path = scripts_dir / name
    spec = importlib.util.spec_from_file_location(f"maskpath_{path.stem}", path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader
    spec.loader.exec_module(module)
    return module


# ---------------------------------------------------------------------------
# Contract module
# ---------------------------------------------------------------------------


class TestMaskDescriptors:
    @pytest.mark.parametrize(
        ("mask_type", "mode"),
        [
            ("reveal-all", "revealAll"),
            ("hide-all", "hideAll"),
            ("selection", "revealSelection"),
        ],
    )
    def test_make_descriptor_uses_recorded_user_mask_action(self, mask_type, mode):
        descriptor = contract.make_mask_descriptor(mask_type)
        assert descriptor["_obj"] == "make"
        assert descriptor["new"] == {"_class": "channel"}
        assert descriptor["at"] == {"_ref": "channel", "_enum": "channel", "_value": "mask"}
        assert descriptor["using"] == {"_enum": "userMaskEnabled", "_value": mode}
        assert "_target" not in descriptor
        assert "newMode" not in descriptor

    def test_unknown_mask_type_rejected(self):
        with pytest.raises(contract.MaskPathError):
            contract.make_mask_descriptor("magic")

    def test_grayscale_uses_flat_fill_descriptor_sequence(self):
        descriptors = contract.build_mask_descriptors("grayscale", fill=160)
        assert len(descriptors) == 2
        assert descriptors[0] == contract.make_mask_descriptor("reveal-all")
        fill = descriptors[1]
        assert fill["_obj"] == "fill"
        assert fill["at"] == {"_ref": "channel", "_enum": "channel", "_value": "mask"}
        assert fill["color"] == {"_obj": "RGBColor", "red": 160, "green": 160, "blue": 160}

    @pytest.mark.parametrize("bad", [-1, 256, "x"])
    def test_grayscale_fill_out_of_range_rejected(self, bad):
        with pytest.raises(contract.MaskPathError):
            contract.build_mask_descriptors("grayscale", fill=bad)

    def test_toggle_descriptor(self):
        descriptor = contract.set_mask_enabled_descriptor(False)
        assert descriptor["_obj"] == "set"
        assert descriptor["to"] == {"_obj": "channel", "enabled": False}

    def test_delete_descriptor(self):
        descriptor = contract.delete_mask_descriptor()
        assert descriptor["_obj"] == "delete"
        assert descriptor["_target"][0]["_value"] == "mask"


class TestPathJsBuilders:
    def test_create_path_js_embeds_validated_args(self):
        js = contract.build_create_path_js("Outline", [[0, 0], [5, 0], [5, 5]], closed=False)
        assert "__ARGS_JSON__" not in js
        args = json.loads(js.split("var args = ")[1].split(";")[0])
        assert args == {"name": "Outline", "anchors": [[0.0, 0.0], [5.0, 0.0], [5.0, 5.0]], "closed": False}

    def test_read_path_js_embeds_name(self):
        js = contract.build_read_path_js('Cut "out"')
        assert "__NAME_JSON__" not in js
        assert json.dumps('Cut "out"') in js

    def test_create_path_js_uses_documented_enums_and_modal_scope(self):
        js = contract.build_create_path_js("Outline", [[0, 0], [5, 0], [5, 5]])
        assert "PointKind.SMOOTHPOINT" in js
        assert "ShapeOperation.SHAPEADD" in js
        assert "executeAsModal" in js
        assert 'kind: "smooth"' not in js
        assert 'operation: "shape"' not in js

    def test_read_path_js_uses_subpathitems_and_never_fakes_zero(self):
        js = contract.build_read_path_js("Outline")
        assert "subPathItems" in js
        assert "subPaths" not in js
        assert "path-points-unavailable" in js
        assert "anchor-count-unavailable" in js

    def test_mask_readers_use_actionmanager_and_active_layers(self):
        for js in (contract.build_read_mask_js(), contract.build_read_mask_summary_js()):
            assert "activeLayers" in js
            assert "activeLayer" not in js.replace("activeLayers", "")
            assert "hasUserMask" in js
            assert "executeAsModal" in js
        summary_js = contract.build_read_mask_summary_js()
        assert 'kind === "mask"' not in summary_js
        assert '_value: "mask"' in summary_js
        assert '_property: "histogram"' in summary_js
        assert "maskChannel" not in summary_js
        assert "getHistogram" not in summary_js
        assert "b.top" in summary_js and "b.left" in summary_js
        assert "b[0]" not in summary_js

    @pytest.mark.parametrize("bad", ["", "   ", None, 123])
    def test_invalid_path_name_rejected(self, bad):
        with pytest.raises(contract.MaskPathError):
            contract.validate_path_name(bad)

    @pytest.mark.parametrize(
        "bad",
        [
            [],
            [[0, 0], [1, 1]],  # fewer than three anchors
            [[0, 0], [1, 1], [2]],  # not an [x, y] pair
            [[0, 0], [1, 1], ["x", 2]],  # non-numeric coordinate
        ],
    )
    def test_invalid_anchors_rejected(self, bad):
        with pytest.raises(contract.MaskPathError):
            contract.build_create_path_js("P", bad)


class TestParseResult:
    def test_accepts_json_string(self):
        assert contract.parse_result('{"hasMask": true}') == {"hasMask": True}

    def test_accepts_mapping(self):
        assert contract.parse_result({"exists": False}) == {"exists": False}

    def test_host_error_becomes_exception(self):
        with pytest.raises(contract.MaskPathError, match="no-active-document"):
            contract.parse_result({"error": "no-active-document"})

    def test_malformed_json_becomes_exception(self):
        with pytest.raises(contract.MaskPathError, match="not valid JSON"):
            contract.parse_result("not json")

    def test_non_object_becomes_exception(self):
        with pytest.raises(contract.MaskPathError, match="must be an object"):
            contract.parse_result([1, 2])


class TestSummarizeSamples:
    def test_empty_samples(self):
        summary = contract.summarize_samples([], None)
        assert summary["sample_count"] == 0
        assert summary["total_pixels"] == 0
        assert summary["mean_gray"] is None

    def test_histogram_bin_index_is_gray_and_count_is_weight(self):
        # bin 0 has 1 px, bin 4 has 3 px, bin 8 has 1 px.
        # total=5, mean=(0*1+4*3+8*1)/5=4.0, coverage=(3+1)/5=0.8.
        samples = [0] * 9
        samples[0], samples[4], samples[8] = 1, 3, 1
        summary = contract.summarize_samples(samples, {"top": 0})
        assert summary["bounds"] == {"top": 0}
        assert summary["total_pixels"] == 5
        assert summary["min_gray"] == 0
        assert summary["max_gray"] == 8
        assert summary["mean_gray"] == 4.0
        assert summary["coverage"] == 0.8

    def test_counts_are_not_clamped_to_255(self):
        # A bin can hold far more than 255 pixels; clamping would corrupt mean.
        summary = contract.summarize_samples([0, 1000, 0, 0, 0, 0, 0, 0, 0, 0])
        assert summary["total_pixels"] == 1000
        assert summary["mean_gray"] == 1.0
        assert summary["coverage"] == 1.0

    def test_all_zero_bins_is_empty_result(self):
        summary = contract.summarize_samples([0, 0, 0])
        assert summary["total_pixels"] == 0
        assert summary["mean_gray"] is None
        assert summary["coverage"] is None


# ---------------------------------------------------------------------------
# Fake host session
# ---------------------------------------------------------------------------


class _FakeApp:
    """Minimal adobepy facade double for tool-function tests."""

    def __init__(self, *, eval_results=None, bounds=None, selection=None, no_document=False, no_layer=False):
        self._eval_results = list(eval_results or [])
        self.activeDocument = None if no_document else object()
        self.activeLayer = None if no_layer else object()
        self._bounds = bounds
        if selection is None:
            selection = Mock(bounds={"top": 0, "left": 0, "bottom": 10, "right": 10})
        self.selection = selection
        self.batch_play = Mock(return_value=[{"ok": True}])
        self.eval_js = Mock(side_effect=self._next_eval)

    def _next_eval(self, source):
        if self._eval_results:
            return self._eval_results.pop(0)
        return json.dumps({"hasMask": True, "maskEnabled": True, "layerId": 1})


def _run(script, func, app, *args, **kwargs):
    """Call a tool's decorated function with ``Photoshop`` patched to ``app``."""
    module = _load_script(*script)
    original = module.Photoshop
    module.Photoshop = lambda: app
    try:
        return getattr(module, func)(*args, **kwargs)
    finally:
        module.Photoshop = original


MASK = (_MASK_SCRIPTS, "create_layer_mask.py")
GET_MASK = (_MASK_SCRIPTS, "get_layer_mask.py")
SUMMARY = (_MASK_SCRIPTS, "get_mask_summary.py")
TOGGLE = (_MASK_SCRIPTS, "set_mask_enabled.py")
DELETE = (_MASK_SCRIPTS, "delete_layer_mask.py")
CREATE_PATH = (_PATH_SCRIPTS, "create_path.py")
READ_PATH = (_PATH_SCRIPTS, "get_path.py")


# ---------------------------------------------------------------------------
# Mask tool functions
# ---------------------------------------------------------------------------


class TestCreateLayerMask:
    @pytest.mark.parametrize("mask_type", contract.MASK_TYPES)
    def test_success_reads_back_state(self, mask_type):
        app = _FakeApp()
        result = _run(MASK, "create_layer_mask", app, mask_type=mask_type)
        assert result["success"] is True
        assert result["context"]["mask_type"] == mask_type
        assert result["context"]["mask"]["hasMask"] is True
        descriptors = app.batch_play.call_args.args[0]
        expected = contract.build_mask_descriptors(mask_type)
        assert descriptors == expected

    def test_invalid_type_is_explicit_error(self):
        result = _run(MASK, "create_layer_mask", _FakeApp(), mask_type="magic")
        assert result["success"] is False

    def test_no_document_is_explicit_error(self):
        result = _run(MASK, "create_layer_mask", _FakeApp(no_document=True))
        assert result["success"] is False

    def test_no_layer_is_explicit_error(self):
        result = _run(MASK, "create_layer_mask", _FakeApp(no_layer=True))
        assert result["success"] is False

    def test_selection_mask_requires_active_selection(self):
        app = _FakeApp(selection=Mock(bounds=None))
        result = _run(MASK, "create_layer_mask", app, mask_type="selection")
        assert result["success"] is False
        assert "selection" in (result.get("error") or "").lower()
        app.batch_play.assert_not_called()


class TestReadMaskTools:
    def test_get_layer_mask_success(self):
        result = _run(GET_MASK, "get_layer_mask", _FakeApp())
        assert result["success"] is True
        assert result["context"]["hasMask"] is True

    def test_get_layer_mask_no_layer(self):
        result = _run(GET_MASK, "get_layer_mask", _FakeApp(no_layer=True))
        assert result["success"] is False

    def test_get_mask_summary_success(self):
        # Three bins: bin 1 has 2 px, bin 3 has 2 px -> mean 2.0, coverage 1.0.
        app = _FakeApp(eval_results=[json.dumps({"samples": [0, 2, 0, 2], "bounds": {"top": 0}})])
        result = _run(SUMMARY, "get_mask_summary", app)
        assert result["success"] is True
        assert result["context"]["total_pixels"] == 4
        assert result["context"]["mean_gray"] == 2.0
        assert result["context"]["coverage"] == 1.0

    def test_get_mask_summary_unavailable_is_explicit_error(self):
        app = _FakeApp(eval_results=[json.dumps({"error": "histogram-unavailable"})])
        result = _run(SUMMARY, "get_mask_summary", app)
        assert result["success"] is False

    def test_get_mask_summary_host_error(self):
        app = _FakeApp(eval_results=[json.dumps({"error": "no-layer-mask"})])
        result = _run(SUMMARY, "get_mask_summary", app)
        assert result["success"] is False


class TestToggleAndDeleteMask:
    def test_enable_mask(self):
        app = _FakeApp(eval_results=[json.dumps({"hasMask": True}), json.dumps({"hasMask": True, "maskEnabled": True})])
        result = _run(TOGGLE, "set_mask_enabled", app, enabled=True)
        assert result["success"] is True
        assert app.batch_play.call_args.args[0][0]["to"]["enabled"] is True

    def test_disable_mask(self):
        app = _FakeApp(
            eval_results=[json.dumps({"hasMask": True}), json.dumps({"hasMask": True, "maskEnabled": False})]
        )
        result = _run(TOGGLE, "set_mask_enabled", app, enabled=False)
        assert result["success"] is True
        assert app.batch_play.call_args.args[0][0]["to"]["enabled"] is False

    def test_toggle_without_mask_is_error(self):
        app = _FakeApp(eval_results=[json.dumps({"hasMask": False})])
        result = _run(TOGGLE, "set_mask_enabled", app)
        assert result["success"] is False
        app.batch_play.assert_not_called()

    def test_delete_mask(self):
        app = _FakeApp(eval_results=[json.dumps({"hasMask": True}), json.dumps({"hasMask": False})])
        result = _run(DELETE, "delete_layer_mask", app)
        assert result["success"] is True
        assert result["context"]["mask"]["hasMask"] is False
        assert app.batch_play.call_args.args[0][0]["_obj"] == "delete"

    def test_delete_without_mask_is_error(self):
        app = _FakeApp(eval_results=[json.dumps({"hasMask": False})])
        result = _run(DELETE, "delete_layer_mask", app)
        assert result["success"] is False
        app.batch_play.assert_not_called()


# ---------------------------------------------------------------------------
# Path tool functions
# ---------------------------------------------------------------------------


class TestPathTools:
    def test_create_path_success_includes_read_back(self):
        app = _FakeApp(
            eval_results=[
                json.dumps({"created": True, "name": "Outline", "anchorCount": 3}),
                json.dumps({"exists": True, "name": "Outline", "anchorCount": 3}),
            ]
        )
        result = _run(CREATE_PATH, "create_path", app, name="Outline", anchors=[[0, 0], [10, 0], [10, 10]])
        assert result["success"] is True
        assert result["context"]["read_back"]["exists"] is True
        assert app.eval_js.call_count == 2

    def test_create_path_invalid_anchors_is_error(self):
        app = _FakeApp()
        result = _run(CREATE_PATH, "create_path", app, name="Outline", anchors=[[0, 0], [1, 1]])
        assert result["success"] is False
        app.eval_js.assert_not_called()

    def test_create_path_unreadable_anchor_count_is_explicit_error(self):
        app = _FakeApp(
            eval_results=[
                json.dumps({"created": True, "name": "Outline", "anchorCount": 3}),
                json.dumps({"error": "anchor-count-unavailable", "name": "Outline"}),
            ]
        )
        result = _run(CREATE_PATH, "create_path", app, name="Outline", anchors=[[0, 0], [1, 1], [2, 2]])
        assert result["success"] is False
        assert "anchor-count-unavailable" in (result.get("error") or "")

    def test_create_path_no_document(self):
        app = _FakeApp(no_document=True)
        result = _run(CREATE_PATH, "create_path", app, name="Outline", anchors=[[0, 0], [1, 1], [2, 2]])
        assert result["success"] is False

    def test_get_path_absent(self):
        app = _FakeApp(eval_results=[json.dumps({"exists": False, "name": "Missing"})])
        result = _run(READ_PATH, "get_path", app, name="Missing")
        assert result["success"] is True
        assert result["context"]["exists"] is False

    def test_get_path_invalid_name(self):
        result = _run(READ_PATH, "get_path", _FakeApp(), name="")
        assert result["success"] is False
