"""Apply a Brightness/Contrast adjustment to a pixel layer in Photoshop."""

from __future__ import annotations

from typing import Optional

from adobe.dcc_mcp import action_result, adobe_error
from adobe.photoshop import Photoshop
from dcc_mcp_core.skill import skill_entry

from dcc_mcp_photoshop import _adjustments as adj


@skill_entry
def adjust_brightness_contrast(
    brightness: float = 0.0,
    contrast: float = 0.0,
    layer_name: Optional[str] = None,
    use_legacy: bool = False,
    verify: bool = True,
    **kwargs,
) -> dict:
    """Adjust brightness and contrast on an unlocked pixel layer.

    Executes ``select`` and ``brightnessEvent`` in a single ``batchPlay`` call
    so the operation is recorded as one undoable history step.

    Args:
        brightness: Brightness adjustment in ``[-150, 150]`` (default ``0``).
        contrast: Contrast adjustment in ``[-50, 100]`` (default ``0``).
        layer_name: Optional exact target layer name; defaults to active layer.
        use_legacy: Use Photoshop's legacy linear algorithm (default ``False``).
        verify: Read back layer metadata and composite samples after adjustment.

    Returns:
        dict: ActionResultModel with parameters, layer snapshot, and verification.
    """
    try:
        b, c, legacy = adj.validate_brightness_contrast(brightness, contrast, use_legacy)
    except adj.AdjustmentError as exc:
        title, msg, ctx = adj.format_error_response(exc, "Invalid brightness/contrast parameters")
        return adobe_error(title, msg, **ctx)

    app = Photoshop()
    try:
        layer = adj.resolve_target_layer(app, layer_name, require_pixel=True, lock_check="pixels")
    except adj.AdjustmentError as exc:
        title, msg, ctx = adj.format_error_response(exc, "Cannot adjust brightness/contrast")
        return adobe_error(title, msg, **ctx)

    descriptor = adj.build_brightness_contrast_descriptor(b, c, use_legacy=legacy)
    return action_result(
        f"Adjusted brightness ({b}) and contrast ({c}) on '{layer.name}'",
        lambda: adj.apply_pixel_adjustment(
            app,
            layer,
            descriptor,
            command_name="Brightness/Contrast",
            verify=verify,
            parameters={"brightness": b, "contrast": c, "use_legacy": legacy},
        ),
        prompt="Verify the adjustment on the active document. Undo reverts it as a single history step.",
    )


def main(**kwargs) -> dict:
    """Entry point; delegates to adjust_brightness_contrast."""
    return adjust_brightness_contrast(**kwargs)


if __name__ == "__main__":
    from dcc_mcp_core.skill import run_main

    run_main(main)
