"""
File-level Defold resource helpers (Python port of Fulviuus/defold-mcp).

Original implementation: https://github.com/Fulviuus/defold-mcp (TypeScript).

Provides:
- project file walking + resource type classification
- a tolerant protobuf text-format parser (for .collection, .go, .gui, ...)
- a Lua outline extractor (functions, go.property, requires, handled messages)
- game.project INI parsing/writing that preserves ordering and comments
- minimal valid file templates for resource creation
"""

from __future__ import annotations

import os
import re
import string
from pathlib import Path
from typing import Any, Iterator, Optional

_IDENT_CHARS = string.ascii_letters + string.digits + "_."
_DIGITS = "0123456789"


class ResourceError(RuntimeError):
    """Raised when a resource file cannot be parsed or created."""


# --------------------------------------------------------------------------- #
# Project file walking
# --------------------------------------------------------------------------- #
IGNORED_DIRS = {
    "build", ".internal", ".git", ".svn", ".hg", ".idea", ".vscode",
    "node_modules", "__pycache__", ".venv",
}

RESOURCE_TYPES: dict[str, str] = {
    "collection": "collection",
    "go": "game_object",
    "script": "script",
    "gui_script": "gui_script",
    "render_script": "render_script",
    "editor_script": "editor_script",
    "lua": "lua_module",
    "gui": "gui",
    "atlas": "atlas",
    "tilesource": "tilesource",
    "tilemap": "tilemap",
    "particlefx": "particlefx",
    "material": "material",
    "font": "font",
    "input_binding": "input_binding",
    "render": "render",
    "display_profiles": "display_profiles",
    "texture_profiles": "texture_profiles",
    "collisionobject": "collision_object",
    "factory": "factory",
    "collectionfactory": "collection_factory",
    "collectionproxy": "collection_proxy",
    "camera": "camera",
    "label": "label",
    "sprite": "sprite",
    "sound": "sound",
    "model": "model",
    "mesh": "mesh",
    "buffer": "buffer",
    "animationset": "animation_set",
    "gamepads": "gamepads",
    "appmanifest": "app_manifest",
    "vp": "vertex_program",
    "fp": "fragment_program",
    "cp": "compute_program",
    "glsl": "shader_include",
    "png": "image",
    "jpg": "image",
    "jpeg": "image",
    "tga": "image",
    "wav": "sound_data",
    "ogg": "sound_data",
    "opus": "sound_data",
    "ttf": "font_data",
    "otf": "font_data",
    "fnt": "font_data",
    "gltf": "model_data",
    "glb": "model_data",
    "dae": "model_data",
    "json": "json",
    "proto": "proto",
}

TEXT_RESOURCE_EXTS = {
    "collection", "go", "gui", "atlas", "tilesource", "tilemap", "particlefx",
    "material", "font", "input_binding", "render", "display_profiles",
    "texture_profiles", "collisionobject", "factory", "collectionfactory",
    "collectionproxy", "camera", "label", "sprite", "sound", "model", "mesh",
    "animationset", "gamepads", "script", "gui_script", "render_script",
    "editor_script", "lua", "appmanifest", "project", "vp", "fp", "cp", "glsl",
}


def resource_type_of(rel_path: str) -> str:
    base = Path(rel_path.replace("\\", "/")).name
    if base == "game.project":
        return "game_project"
    if base == "ext.manifest":
        return "extension_manifest"
    ext = base.rsplit(".", 1)[-1].lower() if "." in base else ""
    return RESOURCE_TYPES.get(ext, "other" if not ext else f"other (.{ext})")


def walk_files(root: "str | Path") -> Iterator[str]:
    """Yield project files as POSIX-style paths relative to ``root``."""
    root = Path(root)

    def _walk(d: Path, prefix: str) -> Iterator[str]:
        try:
            entries = sorted(d.iterdir())
        except (PermissionError, OSError):
            return
        for e in entries:
            rel = f"{prefix}{e.name}"
            if e.is_dir():
                if e.name in IGNORED_DIRS or e.name.startswith("."):
                    continue
                yield from _walk(e, rel + "/")
            elif e.is_file():
                if e.name == ".DS_Store":
                    continue
                yield rel

    yield from _walk(root, "")


def normalize_path(p: str) -> str:
    """Normalize a resource path: POSIX separators, single leading slash."""
    p = p.strip().replace("\\", "/")
    if not p.startswith("/"):
        p = "/" + p
    return p


