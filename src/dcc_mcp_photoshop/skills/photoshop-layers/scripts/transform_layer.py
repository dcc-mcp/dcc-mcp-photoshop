"""Transform (move, scale, rotate) a named layer in Adobe Photoshop."""

from __future__ import annotations

from adobe.dcc_mcp import action_result, adobe_error
from adobe.photoshop import Photoshop
from dcc_mcp_core.skill import skill_entry

from dcc_mcp_photoshop import _adjustments as adj


@skill_entry
def transform_layer(
    name: str,
    dx: float = 0.0,
    dy: float = 0.0,
    scale_x: float = 100.0,
    scale_y: float = 100.0,
    angle: float = 0.0,
    anchor: str = "center",
    interpolation: str = "bicubic",
    verify: bool = True,
    **kwargs,
) -> dict:
    """Move, scale, and/or rotate a named layer in a single undoable step.

    Executes ``select`` and ``transform`` in one ``batchPlay`` call and
    optionally reads back layer bounds before and after the transform.

    Args:
        name: Exact name of the target layer.
        dx: Horizontal pixel offset (default ``0``).
        dy: Vertical pixel offset (default ``0``).
        scale_x: Horizontal scale percentage ``> 0`` (default ``100``).
        scale_y: Vertical scale percentage ``> 0`` (default ``100``).
        angle: Rotation angle in degrees within ``[-360, 360]`` (default ``0``).
        anchor: Reference point (default ``"center"``).
        interpolation: Resampling method (default ``"bicubic"``).
        verify: Read back layer bounds before and after transforming.

    Returns:
        dict: ActionResultModel with transform parameters, bounds, and verification.
    """
    try:
        params = adj.validate_transform(
            dx=dx,
            dy=dy,
            scale_x=scale_x,
            scale_y=scale_y,
            angle=angle,
            anchor=anchor,
            interpolation=interpolation,
        )
    except adj.AdjustmentError as exc:
        title, msg, ctx = adj.format_error_response(exc, "Invalid transform parameters")
        return adobe_error(title, msg, **ctx)

    app = Photoshop()
    try:
        layer = adj.resolve_target_layer(app, name, require_pixel=False, lock_check="position")
    except adj.AdjustmentError as exc:
        title, msg, ctx = adj.format_error_response(exc, "Cannot transform layer")
        return adobe_error(title, msg, **ctx)

    return action_result(
        f"Transformed layer '{layer.name}'",
        lambda: adj.apply_layer_transform(
            app,
            layer,
            params,
            command_name="Transform layer",
            verify=verify,
        ),
        prompt="Verify bounds_after on the active document. Undo reverts the transform as a single history step.",
    )


def main(**kwargs) -> dict:
    """Entry point; delegates to transform_layer."""
    return transform_layer(**kwargs)


if __name__ == "__main__":
    from dcc_mcp_core.skill import run_main

    run_main(main)
