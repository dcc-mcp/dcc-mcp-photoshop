"""Invert colors of a pixel layer in Photoshop."""

from __future__ import annotations

from typing import Optional

from adobe.dcc_mcp import action_result, adobe_error
from adobe.photoshop import Photoshop
from dcc_mcp_core.skill import skill_entry

from dcc_mcp_photoshop import _adjustments as adj


@skill_entry
def invert(
    layer_name: Optional[str] = None,
    verify: bool = True,
    **kwargs,
) -> dict:
    """Invert pixel colors on an unlocked pixel layer.

    Executes ``select`` and ``invert`` in a single ``batchPlay`` call so the
    operation is recorded as one undoable history step.

    Args:
        layer_name: Optional exact target layer name; defaults to active layer.
        verify: Read back layer metadata and composite samples after adjustment.

    Returns:
        dict: ActionResultModel with layer snapshot and verification.
    """
    app = Photoshop()
    try:
        layer = adj.resolve_target_layer(app, layer_name, require_pixel=True, lock_check="pixels")
    except adj.AdjustmentError as exc:
        title, msg, ctx = adj.format_error_response(exc, "Cannot invert layer")
        return adobe_error(title, msg, **ctx)

    descriptor = adj.build_invert_descriptor()
    return action_result(
        f"Inverted colors on '{layer.name}'",
        lambda: adj.apply_pixel_adjustment(
            app,
            layer,
            descriptor,
            command_name="Invert",
            verify=verify,
        ),
        prompt="Verify the inverted layer on the active document. Undo reverts it as a single history step.",
    )


def main(**kwargs) -> dict:
    """Entry point; delegates to invert."""
    return invert(**kwargs)


if __name__ == "__main__":
    from dcc_mcp_core.skill import run_main

    run_main(main)
