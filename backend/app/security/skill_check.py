"""What a person should know before bringing in a skill someone else wrote. None of it stops the
import: a skill is text the agent is told to follow, so it is for a person to judge."""

import re

from app.domain.skill_package import Package
from app.security import masking, untrusted

# A skill may well name the actions to use: that is what it is for.
_USUAL = "tells the agent to use one of its actions"
_POINTED_TO = re.compile(r"\b((?:references|assets|scripts)/[\w./-]*\w)")


def concerns(package: Package, resource_chars: int) -> list[str]:
    said: list[str] = []
    texts = {"SKILL.md": f"{package.description}\n{package.instructions}"}
    for path, data in package.files.items():
        try:
            texts[path] = data.decode("utf-8")
        except UnicodeDecodeError:
            said.append(f"{path} is not text, so an agent cannot read it.")
    for path, body in texts.items():
        if masking.mask(body, [masking.CREDENTIALS]) != body:
            said.append(f"{path} has what looks like a password or key in it. Everyone here could read it.")
        said += [f"{path} {what}." for what in untrusted.signals(None, body) if what != _USUAL]
        if len(body) > resource_chars and path != "SKILL.md":
            said.append(f"{path} is long: an agent reads its first {resource_chars:,} characters.")
    missing = sorted({p for p in _POINTED_TO.findall(package.instructions) if not _held(p, package)})
    if missing:
        said.append(f"The instructions point to files that are not in the package: {', '.join(missing[:5])}.")
    scripts = [p for p in package.files if p.startswith("scripts/")]
    if scripts:
        said.append(f"Its scripts ({len(scripts)}) are kept with it and are never run here.")
    if package.extra.get("allowed-tools"):
        said.append(
            f"It asks for actions ({package.extra['allowed-tools'][:120]}). A skill cannot give an agent any here:"
            " choose them on the agent."
        )
    return said


def _held(path: str, package: Package) -> bool:
    return any(f == path or f.startswith(f"{path.rstrip('/')}/") for f in package.files)
