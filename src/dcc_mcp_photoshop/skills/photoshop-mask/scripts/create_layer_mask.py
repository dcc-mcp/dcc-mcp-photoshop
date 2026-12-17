"""Create a layer mask on the active Photoshop layer."""

from __future__ import annotations

from adobe.dcc_mcp import action_result, adobe_error
from adobe.photoshop import Photoshop
from dcc_mcp_core.skill import skill_entry

from dcc_mcp_photoshop import _mask_path as contract


@skill_entry
def create_layer_mask(mask_type: str = "reveal-all", fill: int = 128, **kwargs) -> dict:
    """Add a layer mask to the active layer.

    Args:
        mask_type: ``reveal-all``, ``hide-all``, ``selection`` (from the current
            selection) or ``grayscale`` (flat gray fill).
        fill: Gray level ``[0, 255]`` for ``grayscale`` masks (default 128).

    Returns:
        dict: ActionResultModel with the read-back mask state, or an explicit
        error when there is no document, no layer, or no selection.
    """
    if mask_type not in contract.MASK_TYPES:
        return adobe_error(
            "Invalid mask type",
            f"mask_type must be one of: {', '.join(contract.MASK_TYPES)}",
        )
    if not isinstance(fill, int) or not 0 <= fill <= 255:
        return adobe_error("Invalid grayscale fill", "fill must be an integer within [0, 255]")

    app = Photoshop()
    doc_error = contract.active_document_error(app)
    if doc_error:
        return adobe_error("Cannot create layer mask", doc_error)
    layer_error = contract.active_layer_error(app)
    if layer_error:
        return adobe_error("Cannot create layer mask", layer_error)

    if mask_type == "selection":
        try:
            selection = app.selection
        except Exception as exc:  # noqa: BLE001 - host transport errors vary
            return adobe_error("Cannot create layer mask", f"Could not read selection: {exc}")
        if selection is None or not selection.bounds:
            return adobe_error(
                "Cannot create layer mask from selection",
                "No active selection — make a selection first (e.g. select_rectangle).",
            )

    try:
        descriptors = contract.build_mask_descriptors(mask_type, fill)
    except contract.MaskPathError as exc:
        return adobe_error("Cannot create layer mask", str(exc))

    return action_result(
        f"Created {mask_type} layer mask",
        lambda: _create_mask(app, mask_type, descriptors),
        prompt="Use get_layer_mask to verify the mask state.",
    )


def _create_mask(app: Photoshop, mask_type: str, descriptors: list) -> dict:
    app.batch_play(descriptors, modal=True, command_name="Create layer mask")
    return {"mask_type": mask_type, "mask": contract.read_mask_state(app)}


def main(**kwargs) -> dict:
    return create_layer_mask(**kwargs)


if __name__ == "__main__":
    from dcc_mcp_core.skill import run_main

    run_main(main)
