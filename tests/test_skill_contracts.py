"""Static contracts for bundled Photoshop skills."""

from __future__ import annotations

from pathlib import Path

import yaml

SKILLS_ROOT = Path(__file__).parents[1] / "src" / "dcc_mcp_photoshop" / "skills"

RECALL_CONTEXT_FIELDS = ("app_type", "domain", "workflow_stage", "task_category")


def _declared_recall_context(skill_file: Path):
    """Return the explicit recall-context mapping for a SKILL.md, or None."""
    _, frontmatter, _ = skill_file.read_text(encoding="utf-8").split("---", 2)
    payload = yaml.safe_load(frontmatter)
    dcc_metadata = payload["metadata"]["dcc-mcp"]
    context = dcc_metadata.get("recall-context")
    if not isinstance(context, dict):
        return None
    if not all(isinstance(context.get(field), str) and context[field].strip() for field in RECALL_CONTEXT_FIELDS):
        return None
    return context


def test_bundled_skills_declare_recall_context():
    skill_files = sorted(SKILLS_ROOT.glob("*/SKILL.md"))
    assert skill_files, "No shipped SKILL.md files found"

    declared = [f for f in skill_files if _declared_recall_context(f) is not None]
    coverage = len(declared) / len(skill_files)
    assert coverage == 1.0, (
        f"recall-context coverage {coverage:.1%} ({len(declared)}/{len(skill_files)}); "
        f"missing: {sorted({f.parent.name for f in skill_files} - {f.parent.name for f in declared})}"
    )
    for skill_file in declared:
        assert _declared_recall_context(skill_file)["app_type"] == "photoshop"


def test_bundled_skill_frontmatter_uses_spec_metadata():
    for skill_file in sorted(SKILLS_ROOT.glob("*/SKILL.md")):
        _, frontmatter, _ = skill_file.read_text(encoding="utf-8").split("---", 2)
        payload = yaml.safe_load(frontmatter)
        assert "version" not in payload
        dcc_metadata = payload["metadata"]["dcc-mcp"]
        assert dcc_metadata["dcc"] == "photoshop"
        assert dcc_metadata["version"]


def test_bundled_tools_have_static_input_schemas():
    for tools_file in sorted(SKILLS_ROOT.glob("*/tools.yaml")):
        payload = yaml.safe_load(tools_file.read_text(encoding="utf-8"))
        for tool in payload["tools"]:
            schema = tool.get("input_schema")
            assert schema is not None, f"{tools_file.parent.name}.{tool['name']} has no input_schema"
            assert schema.get("type") == "object"
            source_file = tools_file.parent / tool["source_file"]
            assert source_file.is_file(), f"Missing source file: {source_file}"
