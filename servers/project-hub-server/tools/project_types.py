"""Project type management — built-in and user-defined types."""
from __future__ import annotations

import datetime
import os
import re
import shutil
import stat
from pathlib import Path
from typing import Optional

import yaml

from .config import get_config

# Built-in types ship alongside the plugin
_BUILTIN_TYPES_ROOT = Path(__file__).parent.parent.parent.parent / "project-types"


def _get_user_types_root() -> Path:
    """Return ~/.project-hub/project-types/ (user-managed custom types)."""
    cfg = get_config()
    raw = cfg.get("project_types_root", str(Path.home() / ".project-hub" / "project-types"))
    return Path(raw).expanduser()


def _slugify(name: str) -> str:
    slug = name.lower().strip()
    slug = re.sub(r"[^\w\s-]", "", slug)
    slug = re.sub(r"[\s_-]+", "-", slug)
    return slug.strip("-")


def _type_dir(root: Path, name: str) -> Optional[Path]:
    """Return the folder of type ``name`` directly below ``root``, or None if the name is invalid.

    A valid name is a non-empty slug as create_project_type writes it. A slug holds no path
    separator and is never "." or "..", so the folder always sits directly in ``root``. A type
    folder the user linked in from elsewhere is followed when reading.
    """
    if not name or name != _slugify(name):
        return None
    return root / name


# Windows reparse tag of a directory junction; the stat module defines it only on Windows.
_IO_REPARSE_TAG_MOUNT_POINT = getattr(stat, "IO_REPARSE_TAG_MOUNT_POINT", 0xA0000003)


def _lstat(path: Path) -> os.stat_result:
    return os.lstat(path)


def _link_kind(path: Path) -> Optional[str]:
    """Return "symlink", "junction" (Windows directory junction) or None for anything else.

    A junction is recognised by its reparse tag, which os.lstat reports on every supported
    Python version (os.path.isjunction exists only from 3.12).
    """
    try:
        st = _lstat(path)
    except OSError:
        return None
    if stat.S_ISLNK(st.st_mode):
        return "symlink"
    if getattr(st, "st_reparse_tag", None) == _IO_REPARSE_TAG_MOUNT_POINT:
        return "junction"
    return None


def _read_type_meta(type_dir: Path) -> dict:
    """Read README.md frontmatter from a type directory."""
    readme = type_dir / "README.md"
    if not readme.exists():
        return {"name": type_dir.name, "label": type_dir.name, "description": ""}

    content = readme.read_text(encoding="utf-8")
    meta: dict = {"name": type_dir.name, "label": type_dir.name, "description": ""}

    if content.startswith("---"):
        lines = content.split("\n")
        end = next((i for i, ln in enumerate(lines[1:], 1) if ln.strip() == "---"), None)
        if end:
            for line in lines[1:end]:
                if ":" in line:
                    key, _, val = line.partition(":")
                    meta[key.strip()] = val.strip()

    return meta


def list_project_types() -> list[dict]:
    """List all available project types: built-in + custom (user-defined).

    Custom types override built-ins when names collide.
    Each entry includes a 'source' field: 'built-in' or 'custom'.
    """
    result: dict[str, dict] = {}

    if _BUILTIN_TYPES_ROOT.exists():
        for d in sorted(_BUILTIN_TYPES_ROOT.iterdir()):
            if d.is_dir():
                meta = _read_type_meta(d)
                result[d.name] = {**meta, "source": "built-in", "path": str(d)}

    user_root = _get_user_types_root()
    if user_root.exists():
        for d in sorted(user_root.iterdir()):
            if d.is_dir():
                meta = _read_type_meta(d)
                result[d.name] = {**meta, "source": "custom", "path": str(d)}

    return sorted(result.values(), key=lambda x: x["name"])


def get_project_type(name: str) -> Optional[dict]:
    """Get project type details. Checks user directory first, then built-ins.

    Returns None for a name that is not a type slug.
    """
    user_dir = _type_dir(_get_user_types_root(), name)
    builtin_dir = _type_dir(_BUILTIN_TYPES_ROOT, name)
    if user_dir is None or builtin_dir is None:
        return None

    if user_dir.is_dir():
        meta = _read_type_meta(user_dir)
        readme = user_dir / "README.md"
        return {
            **meta,
            "source": "custom",
            "path": str(user_dir),
            "readme": readme.read_text(encoding="utf-8") if readme.exists() else "",
        }

    if builtin_dir.is_dir():
        meta = _read_type_meta(builtin_dir)
        readme = builtin_dir / "README.md"
        return {
            **meta,
            "source": "built-in",
            "path": str(builtin_dir),
            "readme": readme.read_text(encoding="utf-8") if readme.exists() else "",
        }

    return None


def create_project_type(
    name: str,
    description: str = "",
    phases: Optional[list[str]] = None,
    contacts: Optional[list[str]] = None,
) -> dict:
    """Create a custom project type scaffold in ~/.project-hub/project-types/{name}/."""
    slug = _slugify(name)
    user_root = _get_user_types_root()
    type_dir = user_root / slug

    if type_dir.exists():
        return {"error": f"Project type '{slug}' already exists", "path": str(type_dir)}

    is_override = (_BUILTIN_TYPES_ROOT / slug).is_dir()

    type_dir.mkdir(parents=True, exist_ok=True)
    (type_dir / "knowledge").mkdir(exist_ok=True)

    phases_section = ""
    if phases:
        phases_section = "\n## Standard Phases\n\n" + "\n".join(
            f"{i + 1}. **{p}**" for i, p in enumerate(phases)
        )

    contacts_section = ""
    if contacts:
        contacts_section = "\n## Standard Contacts\n\n" + "\n".join(
            f"- {c}" for c in contacts
        )

    readme_content = f"""---
name: {slug}
label: {name}
description: {description}
---

# {name}
{phases_section}
{contacts_section}
""".strip() + "\n"

    (type_dir / "README.md").write_text(readme_content, encoding="utf-8")

    return {
        "name": slug,
        "label": name,
        "description": description,
        "source": "custom",
        "path": str(type_dir),
        "overrides_builtin": is_override,
        "created": True,
    }