def resolve_abs(root: "str | Path", rel: str) -> Path:
    """Resolve a normalized resource path against the project root.

    Raises ResourceError on path traversal outside the root.
    """
    root = Path(root).resolve()
    abs_path = (root / rel.lstrip("/")).resolve()
    if abs_path != root and root not in abs_path.parents:
        raise ResourceError(f"Path '{rel}' escapes the project root.")
    return abs_path


# --------------------------------------------------------------------------- #
# Protobuf text-format parser (tolerant)
# --------------------------------------------------------------------------- #
LUA_LIKE_EXTS = {"script", "gui_script", "render_script", "editor_script", "lua"}

_ESCAPES = {"n": 10, "t": 9, "r": 13, "b": 8, "f": 12, "v": 11, "a": 7,
            "\\": 92, "'": 39, '"': 34}
_HEX = "0123456789abcdefABCDEF"
_OCT = "01234567"


def _tokenize(text: str) -> list[tuple[str, str, int]]:
    tokens: list[tuple[str, str, int]] = []
    i, line, n = 0, 1, len(text)
    while i < n:
        c = text[i]
        if c == "\n":
            line += 1
            i += 1
            continue
        if c in " \t\r,;":
            i += 1
            continue
        if c == "#":
            while i < n and text[i] != "\n":
                i += 1
            continue
        if c in "{}:[]<>":
            tokens.append(("punct", c, line))
            i += 1
            continue
        if c in "\"'":
            quote = c
            i += 1
            out = bytearray()
            while i < n and text[i] != quote:
                ch = text[i]
                if ch == "\n":
                    raise ResourceError(f"Unterminated string literal at line {line}")
                if ch == "\\":
                    i += 1
                    if i >= n:
                        raise ResourceError(f"Unterminated string literal at line {line}")
                    esc = text[i]
                    if esc in _ESCAPES:
                        out.append(_ESCAPES[esc])
                        i += 1
                    elif esc in "xX":
                        i += 1
                        hexs = ""
                        while i < n and len(hexs) < 2 and text[i] in _HEX:
                            hexs += text[i]
                            i += 1
                        if not hexs:
                            raise ResourceError(f"Invalid \\x escape at line {line}")
                        out.append(int(hexs, 16))
                    elif esc in _OCT:
                        octs = ""
                        while i < n and len(octs) < 3 and text[i] in _OCT:
                            octs += text[i]
                            i += 1
                        out.append(int(octs, 8) & 0xFF)
                    else:
                        out.extend(esc.encode("utf-8"))
                        i += 1
                else:
                    out.extend(ch.encode("utf-8"))
                    i += 1
            if i >= n:
                raise ResourceError(f"Unterminated string literal at line {line}")
            i += 1  # closing quote
            tokens.append(("string", bytes(out).decode("utf-8", "replace"), line))
            continue
        if c in _DIGITS or c in "-+.":
            j = i
            if text[j] in "-+":
                j += 1
            body = ""
            while j < n and text[j] in _DIGITS + ".eE+-":
                if text[j] in "+-" and not (j > i and text[j - 1] in "eE"):
                    break
                body += text[j]
                j += 1
            num_text = text[i:j]
            if not body or not any(ch in _DIGITS for ch in num_text):
                raise ResourceError(f"Unexpected character '{c}' at line {line}")
            tokens.append(("number", num_text, line))
            i = j
            continue
        if (c.isascii() and c.isalpha()) or c == "_":
            j = i
            while j < n and text[j] in _IDENT_CHARS:
                j += 1
            tokens.append(("ident", text[i:j], line))
            i = j
            continue
        raise ResourceError(f"Unexpected character '{c}' at line {line}")
    return tokens


