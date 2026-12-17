"""Delete the active layer mask in Photoshop."""

from __future__ import annotations

from adobe.dcc_mcp import action_result, adobe_error
from adobe.photoshop import Photoshop
from dcc_mcp_core.skill import skill_entry

from dcc_mcp_photoshop import _mask_path as contract


@skill_entry
def delete_layer_mask(**kwargs) -> dict:
    """Delete the active layer mask (discarding it, leaving layer pixels intact).

    Returns:
        dict: ActionResultModel with the read-back mask state, or an explicit
        error when there is no active document, no layer, or no mask.
    """
    app = Photoshop()
    doc_error = contract.active_document_error(app)
    if doc_error:
        return adobe_error("Cannot delete layer mask", doc_error)
    layer_error = contract.active_layer_error(app)
    if layer_error:
        return adobe_error("Cannot delete layer mask", layer_error)

    try:
        state = contract.read_mask_state(app)
    except contract.MaskPathError as exc:
        return adobe_error("Cannot delete layer mask", str(exc))
    if not state.get("hasMask"):
        return adobe_error("Cannot delete layer mask", "The active layer has no mask")

    return action_result(
        "Deleted layer mask",
        lambda: _delete(app),
        prompt="Use get_layer_mask to verify the mask was removed.",
    )


def _delete(app: Photoshop) -> dict:
    app.batch_play([contract.delete_mask_descriptor()], modal=True, command_name="Delete layer mask")
    return {"deleted": True, "mask": contract.read_mask_state(app)}


def main(**kwargs) -> dict:
    return delete_layer_mask(**kwargs)


if __name__ == "__main__":
    from dcc_mcp_core.skill import run_main

    run_main(main)
