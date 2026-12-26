"""Apply Auto Levels adjustment to a pixel layer in Photoshop."""

from __future__ import annotations

from typing import Optional

from adobe.photoshop import Photoshop
from dcc_mcp_core.skill import skill_entry

from dcc_mcp_photoshop import _adjustments as adj


@skill_entry
def auto_levels(
    layer_name: Optional[str] = None,
    verify: bool = True,
    **kwargs,
) -> dict:
    """Apply Auto Levels to an unlocked pixel layer.

    Executes ``select`` and ``levels`` (``auto=True``) in a single
    ``batchPlay`` call so the operation is recorded as one undoable history step.

    Args:
        layer_name: Optional exact target layer name; defaults to active layer.
        verify: Read back layer metadata and composite samples after adjustment.

    Returns:
        dict: ActionResultModel with layer snapshot and verification.
    """
    descriptor = adj.build_auto_levels_descriptor()
    return adj.run_adobe_layer_operation(
        Photoshop,
        layer_name=layer_name,
        require_pixel=True,
        lock_check="pixels",
        resolve_error_title="Cannot apply auto levels",
        build_message=lambda name: f"Applied auto levels on '{name}'",
        execute=lambda app, layer: adj.apply_pixel_adjustment(
            app,
            layer,
            descriptor,
            command_name="Auto Levels",
            verify=verify,
            parameters={"auto": True},
        ),
        prompt="Verify the tonal adjustment on the active document. Undo reverts it as a single history step.",
    )


def main(**kwargs) -> dict:
    """Entry point; delegates to auto_levels."""
    return auto_levels(**kwargs)


if __name__ == "__main__":
    from dcc_mcp_core.skill import run_main

    run_main(main)
