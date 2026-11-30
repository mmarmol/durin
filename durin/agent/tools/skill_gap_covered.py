"""skill_gap_covered tool — the skill extractor's way to say a logged gap needs
no new skill because an installed one already covers its procedure.

Dream-only. Without it the extractor could only author under the gap's name or
do nothing: a gap it rightly left alone was handed back on every sighting, and
what the gap's sessions showed that the covering skill lacks went nowhere. The
gap is closed against the skill, and the missing part, when there is one, is
logged as an improvement on that skill for the curation pass to apply."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from durin.agent.tools.base import Tool, tool_parameters
from durin.agent.tools.schema import StringSchema, tool_parameters_schema

_PARAMETERS = tool_parameters_schema(
    gap=StringSchema("The logged gap's working name, as given (with or without 'new:')."),
    skill=StringSchema("The installed skill that already covers the gap's procedure."),
    missing=StringSchema(
        "Optional. What the gap's sessions show working that the skill does not "
        "say yet — concrete commands, fields, steps. It is logged as an "
        "improvement on the skill. Leave empty when the skill already has it all."),
    required=["gap", "skill"],
    description=(
        "Close a logged gap because an installed skill already covers its "
        "procedure — instead of authoring a duplicate. Read the skill first "
        "(read_file on its SKILL.md) to be sure. Pass in `missing` whatever the "
        "gap's sessions showed that the skill lacks; it becomes an improvement "
        "on that skill."
    ),
)


@tool_parameters(_PARAMETERS)
class SkillGapCoveredTool(Tool):
    """Close one of the handed gaps against an installed skill."""

    _scopes = {"dream"}

    def __init__(self, workspace: str | Path, gap_names: list[str] | None = None) -> None:
        self._workspace = Path(workspace)
        self._gap_names = list(gap_names or [])

    @property
    def name(self) -> str:
        return "skill_gap_covered"

    @property
    def description(self) -> str:
        return _PARAMETERS["description"]

    @classmethod
    def create(cls, ctx: Any) -> "SkillGapCoveredTool":
        return cls(workspace=ctx.workspace)

    async def execute(self, **kwargs: Any) -> str:
        from durin.agent.skill_observations import close_gap_as_covered, log_observation, open_gaps
        from durin.agent.skill_retirements import name_key

        gap = str(kwargs.get("gap", "")).strip()
        gap = gap[4:] if gap.startswith("new:") else gap
        skill = str(kwargs.get("skill", "")).strip()
        missing = str(kwargs.get("missing") or "").strip()
        if name_key(gap) not in {name_key(n) for n in self._gap_names}:
            return json.dumps({"error": f"{gap!r} is not one of the gaps you were handed"})
        if not (self._workspace / "skills" / skill / "SKILL.md").is_file():
            return json.dumps({"error": f"no installed skill named {skill!r}"})
        issue = next((str(g.get("issue") or "") for g in open_gaps(self._workspace)
                      if name_key(str(g["skill"])[4:]) == name_key(gap)), "")
        result = close_gap_as_covered(self._workspace, gap, skill)
        if "error" in result:
            return json.dumps(result)
        if missing:
            logged = log_observation(
                self._workspace, skill=skill, kind="improvement",
                issue=(issue or f"the procedure logged as the gap {gap}")
                      + f" (logged as the gap `{gap}`; this skill covers it)",
                improvement=missing)
            result["improvement_logged"] = logged.get("id")
        return json.dumps({"ok": True, "covered_by": skill, **result})
