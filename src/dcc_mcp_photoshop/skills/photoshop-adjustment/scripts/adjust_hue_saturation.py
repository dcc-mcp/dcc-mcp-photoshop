"""Apply a Hue/Saturation adjustment to a pixel layer in Photoshop."""

from __future__ import annotations

from typing import Optional

from adobe.dcc_mcp import action_result, adobe_error
from adobe.photoshop import Photoshop
from dcc_mcp_core.skill import skill_entry

from dcc_mcp_photoshop import _adjustments as adj


@skill_entry
def adjust_hue_saturation(
    hue: float = 0.0,
    saturation: float = 0.0,
    lightness: float = 0.0,
    colorize: bool = False,
    layer_name: Optional[str] = None,
    verify: bool = True,
    **kwargs,
) -> dict:
    """Adjust hue, saturation, and lightness on an unlocked pixel layer.

    Executes ``select`` and ``hueSaturation`` in a single ``batchPlay`` call
    so the operation is recorded as one undoable history step.

    Args:
        hue: Hue shift in ``[-180, 180]`` (or ``[0, 360]`` when ``colorize=True``).
        saturation: Saturation adjustment in ``[-100, 100]`` (default ``0``).
        lightness: Lightness adjustment in ``[-100, 100]`` (default ``0``).
        colorize: Enable monochromatic colorize mode (default ``False``).
        layer_name: Optional exact target layer name; defaults to active layer.
        verify: Read back layer metadata and composite samples after adjustment.

    Returns:
        dict: ActionResultModel with parameters, layer snapshot, and verification.
    """
    try:
        h, s, l_val, col = adj.validate_hue_saturation(hue, saturation, lightness, colorize)
    except adj.AdjustmentError as exc:
        title, msg, ctx = adj.format_error_response(exc, "Invalid hue/saturation parameters")
        return adobe_error(title, msg, **ctx)

    app = Photoshop()
    try:
        layer = adj.resolve_target_layer(app, layer_name, require_pixel=True, lock_check="pixels")
    except adj.AdjustmentError as exc:
        title, msg, ctx = adj.format_error_response(exc, "Cannot adjust hue/saturation")
        return adobe_error(title, msg, **ctx)

    descriptor = adj.build_hue_saturation_descriptor(h, s, l_val, colorize=col)
    return action_result(
        f"Adjusted hue ({h}), saturation ({s}), lightness ({l_val}) on '{layer.name}'",
        lambda: adj.apply_pixel_adjustment(
            app,
            layer,
            descriptor,
            command_name="Hue/Saturation",
            verify=verify,
            parameters={"hue": h, "saturation": s, "lightness": l_val, "colorize": col},
        ),
        prompt="Verify the adjustment on the active document. Undo reverts it as a single history step.",
    )


def main(**kwargs) -> dict:
    """Entry point; delegates to adjust_hue_saturation."""
    return adjust_hue_saturation(**kwargs)


if __name__ == "__main__":
    from dcc_mcp_core.skill import run_main

    run_main(main)