def delete_project_type(name: str) -> dict:
    """Delete a custom project type.

    Deletes the custom folder first, so a custom type that overrides a built-in
    of the same name can be removed; the built-in then becomes active again.
    Refuses only when there is no custom folder and the name is a built-in. A name that is
    not a type slug is refused before anything is touched. A type folder the user linked in
    from elsewhere loses only the link; the folder it points to stays.
    """
    user_dir = _type_dir(_get_user_types_root(), name)
    builtin_dir = _type_dir(_BUILTIN_TYPES_ROOT, name)
    if user_dir is None or builtin_dir is None:
        return {"error": f"Invalid project type name '{name}' — use the type's slug, e.g. 'hr-onboarding'"}

    link_kind = _link_kind(user_dir)
    if link_kind is not None and user_dir.is_dir():
        if link_kind == "symlink":
            user_dir.unlink()
        else:
            os.rmdir(user_dir)  # removes a junction, never its target
        restored_builtin = builtin_dir.is_dir()
        return {"deleted": True, "name": name, "restored_builtin": restored_builtin}

    if user_dir.is_dir():
        shutil.rmtree(user_dir)
        restored_builtin = builtin_dir.is_dir()
        return {"deleted": True, "name": name, "restored_builtin": restored_builtin}

    if builtin_dir.is_dir():
        return {"error": f"Cannot delete built-in type '{name}' — only custom types can be removed"}

    return {"error": f"Custom type '{name}' not found"}


# ---------------------------------------------------------------------------
# Template support
# ---------------------------------------------------------------------------

def _coerce_str(value: object) -> str:
    """Coerce any scalar YAML-parsed value to a plain string."""
    if value is None:
        return ""
    if isinstance(value, datetime.date):
        return value.isoformat()
    return str(value)


def get_project_template(project_type: str) -> dict:
    """Return the template markdown for a project type.

    Checks user-defined types first, then built-ins.
    Falls back to the generic template when no specific template exists. A name that is not
    a type slug gets the generic template unchanged.
    """
    for root in [_get_user_types_root(), _BUILTIN_TYPES_ROOT]:
        type_dir = _type_dir(root, project_type)
        if type_dir is None:
            continue
        template_file = type_dir / "template.md"
        if template_file.is_file():
            return {
                "project_type": project_type,
                "template_content": template_file.read_text(encoding="utf-8"),
            }

    generic_template = _BUILTIN_TYPES_ROOT / "generic" / "template.md"
    if generic_template.exists():
        content = generic_template.read_text(encoding="utf-8")
        if _type_dir(_BUILTIN_TYPES_ROOT, project_type) is not None:
            content = re.sub(
                r"(?m)^project_type:\s*generic\s*$", f"project_type: {project_type}", content, count=1
            )
        return {
            "project_type": "generic",
            "template_content": content,
            "fallback": True,
        }

    return {"error": f"No template found for type '{project_type}'"}


def parse_project_template(content: str) -> dict:
    """Parse a filled-out project template and return its field values.

    Expects YAML frontmatter delimited by '---' markers.
    Date values are coerced to ISO-format strings.
    """
    content = content.strip()
    if not content.startswith("---"):
        return {"error": "No YAML frontmatter found — content must start with '---'"}

    lines = content.split("\n")
    end = next((i for i, ln in enumerate(lines[1:], 1) if ln.strip() == "---"), None)
    if end is None:
        return {"error": "Unclosed YAML frontmatter — missing closing '---'"}

    yaml_block = "\n".join(lines[1:end])
    try:
        data = yaml.safe_load(yaml_block) or {}
    except yaml.YAMLError as exc:
        return {"error": f"YAML parse error: {exc}"}

    for key, val in data.items():
        if isinstance(val, (list, dict)):
            return {"error": f"Field '{key}' contains a {type(val).__name__} value. All fields must be plain text."}

    return {k: _coerce_str(v) for k, v in data.items()}


def create_project_from_template(template_content: str = "", file_path: str = "") -> dict:
    """Create a project from a filled-out template.

    Accepts either the template as a string (template_content) or a path to
    a saved template file (file_path). Both must not be provided at once.
    """
    from tools.projects import create_project  # late import — avoids circular dependency

    if file_path:
        if not file_path.endswith(".md"):
            return {"error": "file_path must point to a .md file"}
        path = Path(file_path).expanduser()
        if not path.exists():
            return {"error": f"File not found: {file_path}"}
        template_content = path.read_text(encoding="utf-8")

    if not template_content:
        return {"error": "Either template_content or file_path is required"}

    fields = parse_project_template(template_content)
    if "error" in fields:
        return fields

    name = fields.get("name", "").strip()
    if not name:
        return {"error": "Field 'name' is required and cannot be empty"}

    project_type = fields.get("project_type", "generic").strip() or "generic"

    return create_project(
        name=name,
        project_type=project_type,
        description=fields.get("description", ""),
        market=fields.get("market", ""),
        products=fields.get("products", ""),
        phase=fields.get("phase", ""),
        go_live=fields.get("go_live", ""),
        budget=fields.get("budget", ""),
        notes=fields.get("notes", ""),
    )
