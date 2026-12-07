"""
Skill management tool — discover, list, and run skills from the skills/ directory.
Skills are markdown files with YAML frontmatter that define reusable agent behaviors.
"""

from __future__ import annotations

import re
from pathlib import Path

try:
    import yaml
except ImportError:  # optional - frozen harness excludes PyYAML
    yaml = None

from .base import ToolBase, ToolOutput
from .registry import register_tool

SKILLS_DIR = Path(__file__).parent.parent / "skills"


def _skills_dirs() -> list[Path]:
    """Bundled repo skills + the user's marketplace-installed skills."""
    dirs = [SKILLS_DIR]
    try:
        from core.marketplace import user_skills_dir  # lazy: avoids import cycle

        user_dir = user_skills_dir()
        if user_dir.resolve() != SKILLS_DIR.resolve():
            dirs.append(user_dir)
    except Exception:
        pass
    return dirs


def _skill_cache_invalidate() -> None:
    """Hook called after marketplace install/remove. Parsing is live (no cache),
    so this is currently a no-op kept for API stability."""
    return


def _parse_skill(filepath: Path) -> dict | None:
    """Parse a markdown skill file with YAML frontmatter."""
    try:
        text = filepath.read_text(encoding="utf-8")
    except Exception:
        return None

    # Extract YAML frontmatter
    match = re.match(r"^---\s*\n(.*?)\n---\s*\n(.*)", text, re.DOTALL)
    if not match:
        return None

    if yaml is None:
        return None  # PyYAML unavailable (frozen harness)
    try:
        frontmatter = yaml.safe_load(match.group(1))
    except yaml.YAMLError:
        return None

    return {
        "name": frontmatter.get("name", filepath.stem),
        "description": frontmatter.get("description", ""),
        "version": frontmatter.get("version", "1.0"),
        "prompt": match.group(2).strip(),
        "file": str(filepath),
    }


class SkillListTool(ToolBase):
    name = "SkillList"
    description = "List all available skills from the skills/ directory."
    aliases = ["ListSkills", "Skills"]
    permission_level = "ALWAYS_ALLOW"  # matches the approval-hook table
    parameters = {}

    async def execute(self) -> ToolOutput:
        skills = []
        seen = set()
        # User-installed skills first so they win on name clashes.
        for skills_dir in reversed(_skills_dirs()):
            if not skills_dir.exists():
                continue
            for f in sorted(skills_dir.glob("*.md")):
                parsed = _parse_skill(f)
                if parsed and parsed["name"] not in seen:
                    seen.add(parsed["name"])
                    origin = "installed" if skills_dir != SKILLS_DIR else "bundled"
                    skills.append(
                        f"  - **{parsed['name']}** v{parsed['version']} ({origin}): {parsed['description']}"
                    )

        if not skills:
            return ToolOutput(text="No skills found.", title="Skills")

        return ToolOutput(
            text="Available skills:\n\n" + "\n".join(skills),
            title=f"{len(skills)} Skills",
            metadata={"count": len(skills)},
        )


class SkillRunTool(ToolBase):
    name = "SkillRun"
    description = "Run a skill by name. This loads the skill's markdown prompt as context for the current agent turn."
    aliases = ["RunSkill", "UseSkill"]
    parameters = {
        "skill_name": {"type": "string", "description": "Name of the skill to run"},
        "context": {"type": "string", "description": "Additional context or input for the skill"},
    }

    async def execute(self, skill_name: str, context: str = "") -> ToolOutput:
        # User-installed skills take precedence over bundled ones.
        for skills_dir in reversed(_skills_dirs()):
            if not skills_dir.exists():
                continue
            for f in sorted(skills_dir.glob("*.md")):
                parsed = _parse_skill(f)
                if parsed and parsed["name"].lower() == skill_name.lower():
                    prompt = parsed["prompt"]
                    if context:
                        prompt += f"\n\n## Additional Context\n{context}"
                    return ToolOutput(
                        text=prompt,
                        title=f"Skill: {parsed['name']}",
                        metadata={"skill": parsed["name"], "version": parsed["version"]},
                    )

        return ToolOutput(
            text=f"Skill '{skill_name}' not found. Use SkillList to see available skills.",
            error=True,
        )


register_tool(SkillListTool())
register_tool(SkillRunTool())
