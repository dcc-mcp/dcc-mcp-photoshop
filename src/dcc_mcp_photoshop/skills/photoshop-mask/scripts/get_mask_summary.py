"""Read a reviewable summary (bounds + pixel stats) of the active layer mask."""

from __future__ import annotations

from adobe.dcc_mcp import action_result, adobe_error
from adobe.photoshop import Photoshop
from dcc_mcp_core.skill import skill_entry

from dcc_mcp_photoshop import _mask_path as contract


@skill_entry
def get_mask_summary(**kwargs) -> dict:
    """Read mask bounds and a coarse pixel summary for review/verification.

    Returns:
        dict: ActionResultModel with ``bounds``, ``sample_count``, ``coverage``
        and gray-level stats, or an explicit error when there is no active
        document, no layer, or no mask.
    """
    app = Photoshop()
    doc_error = contract.active_document_error(app)
    if doc_error:
        return adobe_error("Cannot read mask summary", doc_error)
    layer_error = contract.active_layer_error(app)
    if layer_error:
        return adobe_error("Cannot read mask summary", layer_error)

    return action_result(
        "Read layer mask summary",
        lambda: contract.read_mask_summary(app),
        prompt="Use get_layer_mask to inspect the mask state.",
    )


def main(**kwargs) -> dict:
    return get_mask_summary(**kwargs)


if __name__ == "__main__":
    from dcc_mcp_core.skill import run_main

    run_main(main)
