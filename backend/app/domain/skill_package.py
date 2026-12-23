"""A skill as a package: the open Agent Skills format (agentskills.io), by the rules ADK's own
loader has (tests/test_adk_skill_packages.py holds the two together).

    invoice-matching/        the folder is named as the skill
      SKILL.md               front matter (name, description, …), then the instructions
      references/  assets/   files the instructions point to, read when needed
      scripts/               kept with the package and never run

A package comes from outside, so it is read with nothing written to disk, within limits, and
refused with a reason in plain words. What it says it may do (`allowed-tools`) is kept for other
platforms and gives an agent nothing here: a skill is instruction, not capability."""

import io
import json
import re
import stat
import unicodedata
import zipfile
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import PurePosixPath, PureWindowsPath
from typing import Any

import yaml  # type: ignore[import-untyped]

from app.domain.skills import DESCRIPTION_MAX, INSTRUCTIONS_MAX, LABEL_MAX

NAME_MAX = 64
FILES_MAX = 100
FILE_BYTES_MAX = 1024 * 1024
PACKAGE_BYTES_MAX = 5 * 1024 * 1024
PATH_MAX = 200
FRONT_MATTER_MAX = 16 * 1024
FOLDERS = ("references", "assets", "scripts")
KEPT = ("license", "compatibility", "allowed-tools", "metadata")

_NAME = re.compile(r"[a-z0-9]+(-[a-z0-9]+)*")
# Whole `---` lines, so that one inside a value does not end the front matter.
_FRONT = re.compile(r"\A---[ \t]*\r?\n(.*?)^---[ \t]*\r?$(.*)\Z", re.DOTALL | re.MULTILINE)
_CLUTTER = {"__MACOSX", "__pycache__", ".git", ".DS_Store", "Thumbs.db", "desktop.ini"}


class PackageRefused(ValueError):
    """Why a package cannot be used, in words for the person who chose it."""


@dataclass
class Package:
    name: str
    label: str
    description: str
    instructions: str
    # license, compatibility, allowed-tools and metadata, kept as they were given.
    extra: dict[str, Any] = field(default_factory=dict)
    files: dict[str, bytes] = field(default_factory=dict)
    # What was left out or put right, for the person.
    notes: list[str] = field(default_factory=list)


def title(name: str) -> str:
    return name.replace("-", " ").capitalize()


def file_path(raw: str) -> str:
    """Where a file is in its package, or PackageRefused: never outside it, on any system."""
    path = PurePosixPath(raw.replace("\\", "/"))
    windows = PureWindowsPath(raw)
    if (
        path.is_absolute()
        or ".." in path.parts
        or windows.is_absolute()
        or windows.drive
        or ":" in raw
        or any(unicodedata.category(c) in ("Cc", "Cf") for c in raw)
    ):
        raise PackageRefused(f'"{_plain(raw)}" is not a safe place for a file in a package.')
    kept = path.as_posix()
    if len(path.parts) < 2 or path.parts[0] not in FOLDERS:
        raise PackageRefused(f'"{_plain(raw)}" has to be in {", ".join(f"{f}/" for f in FOLDERS[:-1])} or scripts/.')
    if len(kept) > PATH_MAX:
        raise PackageRefused(f'The path "{_plain(raw)}" is too long (at most {PATH_MAX} characters).')
    return kept


def _plain(raw: str) -> str:
    return "".join(c if c.isprintable() else "?" for c in raw)[:120]


def check_files(files: Mapping[str, bytes]) -> dict[str, bytes]:
    """The files with their paths checked, within the limits."""
    kept: dict[str, bytes] = {}
    for raw, content in files.items():
        path = file_path(raw)
        if path in kept:
            raise PackageRefused(f'"{path}" is in the package twice.')
        kept[path] = content
    check_listing([{"path": p, "size": len(c)} for p, c in kept.items()])
    return dict(sorted(kept.items()))


