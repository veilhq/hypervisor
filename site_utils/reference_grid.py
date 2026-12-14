"""Reference sheet grid: one copyable tile per table row or shell command.

Parses each markdown sheet in reference/ into entries grouped by sheet and
section. Prose-heavy sheets collapse into a single tile linking to the doc.
"""

import re
from html import escape as html_escape
from pathlib import PurePosixPath

from .config import HYPERSPACE_ROOT
from .file_utils import read_md, get_title

# Column whose cell is the copy value, in priority order.
_VALUE_COLUMNS = ("named", "pattern", "flag", "code", "char", "character")
# Columns shown as a glyph beside the value rather than as a detail line.
_GLYPH_COLUMNS = ("char", "character")
_DESC_COLUMNS = ("description", "meaning", "matches", "purpose", "effect", "use case", "scenario", "likely cause")
# Columns holding a way to write the entry, mapped to the label shown on each copy target.
_CODE_COLUMNS = {"alt code": "", "named": "", "numeric": "", "python": "py", "javascript": "js"}
# Key column widths (in characters) a section snaps to; longer keys stack above the text.
_KEY_WIDTHS = ((4, "is-key-sm"), (8, "is-key-md"), (14, "is-key-lg"))
_EMPTY_CELLS = ("-", "\u2013", "\u2014")
_SHELL_FENCES = ("bash", "sh", "shell", "powershell", "ps1")

_CELL_SPLIT = re.compile(r"(?<!\\)\|")
_SEPARATOR_ROW = re.compile(r"^\|?\s*:?-{2,}")
_TRAILING_COMMENT = re.compile(r"\s{2,}#\s?")
_LINK = re.compile(r"\[([^\]]+)\]\([^)]+\)")


def _clean_cell(cell):
    text = cell.strip().replace("\\|", "|")
    text = _LINK.sub(r"\1", text)
    text = text.replace("**", "")
    if len(text) >= 2 and text.startswith("`") and text.endswith("`"):
        text = text[1:-1]
    return text.replace("`", "")


def _split_row(line):
    body = line.strip()
    if body.startswith("|"):
        body = body[1:]
    if body.endswith("|") and not body.endswith("\\|"):
        body = body[:-1]
    return [_clean_cell(c) for c in _CELL_SPLIT.split(body)]


def _row_entry(headers, cells):
    keys = [h.lower() for h in headers]
    # A lone dash means "none", except where the column holds the character itself.
    cells = ["" if c in _EMPTY_CELLS and keys[i] not in _GLYPH_COLUMNS else c for i, c in enumerate(cells)]
    value_idx = next((keys.index(k) for k in _VALUE_COLUMNS if k in keys and cells[keys.index(k)]), None)
    if value_idx is None:
        value_idx = next((i for i, c in enumerate(cells) if c), None)
    if value_idx is None:
        return None
    glyph = cells[value_idx] if keys[value_idx] in _GLYPH_COLUMNS else ""
    title = ""
    rest = []
    codes = []
    for i, cell in enumerate(cells):
        if not cell:
            continue
        if keys[i] in _CODE_COLUMNS:
            label = _CODE_COLUMNS[keys[i]]
            for part in cell.split(" / "):
                # Alt codes copy as the digits typed on the numpad.
                copy = re.sub(r"\D", "", part) if keys[i] == "alt code" else part
                codes.append((part, copy, label))
            continue
        if i == value_idx:
            continue
        if keys[i] in _GLYPH_COLUMNS:
            glyph = cell
        elif keys[i] == "name":
            title = cell
        elif cell.split(" ")[0].lower() in ("yes", "no"):
            # A bare yes/no only reads with its column name.
            rest.append((keys[i], f"{headers[i].rstrip('?')}: {cell}"))
        else:
            rest.append((keys[i], cell))
    # A named description column reads as prose; the remaining cells are codes.
    desc_idx = next((i for k in _DESC_COLUMNS for i, (key, _) in enumerate(rest) if key == k), len(rest) - 1)
    desc = rest.pop(desc_idx)[1] if rest else ""
    if codes and not glyph and not title:
        # Without a glyph the key cell names the entry; its codes are what gets copied.
        if keys[value_idx] in _CODE_COLUMNS:
            title, desc = desc, ""
        else:
            title = cells[value_idx]
    return {"value": glyph or cells[value_idx], "glyph": glyph, "title": title, "desc": desc,
            "meta": [cell for _, cell in rest], "codes": codes}