class _ProtoParser:
    def __init__(self, tokens: list[tuple[str, str, int]]) -> None:
        self.tokens = tokens
        self.pos = 0

    def peek(self) -> Optional[tuple[str, str, int]]:
        return self.tokens[self.pos] if self.pos < len(self.tokens) else None

    def _next(self) -> tuple[str, str, int]:
        if self.pos >= len(self.tokens):
            raise ResourceError("Unexpected end of file while parsing")
        t = self.tokens[self.pos]
        self.pos += 1
        return t

    def _expect(self, kind: str, value: Optional[str] = None) -> tuple[str, str, int]:
        t = self._next()
        if t[0] != kind or (value is not None and t[1] != value):
            raise ResourceError(
                f"Parse error at line {t[2]}: expected {value or kind}, got '{t[1]}'"
            )
        return t

    def parse_message(self, stop_at: Optional[str] = None) -> dict:
        node: dict[str, Any] = {}
        while True:
            t = self.peek()
            if t is None:
                if stop_at:
                    raise ResourceError("Unexpected end of file: unclosed message block")
                return node
            if stop_at and t[0] == "punct" and t[1] == stop_at:
                self._next()
                return node
            if t[0] != "ident":
                raise ResourceError(f"Parse error at line {t[2]}: expected field name, got '{t[1]}'")
            field = self._next()[1]
            after = self.peek()
            if after and after[0] == "punct" and after[1] in "{<":
                self._next()
                value = self.parse_message("}" if after[1] == "{" else ">")
            else:
                self._expect("punct", ":")
                value = self.parse_value()
            _assign(node, field, value)

    def parse_value(self) -> Any:
        t = self.peek()
        if t is None:
            raise ResourceError("Unexpected end of file while reading a value")
        if t[0] == "punct" and t[1] in "{<":
            self._next()
            return self.parse_message("}" if t[1] == "{" else ">")
        if t[0] == "punct" and t[1] == "[":
            self._next()
            items: list[Any] = []
            while True:
                p = self.peek()
                if p is None:
                    raise ResourceError("Unexpected end of file inside list value")
                if p[0] == "punct" and p[1] == "]":
                    self._next()
                    return items
                items.append(self.parse_value())
        if t[0] == "string":
            s = self._next()[1]
            while True:
                nxt = self.peek()
                if nxt and nxt[0] == "string":
                    s += self._next()[1]
                else:
                    return s
        if t[0] == "number":
            num_text = self._next()[1]
            if re.fullmatch(r"[+-]?\d+", num_text):
                return int(num_text)
            try:
                return float(num_text)
            except ValueError:
                return num_text
        # ident: bool or enum value
        val = self._next()[1]
        if val == "true":
            return True
        if val == "false":
            return False
        return val


def _assign(node: dict, field: str, value: Any) -> None:
    if field not in node:
        node[field] = value
    elif isinstance(node[field], list):
        node[field].append(value)
    else:
        node[field] = [node[field], value]


def parse_text_proto(text: str) -> dict:
    """Parse a Defold text-format resource into a plain dict."""
    return _ProtoParser(_tokenize(text)).parse_message()


_EMBEDDED_DATA_FIELDS = {"data"}


def parse_embedded_data(node: dict, depth: int) -> dict:
    """Recursively parse embedded ``data`` strings up to ``depth`` levels."""
    if depth <= 0:
        return node
    for key, value in list(node.items()):
        if key in _EMBEDDED_DATA_FIELDS and isinstance(value, str) and value.strip():
            try:
                node[key] = parse_embedded_data(parse_text_proto(value), depth - 1)
            except ResourceError:
                pass  # not text-proto content (e.g. embedded shader source)
        elif isinstance(value, list):
            for item in value:
                if isinstance(item, dict):
                    parse_embedded_data(item, depth)
            if key in _EMBEDDED_DATA_FIELDS:
                for idx, item in enumerate(value):
                    if isinstance(item, str) and item.strip():
                        try:
                            value[idx] = parse_embedded_data(parse_text_proto(item), depth - 1)
                        except ResourceError:
                            pass
        elif isinstance(value, dict):
            parse_embedded_data(value, depth)
    return node


# --------------------------------------------------------------------------- #
# Lua outline
# --------------------------------------------------------------------------- #
_FN_RE = re.compile(r"^\s*(local\s+)?function\s+([A-Za-z0-9_.:]+)\s*\(([^)]*)\)")
_ASSIGN_FN_RE = re.compile(r"^\s*(local\s+)?([A-Za-z0-9_.[\]\"']+)\s*=\s*function\s*\(([^)]*)\)")
_PROP_RE = re.compile(r"go\.property\s*\(\s*[\"']([^\"']+)[\"']\s*,\s*([^)]*)\)")
_REQUIRE_RE = re.compile(r"require\s*\(?\s*[\"']([^\"']+)[\"']\s*\)?")
_HASH_CMP_RE = re.compile(r"message_id\s*==\s*hash\s*\(\s*[\"']([^\"']+)[\"']\s*\)")