def check_listing(files: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """A skill's list of files (path, size), sorted, or PackageRefused when it is over a limit."""
    seen: set[str] = set()
    for f in files:
        # The same file on Windows and on a Mac.
        same = unicodedata.normalize("NFC", f["path"]).casefold()
        if same in seen:
            raise PackageRefused(f'"{f["path"]}" is in the package twice, but for capital letters.')
        seen.add(same)
        if f["size"] > FILE_BYTES_MAX:
            raise PackageRefused(f'"{f["path"]}" is too large (at most {FILE_BYTES_MAX // 1024} KB for a file).')
    if len(files) > FILES_MAX:
        raise PackageRefused(f"A skill can have at most {FILES_MAX} files; this one has {len(files)}.")
    if sum(f["size"] for f in files) > PACKAGE_BYTES_MAX:
        raise PackageRefused(f"The files are too large together (at most {PACKAGE_BYTES_MAX // 1024 // 1024} MB).")
    return sorted(files, key=lambda f: f["path"])


def _front_matter(content: str) -> tuple[dict[str, Any], str]:
    found = _FRONT.match(content)
    if not found:
        raise PackageRefused("SKILL.md has to start with its front matter: name and description between two --- lines.")
    if len(found[1]) > FRONT_MATTER_MAX:
        raise PackageRefused("The front matter of SKILL.md is too long.")
    try:
        # An alias can make a few lines expand into gigabytes; a skill has no use for one.
        if any(isinstance(e, yaml.AliasEvent) for e in yaml.parse(found[1], Loader=yaml.SafeLoader)):
            raise PackageRefused("The front matter of SKILL.md uses YAML aliases, which are not supported.")
        given = yaml.safe_load(found[1])
        # As JSON holds it: a date becomes text.
        given = json.loads(json.dumps(given, default=str))
    except (yaml.YAMLError, ValueError, TypeError, RecursionError) as e:
        if isinstance(e, PackageRefused):
            raise
        raise PackageRefused("The front matter of SKILL.md is not valid YAML.") from None
    if not isinstance(given, dict):
        raise PackageRefused("The front matter of SKILL.md has to be a list of fields, such as name: and description:.")
    return given, found[2].strip()


def read_skill_md(content: str, files: Mapping[str, bytes] | None = None) -> Package:
    """A SKILL.md, or a skill saved as Markdown from here before packages (its label is a field
    of its own, and heads the text)."""
    given, body = _front_matter(content.removeprefix("\ufeff"))
    notes: list[str] = []
    name = given.get("name")
    if not isinstance(name, str) or not name:
        raise PackageRefused("SKILL.md does not give the skill a name.")
    name = unicodedata.normalize("NFKC", name)
    if len(name) > NAME_MAX or not _NAME.fullmatch(name):
        raise PackageRefused(
            f'The name "{_plain(name)}" has to be small letters, digits and single hyphens,'
            f" at most {NAME_MAX} characters, such as invoice-matching."
        )
    description = given.get("description")
    if not isinstance(description, str) or not description.strip():
        raise PackageRefused("SKILL.md does not have a description: what the skill is for, and when to use it.")
    if len(description) > DESCRIPTION_MAX:
        raise PackageRefused(f"The description is too long (at most {DESCRIPTION_MAX} characters).")
    if not body:
        raise PackageRefused("SKILL.md has no instructions after its front matter.")

    extra: dict[str, Any] = {}
    tools = given.get("allowed-tools", given.get("allowed_tools"))
    for key, value in (
        ("license", given.get("license")),
        ("compatibility", given.get("compatibility")),
        ("allowed-tools", tools),
    ):
        if value is not None:
            if not isinstance(value, str):
                raise PackageRefused(f"{key} in SKILL.md has to be text.")
            extra[key] = value
    if len(extra.get("compatibility", "")) > 500:
        raise PackageRefused("compatibility in SKILL.md is too long (at most 500 characters).")
    metadata = given.get("metadata")
    if metadata is not None:
        if not isinstance(metadata, dict):
            raise PackageRefused("metadata in SKILL.md has to be a list of fields.")
        extra["metadata"] = metadata
    unknown = sorted(str(k) for k in given.keys() - {"name", "description", "allowed_tools", "label", *KEPT})
    if unknown:
        notes.append(f"Left out of the front matter, not part of the format: {_plain(', '.join(unknown))}.")

    label = (extra.get("metadata") or {}).get("label") or given.get("label")
    label = label.strip()[:LABEL_MAX] if isinstance(label, str) and label.strip() else title(name)
    if given.get("label"):
        body = re.sub(rf"\A# {re.escape(label)}[ \t]*(?:\r?\n)+", "", body)
    if len(body) > INSTRUCTIONS_MAX:
        raise PackageRefused(
            f"The instructions are {len(body):,} characters, and a skill can have {INSTRUCTIONS_MAX:,}."
            " Move the detail to files in references/."
        )
    if "metadata" in extra:
        rest = {k: v for k, v in extra["metadata"].items() if k != "label"}
        extra = {k: v for k, v in extra.items() if k != "metadata"} | ({"metadata": rest} if rest else {})
    return Package(name, label, description.strip(), body, extra, check_files(files or {}), notes)


def read_zip(data: bytes) -> Package:
    """A package as a .zip: its files at the top, or in one folder named as the skill."""
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            return _read(z)
    except (zipfile.BadZipFile, NotImplementedError, RuntimeError, EOFError, OSError) as e:
        raise PackageRefused("That file is not a .zip that can be read.") from e


def _read(z: zipfile.ZipFile) -> Package:
    entries = [i for i in z.infolist() if not i.is_dir()]
    if len(entries) > FILES_MAX * 3:
        raise PackageRefused(f"The .zip has {len(entries)} files; a skill can have at most {FILES_MAX}.")
    if sum(i.file_size for i in entries) > PACKAGE_BYTES_MAX * 2:
        raise PackageRefused(f"The .zip is too large unpacked (at most {PACKAGE_BYTES_MAX // 1024 // 1024} MB).")
    found: dict[str, zipfile.ZipInfo] = {}
    for i in entries:
        raw = i.filename.replace("\\", "/")
        path = PurePosixPath(raw)
        if path.is_absolute() or ".." in path.parts or ":" in raw:
            raise PackageRefused(f'"{_plain(raw)}" would be put outside the package.')
        if _CLUTTER & set(path.parts) or path.name.startswith("._"):
            continue
        if stat.S_ISLNK(i.external_attr >> 16):
            raise PackageRefused(f'"{_plain(raw)}" is a link to another file, which a package cannot have.')
        if i.flag_bits & 0x1:
            raise PackageRefused("The .zip has a password. Save it without one.")
        if path.as_posix() in found:
            raise PackageRefused(f'"{_plain(raw)}" is in the .zip twice.')
        found[path.as_posix()] = i

    folder = ""
    heads = [p for p in found if PurePosixPath(p).name.lower() == "skill.md"]
    if not any("/" not in h for h in heads):
        tops = {h.split("/")[0] for h in heads if h.count("/") == 1}
        if len(tops) > 1:
            raise PackageRefused("The .zip has several skills. Import them one at a time.")
        if not tops:
            raise PackageRefused("There is no SKILL.md at the top of the .zip, or in its one folder.")
        folder = tops.pop() + "/"
    head = next((p for n in ("SKILL.md", "skill.md") if (p := folder + n) in found), None)
    if head is None:
        raise PackageRefused("There is no SKILL.md in the .zip.")

    budget = PACKAGE_BYTES_MAX + FILE_BYTES_MAX

    def content(path: str) -> bytes:
        nonlocal budget
        # Read no further than is allowed, whatever the .zip says its size is.
        with z.open(found[path]) as f:
            data = f.read(min(FILE_BYTES_MAX, budget) + 1)
        if len(data) > FILE_BYTES_MAX:
            raise PackageRefused(f'"{_plain(path)}" is too large (at most {FILE_BYTES_MAX // 1024} KB for a file).')
        budget -= len(data)
        if budget < 0:
            raise PackageRefused(f"The files are too large together (at most {PACKAGE_BYTES_MAX // 1024 // 1024} MB).")
        return data

    try:
        text = content(head).decode("utf-8")
    except UnicodeDecodeError:
        raise PackageRefused("SKILL.md is not text in UTF-8.") from None
    files: dict[str, bytes] = {}
    others: list[str] = []
    for name in found:
        inside = name.removeprefix(folder) if name.startswith(folder) else ""
        if name == head:
            continue
        if inside.split("/")[0] not in FOLDERS or "/" not in inside:
            others.append(name)
            continue
        files[inside] = content(name)
    package = read_skill_md(text, files)
    if folder and folder != package.name + "/":
        raise PackageRefused(
            f'The folder is named "{_plain(folder[:-1])}" and the skill "{package.name}": they have to be the same.'
        )
    if others:
        more = f" and {len(others) - 5} more" if len(others) > 5 else ""
        package.notes.append(
            f"Left out, not in {', '.join(f'{f}/' for f in FOLDERS)}: {_plain(', '.join(sorted(others)[:5]))}{more}."
        )
    return package


def package_name(skill: Mapping[str, Any]) -> str:
    """A name made here is cut to a length, which can leave a hyphen the format does not allow."""
    return str(skill["name"]).strip("-")


def skill_md(skill: Mapping[str, Any]) -> str:
    """SKILL.md for a stored skill, as ADK and any other reader of the format takes it."""
    extra = skill.get("extra") or {}
    label = skill.get("label") or title(skill["name"])
    front: dict[str, Any] = {
        "name": package_name(skill),
        # The format needs one, and skills written here before could go without.
        "description": (skill.get("description") or "").strip() or label,
        **{k: extra[k] for k in KEPT if k in extra and k != "metadata"},
        "metadata": {**(extra.get("metadata") or {}), "label": label},
    }
    head = yaml.safe_dump(front, sort_keys=False, allow_unicode=True, width=1000)
    return f"---\n{head}---\n\n{skill.get('instructions') or ''}\n"


def write_zip(skill: Mapping[str, Any], files: Mapping[str, bytes]) -> bytes:
    """The package, in its folder. The same skill always gives the same bytes."""
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for path, data in (("SKILL.md", skill_md(skill).encode()), *sorted(files.items())):
            info = zipfile.ZipInfo(f"{package_name(skill)}/{path}", (2020, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            z.writestr(info, data)
    return out.getvalue()