def parse_sheet(md_text):
    """Return (sections, prose_lines) for one reference sheet.

    sections is a list of (heading, [entry, ...]) in document order.
    """
    sections = []
    current = None
    heading = ""
    headers = None
    fence = None
    last_comment = ""
    prose_lines = 0
    past_meta = False

    def target():
        nonlocal current
        if current is None or current[0] != heading:
            current = (heading, [])
            sections.append(current)
        return current[1]

    for raw in md_text.splitlines():
        line = raw.rstrip()
        stripped = line.strip()

        if fence is not None:
            if stripped.startswith("```"):
                fence = None
                continue
            if fence not in _SHELL_FENCES or not stripped:
                continue
            if stripped.startswith("#"):
                last_comment = stripped.lstrip("#").strip()
                continue
            parts = _TRAILING_COMMENT.split(stripped, maxsplit=1)
            desc = parts[1].strip() if len(parts) > 1 else last_comment
            target().append({"value": parts[0].strip(), "glyph": "", "title": "", "desc": desc,
                             "meta": [], "codes": [], "command": True})
            continue

        if stripped.startswith("```"):
            fence = stripped[3:].strip().lower()
            last_comment = ""
            headers = None
            continue
        if stripped.startswith("#"):
            level = len(stripped) - len(stripped.lstrip("#"))
            if level >= 2:
                heading = stripped[level:].strip()
            headers = None
            continue
        if stripped == "---":
            past_meta = True
            headers = None
            continue
        if stripped.startswith("|"):
            if _SEPARATOR_ROW.match(stripped):
                continue
            cells = _split_row(stripped)
            if headers is None:
                headers = cells
                continue
            cells = (cells + [""] * len(headers))[:len(headers)]
            entry = _row_entry(headers, cells)
            if entry:
                target().append(entry)
            continue
        headers = None
        if past_meta and stripped:
            prose_lines += 1

    return [s for s in sections if s[1]], prose_lines


def _search_text(*parts):
    return html_escape(" ".join(p for p in parts if p).lower(), quote=True)


def _render_codes(entry):
    """Each way to type a glyph as its own copy target."""
    out = ['<span class="ref-tile-codes">']
    for text, copy, label in entry["codes"]:
        if text == entry["glyph"]:
            continue
        label_html = f'<span class="ref-code-label">{label}</span>' if label else ""
        out.append(
            f'<button type="button" class="ref-code" data-copy="{html_escape(copy, quote=True)}">'
            f'{label_html}{html_escape(text)}</button>'
        )
    out.append('</span>')
    return "".join(out)


def _render_entry(entry, search_context):
    value, glyph = entry["value"], entry["glyph"]
    key = glyph or value
    meta = entry["meta"]
    codes_text = " ".join(c[0] for c in entry["codes"])
    search = _search_text(value, entry["title"], entry["desc"], " ".join(meta), codes_text, search_context)
    copy = html_escape(value, quote=True)

    if glyph:
        # Glyph tile: the tile copies the character, each code copies itself.
        out = [f'<div class="ref-tile ref-glyph-tile" data-copy="{copy}" data-search="{search}">']
        out.append(f'<button type="button" class="ref-tile-key is-glyph" data-copy="{copy}"'
                   f' aria-label="Copy {html_escape(entry["desc"] or value, quote=True)}">{html_escape(key)}</button>')
        close = '</span></div>'
    elif entry["codes"]:
        # Named entry: no single value, only its codes copy.
        out = [f'<div class="ref-tile is-named" data-search="{search}">']
        close = '</span></div>'
    else:
        out = [f'<button type="button" class="ref-tile" data-copy="{copy}" data-search="{search}">']
        out.append(f'<span class="ref-tile-key">{html_escape(key)}</span>')
        close = '</span></button>'

    out.append('<span class="ref-tile-body">')
    if entry["title"]:
        out.append(f'<span class="ref-tile-title">{html_escape(entry["title"])}</span>')
    if entry["desc"]:
        out.append(f'<span class="ref-tile-desc">{html_escape(entry["desc"])}</span>')
    if meta:
        out.append('<span class="ref-tile-meta">')
        out.extend(f'<span>{html_escape(m)}</span>' for m in meta)
        out.append('</span>')
    if entry["codes"]:
        out.append(_render_codes(entry))
    out.append(close)
    return "".join(out)


def _sheet_description(md_text):
    for line in md_text.splitlines()[1:]:
        stripped = line.strip()
        if not stripped:
            continue
        if stripped.startswith(("-", "#", "|", "```")):
            return ""
        return stripped
    return ""


def _is_glyph_sheet(sections):
    entries = [e for _, es in sections for e in es]
    return bool(entries) and sum(1 for e in entries if e["glyph"]) * 2 >= len(entries)


def _grid_class(entries):
    """Grid layout for a section; plain rows share one key width so their text aligns."""
    if all(e.get("command") for e in entries):
        return "ref-tiles is-commands"
    if all(e["glyph"] for e in entries):
        return "ref-tiles is-glyphs"
    keys = [len(e["value"]) for e in entries if not e["glyph"] and not (e["codes"] and e["title"])]
    longest = max(keys, default=0)
    width = next((cls for limit, cls in _KEY_WIDTHS if longest <= limit), "is-stacked")
    return f"ref-tiles is-rows {width}"