def outline_lua(resource_path: str, text: str) -> dict:
    functions: list[dict] = []
    properties: list[dict] = []
    requires: list[str] = []
    messages: list[str] = []
    lines = text.splitlines()
    for i, line in enumerate(lines, start=1):
        m = _FN_RE.match(line)
        if m:
            functions.append({"name": m.group(2), "params": m.group(3).strip(),
                              "line": i, "local": bool(m.group(1))})
            continue
        m = _ASSIGN_FN_RE.match(line)
        if m:
            functions.append({"name": m.group(2), "params": m.group(3).strip(),
                              "line": i, "local": bool(m.group(1))})
        m = _PROP_RE.search(line)
        if m:
            properties.append({"name": m.group(1), "default": m.group(2).strip(), "line": i})
        for r in _REQUIRE_RE.finditer(line):
            if r.group(1) not in requires:
                requires.append(r.group(1))
        for h in _HASH_CMP_RE.finditer(line):
            if h.group(1) not in messages:
                messages.append(h.group(1))
    return {
        "kind": "lua_outline",
        "path": resource_path,
        "line_count": len(lines),
        "functions": functions,
        "go_properties": properties,
        "requires": requires,
        "messages_handled": messages,
    }


# --------------------------------------------------------------------------- #
# game.project INI (order/comment preserving)
# --------------------------------------------------------------------------- #
class IniFile:
    def __init__(self, lines: list[dict], eol: str, trailing_newline: bool) -> None:
        self.lines = lines
        self.eol = eol
        self.trailing_newline = trailing_newline


def parse_ini(text: str) -> IniFile:
    eol = "\r\n" if "\r\n" in text else "\n"
    trailing_newline = text.endswith("\n") or text == ""
    raw_lines = re.split(r"\r?\n", text)
    if trailing_newline and raw_lines and raw_lines[-1] == "":
        raw_lines.pop()
    lines: list[dict] = []
    current_section: Optional[str] = None
    for raw in raw_lines:
        trimmed = raw.strip()
        if trimmed == "":
            lines.append({"raw": raw, "type": "blank", "section": current_section})
        elif trimmed.startswith(";") or trimmed.startswith("#"):
            lines.append({"raw": raw, "type": "comment", "section": current_section})
        elif trimmed.startswith("[") and trimmed.endswith("]"):
            current_section = trimmed[1:-1].strip()
            lines.append({"raw": raw, "type": "section", "section": current_section})
        else:
            eq = raw.find("=")
            if eq > 0:
                key = raw[:eq].strip()
                value = raw[eq + 1:].strip()
                lines.append({"raw": raw, "type": "kv", "section": current_section,
                              "key": key, "value": value})
            else:
                lines.append({"raw": raw, "type": "other", "section": current_section})
    return IniFile(lines, eol, trailing_newline)


def serialize_ini(ini: IniFile) -> str:
    out = ini.eol.join(l["raw"] for l in ini.lines)
    if ini.trailing_newline and out != "":
        out += ini.eol
    return out


def ini_sections(ini: IniFile) -> list[str]:
    seen: list[str] = []
    for l in ini.lines:
        if l["type"] == "section" and l["section"] is not None and l["section"] not in seen:
            seen.append(l["section"])
    return seen


def ini_get(ini: IniFile, section: str, key: str) -> Optional[str]:
    found: Optional[str] = None
    for l in ini.lines:
        if l["type"] == "kv" and l["section"] == section and l["key"] == key:
            found = l["value"]
    return found


