"""single_file.py — the read-only single-file export of the dashboard v2 page (proposal 2026-11-16-dashboard-v2,
§4.1, §4.6 Phase 3): `Dashboard/dashboard.html`, the file vault-app and the artifact publish.

The front end is plain ES modules (app/js/). A single file cannot import other files, so this module joins them
into one classic script: each module becomes a function scope that returns its exports, in dependency order;
`import {a, b as c} from "./x.js"` becomes `const {a, b: c} = __mods["x.js"];` and `import * as m from "./x.js"`
becomes `const m = __mods["x.js"];`. The modules are this project's own, written in that plain style (no default
exports, no re-exports, no dynamic import); anything else raises BundleError so the build reports it.

The page is marked read-only (`<html data-readonly>`): app.js then never shows a control that posts (answer
buttons, Done/Skip, the Add box, rebuild), and the Study page shows only "Study practice runs on the Mac only"
(study-engine-v3 §4.5: it reads /api/study, which exists only on the local server). The data is embedded as `<script type="application/json" id="vault-data">`. It never
contains Study data: `data.json` has none (README rule 2).
"""
from __future__ import annotations

import json
import re
from pathlib import Path


class BundleError(Exception):
    pass


_IMPORT_RE = re.compile(
    r'^import\s+(?:\{(?P<names>[^}]*)\}|\*\s+as\s+(?P<ns>[A-Za-z_$][\w$]*))\s+from\s+"(?P<path>[^"]+)";[ \t]*$',
    re.M | re.S)
_EXPORT_RE = re.compile(r"^export\s+(?:(async\s+)?function\*?\s+|const\s+|let\s+|class\s+)([A-Za-z_$][\w$]*)", re.M)
_OTHER_EXPORT_RE = re.compile(r"^export\s+(?!(?:async\s+)?function|const\s|let\s|class\s)", re.M)
_OTHER_IMPORT_RE = re.compile(r"^\s*import\b|\bimport\s*\(", re.M)


def _resolve(base: str, rel: str) -> str:
    if not rel.startswith("."):
        raise BundleError(f"{base}: only relative imports are supported ({rel!r})")
    parts = base.split("/")[:-1]
    for seg in rel.split("/"):
        if seg == "..":
            if not parts:
                raise BundleError(f"{base}: import {rel!r} leaves the js folder")
            parts.pop()
        elif seg not in (".", ""):
            parts.append(seg)
    return "/".join(parts)


def _convert(name: str, src: str) -> tuple[str, list[str], list[str]]:
    """(function body, its dependencies, its export names) for one module."""
    deps: list[str] = []

    def imp(m):
        path = _resolve(name, m.group("path"))
        deps.append(path)
        if m.group("ns"):
            return f'const {m.group("ns")} = __mods["{path}"];'
        pairs = []
        for item in m.group("names").split(","):
            item = item.strip()
            if not item:
                continue
            bits = item.split()
            if len(bits) == 3 and bits[1] == "as":
                pairs.append(f"{bits[0]}: {bits[2]}")
            elif len(bits) == 1:
                pairs.append(bits[0])
            else:
                raise BundleError(f"{name}: cannot read import item {item!r}")
        return f'const {{ {", ".join(pairs)} }} = __mods["{path}"];'

    body = _IMPORT_RE.sub(imp, src)
    if _OTHER_IMPORT_RE.search(body):
        raise BundleError(f"{name}: an import the bundler does not understand")
    if _OTHER_EXPORT_RE.search(body):
        raise BundleError(f"{name}: an export the bundler does not understand (default or re-export)")
    exports = [m.group(2) for m in _EXPORT_RE.finditer(body)]
    body = re.sub(r"^export\s+", "", body, flags=re.M)
    return body, deps, exports


def bundle(js_dir: Path, entry: str = "app.js") -> str:
    """One classic script holding every module reachable from `entry`, dependencies first."""
    modules: dict[str, tuple[str, list[str], list[str]]] = {}

    def load(name: str, stack: tuple = ()):
        if name in stack:
            raise BundleError(f"import cycle: {' -> '.join(stack + (name,))}")
        if name in modules:
            return
        path = js_dir / name
        if not path.is_file():
            raise BundleError(f"missing module {name}")
        modules[name] = _convert(name, path.read_text(encoding="utf-8"))
        for dep in modules[name][1]:
            load(dep, stack + (name,))

    load(entry)
    order: list[str] = []

    def visit(name: str):
        if name in order:
            return
        for dep in modules[name][1]:
            visit(dep)
        order.append(name)

    visit(entry)
    parts = ["(function () {", '"use strict";', "const __mods = {};"]
    for name in order:
        body, _deps, exports = modules[name]
        parts.append(f"// ---- {name}")
        parts.append(f'__mods["{name}"] = (function () {{\n{body}\nreturn {{ {", ".join(exports)} }};\n}})();')
    parts.append("})();")
    return "\n".join(parts)


def _script_safe(text: str) -> str:
    """Text placed inside <script> must not close it."""
    return re.sub(r"</(script)", r"<\\/\1", text, flags=re.I)


def render(app_dir: Path, data: dict) -> str:
    """The whole read-only page: index.html with its CSS, the bundled JS and the data inlined."""
    html = (app_dir / "index.html").read_text(encoding="utf-8")
    css = "\n".join((app_dir / "css" / n).read_text(encoding="utf-8") for n in ("tokens.css", "app.css"))
    js = bundle(app_dir / "js")
    blob = json.dumps(data, ensure_ascii=False, separators=(",", ":")).replace("<", "\\u003c")
    out = html.replace('<html lang="en">', '<html lang="en" data-readonly="true">', 1)
    out = re.sub(r'\s*<meta name="vault-token"[^>]*>', "", out)
    out = re.sub(r'\s*<link rel="stylesheet" href="css/tokens.css">\s*<link rel="stylesheet" href="css/app.css">',
                 "\n  <style>\n" + css.replace("</", "<\\/") + "\n  </style>", out)
    out = out.replace('<script type="module" src="js/app.js"></script>', "")
    out = out.replace("</body>",
                      '<script type="application/json" id="vault-data">' + blob + "</script>\n"
                      "<script>\n" + _script_safe(js) + "\n</script>\n</body>")
    if 'src="js/' in out or 'href="css/' in out or "__VAULT_TOKEN__" in out:
        raise BundleError("index.html changed shape: the single-file export would still load local files")
    return out
