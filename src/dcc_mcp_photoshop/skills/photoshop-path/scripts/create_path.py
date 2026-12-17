"""Create a vector path from anchor points in the active Photoshop document."""

from __future__ import annotations

from adobe.dcc_mcp import adobe_error, adobe_success
from adobe.photoshop import Photoshop
from dcc_mcp_core.skill import skill_entry

from dcc_mcp_photoshop import _mask_path as contract


@skill_entry
def create_path(
    name: str,
    anchors: list,
    closed: bool = True,
    **kwargs,
) -> dict:
    """Create a vector (pen) path from at least three ``[x, y]`` anchors.

    Args:
        name: Non-empty path name.
        anchors: Three or more ``[x, y]`` document-coordinate anchor points.
        closed: Whether to close the subpath (default ``True``).

    Returns:
        dict: ActionResultModel with a read-back of the new path, or an error
        when the name/anchors are invalid or there is no active document.
    """
    try:
        js = contract.build_create_path_js(name, anchors, closed)
    except contract.MaskPathError as exc:
        return adobe_error("Cannot create path", str(exc))

    app = Photoshop()
    doc_error = contract.active_document_error(app)
    if doc_error:
        return adobe_error("Cannot create path", doc_error)

    try:
        created = _create(app, js, name)
    except contract.MaskPathError as exc:
        return adobe_error("Cannot create path", str(exc))

    return adobe_success(
        f"Created vector path '{name}'",
        prompt="Use get_path to verify the path and its anchor count.",
        **created,
    )


def _create(app: Photoshop, js: str, name: str) -> dict:
    payload = contract.parse_result(app.eval_js(js), context="create path")
    read_back = contract.parse_result(app.eval_js(contract.build_read_path_js(name)), context="path read-back")
    payload["read_back"] = read_back
    return payload


def main(**kwargs) -> dict:
    return create_path(**kwargs)


if __name__ == "__main__":
    from dcc_mcp_core.skill import run_main

    run_main(main)