def ini_get_section(ini: IniFile, section: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for l in ini.lines:
        if l["type"] == "kv" and l["section"] == section and l["key"] is not None:
            out[l["key"]] = l["value"]
    return out


def _section_end_index(ini: IniFile, section: str) -> Optional[int]:
    last: Optional[int] = None
    for i, l in enumerate(ini.lines):
        if l["section"] == section and l["type"] != "blank":
            last = i
    return None if last is None else last + 1


def ini_set(ini: IniFile, section: str, key: str, value: str) -> None:
    for i in range(len(ini.lines) - 1, -1, -1):
        l = ini.lines[i]
        if l["type"] == "kv" and l["section"] == section and l["key"] == key:
            ini.lines[i] = {"raw": f"{key} = {value}", "type": "kv",
                            "section": section, "key": key, "value": value}
            return
    insert_at = _section_end_index(ini, section)
    kv_line = {"raw": f"{key} = {value}", "type": "kv", "section": section,
               "key": key, "value": value}
    if insert_at is None:
        if ini.lines and ini.lines[-1]["type"] != "blank":
            ini.lines.append({"raw": "", "type": "blank", "section": None})
        ini.lines.append({"raw": f"[{section}]", "type": "section", "section": section})
        ini.lines.append(kv_line)
    else:
        ini.lines.insert(insert_at, kv_line)


def ini_remove(ini: IniFile, section: str, key: str) -> bool:
    removed = False
    for i in range(len(ini.lines) - 1, -1, -1):
        l = ini.lines[i]
        if l["type"] == "kv" and l["section"] == section and l["key"] == key:
            ini.lines.pop(i)
            removed = True
    if removed and not any(
        l["section"] == section and l["type"] not in ("blank", "section")
        for l in ini.lines
    ):
        # Section is now keyless: drop its header (and one preceding blank)
        # so a set/remove round-trip leaves the file untouched.
        for i in range(len(ini.lines) - 1, -1, -1):
            l = ini.lines[i]
            if l["type"] == "section" and l["section"] == section:
                ini.lines.pop(i)
                if i > 0 and ini.lines[i - 1]["type"] == "blank":
                    ini.lines.pop(i - 1)
                elif i < len(ini.lines) and ini.lines[i]["type"] == "blank":
                    ini.lines.pop(i)
                break
    return removed


# --------------------------------------------------------------------------- #
# Templates for resource creation
# --------------------------------------------------------------------------- #
SCRIPT_TEMPLATE = """function init(self)
\t-- Add initialization code here
\t-- Learn more: https://defold.com/manuals/script/
end

function final(self)
\t-- Add finalization code here
end

function update(self, dt)
\t-- Add update code here
end

function fixed_update(self, dt)
\t-- This function is called if 'Fixed Update Frequency' is enabled in the Engine section of game.project
end

function on_message(self, message_id, message, sender)
\t-- Add message-handling code here
end

function on_input(self, action_id, action)
\t-- Add input-handling code here
end

function on_reload(self)
\t-- Add reload-handling code here (called when the script is hot-reloaded)
end
"""

GUI_SCRIPT_TEMPLATE = """function init(self)
\t-- Add initialization code here
end

function final(self)
\t-- Add finalization code here
end

function update(self, dt)
\t-- Add update code here
end

function on_message(self, message_id, message, sender)
\t-- Add message-handling code here
end

function on_input(self, action_id, action)
\t-- Add input-handling code here
end

function on_reload(self)
\t-- Add reload-handling code here
end
"""

RENDER_SCRIPT_TEMPLATE = """-- Minimal render script stub.
-- The default Defold render pipeline lives at /builtins/render/default.render_script;
-- copy it as a starting point for real projects (see https://defold.com/manuals/render/).

function init(self)
\tself.clear_color = vmath.vector4(0, 0, 0, 1)
end

function update(self)
\trender.set_depth_mask(true)
\trender.clear({
\t\t[graphics.BUFFER_TYPE_COLOR0_BIT] = self.clear_color,
\t\t[graphics.BUFFER_TYPE_DEPTH_BIT] = 1,
\t\t[graphics.BUFFER_TYPE_STENCIL_BIT] = 0,
\t})
end

function on_message(self, message_id, message)
end
"""

LUA_TEMPLATE = """local M = {}

return M
"""

GO_TEMPLATE = ""

COLLECTION_TEMPLATE = """name: "default"
scale_along_z: 0
"""

GUI_TEMPLATE = """script: ""
material: "/builtins/materials/gui.material"
adjust_reference: ADJUST_REFERENCE_PARENT
"""

ATLAS_TEMPLATE = """margin: 0
extrude_borders: 2
inner_padding: 0
"""

INPUT_BINDING_TEMPLATE = """key_trigger {
  input: KEY_SPACE
  action: "jump"
}
mouse_trigger {
  input: MOUSE_BUTTON_1
  action: "touch"
}
"""

TEMPLATES: dict[str, str] = {
    "script": SCRIPT_TEMPLATE,
    "gui_script": GUI_SCRIPT_TEMPLATE,
    "render_script": RENDER_SCRIPT_TEMPLATE,
    "lua": LUA_TEMPLATE,
    "go": GO_TEMPLATE,
    "collection": COLLECTION_TEMPLATE,
    "gui": GUI_TEMPLATE,
    "atlas": ATLAS_TEMPLATE,
    "input_binding": INPUT_BINDING_TEMPLATE,
}

TEMPLATE_EXTENSIONS: dict[str, str] = {
    t: "." + t for t in TEMPLATES
}

# game.project keys that store COMPILED resource paths (trailing "c").
COMPILED_RESOURCE_SETTINGS: dict[str, str] = {
    "bootstrap.main_collection": ".collection",
    "bootstrap.render": ".render",
    "bootstrap.debug_init_script": ".lua",
    "input.game_binding": ".input_binding",
    "input.gamepads": ".gamepads",
    "display.display_profiles": ".display_profiles",
}


def template_type_from_path(p: str) -> Optional[str]:
    lower = p.lower()
    for t, ext in TEMPLATE_EXTENSIONS.items():
        if lower.endswith(ext):
            return t
    return None