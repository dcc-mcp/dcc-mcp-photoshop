"""Read the layer-mask state of the active Photoshop layer."""

from __future__ import annotations

from adobe.dcc_mcp import action_result, adobe_error
from adobe.photoshop import Photoshop
from dcc_mcp_core.skill import skill_entry

from dcc_mcp_photoshop import _mask_path as contract


@skill_entry
def get_layer_mask(**kwargs) -> dict:
    """Read whether the active layer has a mask and whether it is enabled.

    Returns:
        dict: ActionResultModel with mask state, or an explicit error when
        there is no active document or layer.
    """
    app = Photoshop()
    doc_error = contract.active_document_error(app)
    if doc_error:
        return adobe_error("Cannot read layer mask", doc_error)
    layer_error = contract.active_layer_error(app)
    if layer_error:
        return adobe_error("Cannot read layer mask", layer_error)

    return action_result(
        "Read layer mask state",
        lambda: contract.read_mask_state(app),
        prompt="Use create_layer_mask to add a mask or set_mask_enabled to toggle it.",
    )


def main(**kwargs) -> dict:
    return get_layer_mask(**kwargs)


if __name__ == "__main__":
    from dcc_mcp_core.skill import run_main

    run_main(main)