def _merge_glyph_sheets(glyph_sheets):
    """Fold glyph sheets into one set of sections, one entry per character.

    Sections merge on their first word ("Math and Operators" + "Math and Logic"
    become "Math"); an entry keeps the section it first appeared in.
    """
    by_key = {}
    sections = {}
    for sheet_title, sheet_sections in glyph_sheets:
        for heading, entries in sheet_sections:
            word = heading.split(" ")[0].lower()
            sec = sections.setdefault(word, {"headings": [], "entries": []})
            if heading not in sec["headings"]:
                sec["headings"].append(heading)
            for e in entries:
                key = e["glyph"] or e["value"]
                if key in by_key:
                    merged = by_key[key]
                    seen = {c[0] for c in merged["codes"]}
                    merged["codes"].extend(c for c in e["codes"] if c[0] not in seen)
                    merged["desc"] = merged["desc"] or e["desc"]
                    merged["context"].append(f"{heading} {sheet_title}")
                    continue
                merged = dict(e, codes=list(e["codes"]), context=[f"{heading} {sheet_title}"])
                by_key[key] = merged
                sec["entries"].append(merged)
    result = []
    for word, sec in sections.items():
        if not sec["entries"]:
            continue
        label = sec["headings"][0] if len(sec["headings"]) == 1 else word.capitalize()
        result.append((label, sec["entries"]))
    return result


def _render_group(html, title, href, sections, sheet_title_for_search):
    count = sum(len(es) for _, es in sections)
    html.append('<section class="ref-sheet" data-ref-group>')
    title_html = f'<a href="{href}">{html_escape(title)}</a>' if href else html_escape(title)
    html.append(f'<div class="ref-sheet-title">{title_html}<span class="ref-sheet-count">{count}</span></div>')
    for section, entries in sections:
        grid_cls = _grid_class(entries)
        html.append('<div class="ref-section" data-ref-group>')
        if section:
            html.append(f'<div class="ref-section-title">{html_escape(section)}</div>')
        html.append(f'<div class="{grid_cls}">')
        for e in entries:
            context = " ".join(e.get("context", [])) or f"{section} {sheet_title_for_search}"
            html.append(_render_entry(e, context))
        html.append('</div></div>')
    html.append('</section>')


def render_reference_grid(files, dir_prefix):
    """Render the search field and grouped tile grids for a reference directory."""
    sheets = []
    for rel in sorted(files, key=lambda r: str(r).replace("\\", "/")):
        rel_posix = str(rel).replace("\\", "/")
        if PurePosixPath(rel_posix).parent.as_posix() != dir_prefix:
            continue
        name = PurePosixPath(rel_posix).name
        if not name.endswith(".md") or name.startswith("_"):
            continue
        sheets.append(rel_posix)

    html = ['<div class="ref-grid" data-ref-grid>']
    html.append('<div class="ref-grid-search">')
    html.append('<i data-lucide="search" class="ref-grid-search-icon"></i>')
    html.append(
        '<input type="search" class="form-input ref-grid-input" placeholder="search reference"'
        ' aria-label="Search reference sheets" spellcheck="false" autocomplete="off" data-ref-search>'
    )
    html.append('</div>')

    # Each group is (title, href, sections); glyph sheets share one slot.
    groups = []
    glyph_sheets = []
    docs = []
    for rel_posix in sheets:
        md_text = read_md(HYPERSPACE_ROOT / rel_posix)
        stem = PurePosixPath(rel_posix).stem
        title = get_title(md_text, stem)
        href = f"/{dir_prefix}/{stem}/index.html"
        sections, prose_lines = parse_sheet(md_text)
        entry_count = sum(len(entries) for _, entries in sections)

        if prose_lines > entry_count:
            docs.append((title, href, _sheet_description(md_text)))
        elif _is_glyph_sheet(sections):
            if not glyph_sheets:
                groups.append("glyphs")
            glyph_sheets.append((title, sections))
        else:
            groups.append((title, href, sections))

    for group in groups:
        if group == "glyphs":
            _render_group(html, "Glyphs", None, _merge_glyph_sheets(glyph_sheets), "glyphs")
        else:
            _render_group(html, group[0], group[1], group[2], group[0])

    if docs:
        html.append('<section class="ref-sheet" data-ref-group>')
        html.append('<div class="ref-sheet-title">Documents</div>')
        html.append('<div class="ref-tiles">')
        for title, href, desc in docs:
            html.append(
                f'<a class="ref-tile ref-tile-doc" href="{href}" data-search="{_search_text(title, desc)}">'
                f'<span class="ref-tile-key"><i data-lucide="file-text" class="ref-tile-icon"></i></span>'
                f'<span class="ref-tile-body"><span class="ref-tile-title">{html_escape(title)}</span>'
            )
            if desc:
                html.append(f'<span class="ref-tile-desc">{html_escape(desc)}</span>')
            html.append('</span></a>')
        html.append('</div></section>')

    html.append('<p class="empty-msg ref-grid-empty" data-ref-empty hidden>No reference entries match.</p>')
    html.append('</div>')
    return "\n".join(html)
