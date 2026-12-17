"""Enable or disable the active layer mask in Photoshop."""

from __future__ import annotations

from adobe.dcc_mcp import action_result, adobe_error
from adobe.photoshop import Photoshop
from dcc_mcp_core.skill import skill_entry

from dcc_mcp_photoshop import _mask_path as contract


@skill_entry
def set_mask_enabled(enabled: bool = True, **kwargs) -> dict:
    """Toggle the active layer mask on or off (non-destructively).

    Args:
        enabled: ``True`` to enable the mask, ``False`` to disable it.

    Returns:
        dict: ActionResultModel with the read-back mask state, or an explicit
        error when there is no active document, no layer, or no mask.
    """
    app = Photoshop()
    doc_error = contract.active_document_error(app)
    if doc_error:
        return adobe_error("Cannot toggle layer mask", doc_error)
    layer_error = contract.active_layer_error(app)
    if layer_error:
        return adobe_error("Cannot toggle layer mask", layer_error)

    try:
        state = contract.read_mask_state(app)
    except contract.MaskPathError as exc:
        return adobe_error("Cannot toggle layer mask", str(exc))
    if not state.get("hasMask"):
        return adobe_error("Cannot toggle layer mask", "The active layer has no mask")

    return action_result(
        "Mask %s" % ("enabled" if enabled else "disabled"),
        lambda: _toggle(app, enabled),
        prompt="Use get_layer_mask to verify the mask state.",
    )


def _toggle(app: Photoshop, enabled: bool) -> dict:
    app.batch_play(
        [contract.set_mask_enabled_descriptor(enabled)],
        modal=True,
        command_name="Set layer mask enabled",
    )
    return {"enabled": bool(enabled), "mask": contract.read_mask_state(app)}


def main(**kwargs) -> dict:
    return set_mask_enabled(**kwargs)


if __name__ == "__main__":
    from dcc_mcp_core.skill import run_main

    run_main(main)
