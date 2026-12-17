"""Read back a named vector path in the active Photoshop document."""

from __future__ import annotations

from adobe.dcc_mcp import action_result, adobe_error
from adobe.photoshop import Photoshop
from dcc_mcp_core.skill import skill_entry

from dcc_mcp_photoshop import _mask_path as contract


@skill_entry
def get_path(name: str, **kwargs) -> dict:
    """Read whether a named path exists and its anchor count.

    Args:
        name: Non-empty path name.

    Returns:
        dict: ActionResultModel with the path read-back, or an error when the
        name is invalid or there is no active document.
    """
    try:
        js = contract.build_read_path_js(name)
    except contract.MaskPathError as exc:
        return adobe_error("Cannot read path", str(exc))

    app = Photoshop()
    doc_error = contract.active_document_error(app)
    if doc_error:
        return adobe_error("Cannot read path", doc_error)

    return action_result(
        f"Read vector path '{name}'",
        lambda: contract.parse_result(app.eval_js(js), context="path read-back"),
        prompt="Use create_path to add a path with anchor points.",
    )


def main(**kwargs) -> dict:
    return get_path(**kwargs)


if __name__ == "__main__":
    from dcc_mcp_core.skill import run_main

    run_main(main)
