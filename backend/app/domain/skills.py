"""Skills: reusable know-how, written once in a workspace and attached to any number
of agents. A port of the rules in src/lib/skills.ts and src/lib/skill-export.ts.

A skill is instruction, not capability: granting one can never let an agent do
something it could not already do, so skills carry no gate and no risk. Agents see
each skill's name and one-line description, and load the body when they need it."""

import re
from typing import Any

LABEL_MAX = 80
DESCRIPTION_MAX = 1024  # the Agent Skills format's own limit
DRAFT_DESCRIPTION_MAX = 400  # it is in the prompt of every agent holding the skill: a draft keeps it short
INSTRUCTIONS_MAX = 20000


def skill_name(raw: Any) -> str:
    """The handle an agent passes to load_skill: slugged, so it survives being read
    back out of a model's output."""
    s = re.sub(r"[^a-z0-9]+", "-", str(raw or "").lower())
    return s.strip("-")[:60]


def skill_tools(skills: list[dict[str, Any]]) -> list[str]:
    """The actions the runtime adds for an agent's skills. A skill is given to the model in three
    steps: its name and summary in the prompt, its instructions when it opens the skill, and each
    of its files when the instructions call for it. An agent whose skills have no files is given
    nothing new."""
    if not skills:
        return []
    return ["load_skill", *(["load_skill_resource"] if any(s.get("files") for s in skills) else [])]


def skill_markdown(skill: dict[str, Any]) -> str:
    """A skill as a Markdown file with front matter, as the Next.js app writes it."""
    slug = skill.get("name") or skill_name(skill.get("label") or "skill")
    label = skill.get("label") or slug
    desc = (skill.get("description") or "").replace('"', '\\"')
    return "\n".join(
        [
            "---",
            f"name: {slug}",
            f'label: "{label.replace(chr(34), chr(92) + chr(34))}"',
            f'description: "{desc}"',
            "---",
            "",
            f"# {label}",
            "",
            skill.get("instructions") or "",
        ]
    )
