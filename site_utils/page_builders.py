"""Page builders - homepage, pinboard, utility pages, learn section.

All builders now output content fragments (JSON) for the SPA shell architecture.
"""

import shutil
import json
import re
import html
from datetime import datetime

from .config import HYPERSPACE_ROOT, OUTPUT_DIR, SKIP_DIRS, humanize
from .file_utils import get_title, nice_name, read_md
from .markdown_processing import render_markdown
from .directory_index import generate_home_content
from .fragment import build_fragment, write_fragment

_HYPERVISOR_DIR = OUTPUT_DIR.parent
UTILITIES_DIR = _HYPERVISOR_DIR / "utilities"
LEARN_DIR = _HYPERVISOR_DIR / "learn"
ASSETS_DIR = _HYPERVISOR_DIR / "assets"


def build_homepage(files, all_dirs, build_id, recent_paths=None, util_count=0):
    """Generate the site homepage as a content fragment."""
    page_count = len(files) + len(all_dirs) + 1 + util_count
    build_stats = {
        "files": len(files),
        "pages": page_count,
        "indexes": len(all_dirs),
        "output": str(OUTPUT_DIR),
        "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }
    home_content = generate_home_content(files, build_stats, recent_paths=recent_paths)

    fragment = build_fragment(
        home_content, "Hypervisor", "",
        page_type="home", source_path="",
    )
    fragment_path = OUTPUT_DIR / "content" / "home.json"
    write_fragment(fragment, fragment_path)


def build_404_page(build_id):
    """Generate a 404 Not Found content fragment."""
    content_html = """\
<div class="not-found">
  <p class="not-found-msg">
    :you aren't supposed to be here
  </p>
</div>"""
    fragment = build_fragment(
        content_html, "404 Not Found", "404",
        page_type="utility", source_path="404",
    )
    fragment_path = OUTPUT_DIR / "content" / "404.json"
    write_fragment(fragment, fragment_path)


def _inject_health_data(html_content: str) -> str:
    """Replace __HEALTH_DATA__ placeholder with live analytics JSON."""
    import json
    try:
        from hv_mcp.index import rebuild_index
        from hv_mcp.analytics import health_report, stale_documents, tag_analytics

        # Ensure index is current (may already be built by the main build)
        rebuild_index()

        data = {
            "health": health_report(),
            "stale": stale_documents(days=30),
            "tags": tag_analytics(),
            "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M"),
        }
        return html_content.replace("__HEALTH_DATA__", json.dumps(data, ensure_ascii=False))
    except Exception:
        # Fallback: inject empty data so the page doesn't break
        fallback = json.dumps({
            "health": {"current": {"total": 0, "valid": 0, "violations": 0}, "previous": None, "trend": "unknown", "docs_added_since_last": 0, "top_remaining_issues": [], "by_directory": {}},
            "stale": {"threshold_days": 30, "total_stale": 0},
            "tags": {"summary": {"total_tags_in_registry": 0, "tags_actively_used": 0, "total_documents": 0, "avg_tags_per_doc": 0}, "co_occurrence": [], "underused": [], "merge_candidates": [], "orphaned_tags": []},
            "timestamp": "build error",
        })
        return html_content.replace("__HEALTH_DATA__", fallback)


def _parse_skill_frontmatter(text: str):
    """Extract name and description from a SKILL.md YAML frontmatter block.

    Returns (name, description). Falls back to empty strings when a field
    is absent so the caller can substitute a sensible default.
    """
    name, description = "", ""
    if not text.startswith("---"):
        return name, description
    end = text.find("\n---", 3)
    if end == -1:
        return name, description
    block = text[3:end]
    key = None
    for line in block.splitlines():
        if line.startswith("name:"):
            name = line.split(":", 1)[1].strip()
            key = None
        elif line.startswith("description:"):
            description = line.split(":", 1)[1].strip()
            key = "description"
        elif key == "description" and line.startswith((" ", "\t")):
            # Folded/continued description line.
            description += " " + line.strip()
        else:
            key = None
    return name, description


def _parse_routing_triggers(routing_path):
    """Map skill slug -> 'When about to...' trigger phrase from the routing table.

    Reads the markdown table in global-tool-routing.md. Absent file or rows
    yield an empty map; each skill degrades to its own description.
    """
    import re
    triggers = {}
    if not routing_path.exists():
        return triggers
    try:
        text = routing_path.read_text(encoding="utf-8")
    except OSError:
        return triggers
    # Rows look like: | When about to... | `.kiro/skills/<slug>/SKILL.md` |
    row_re = re.compile(r"\|(.+?)\|.*?\.kiro/skills/([\w-]+)/SKILL\.md")
    for line in text.splitlines():
        m = row_re.search(line)
        if m:
            phrase = m.group(1).strip()
            slug = m.group(2).strip()
            triggers[slug] = phrase
    return triggers


def _inject_skills_data(html_content: str) -> str:
    """Replace __SKILLS_DATA__ with the Kiro skill set read from .kiro/skills/.

    Each skill contributes its frontmatter name/description, a section
    outline (H2/H3 headings), reference-file count, and a routing trigger
    phrase. The content root is HYPERSPACE_ROOT.parent, so .kiro sits at
    HYPERSPACE_ROOT.parent / '.kiro'.
    """
    import json
    import re

    project_root = HYPERSPACE_ROOT.parent
    skills_dir = project_root / ".kiro" / "skills"
    routing_path = project_root / ".kiro" / "steering" / "global-tool-routing.md"

    triggers = _parse_routing_triggers(routing_path)
    skills = []

    if skills_dir.exists():
        for skill_dir in sorted(p for p in skills_dir.iterdir() if p.is_dir()):
            skill_file = skill_dir / "SKILL.md"
            if not skill_file.is_file():
                continue
            try:
                text = skill_file.read_text(encoding="utf-8")
            except OSError:
                continue

            name, description = _parse_skill_frontmatter(text)
            slug = skill_dir.name
            if not name:
                name = slug

            # Section outline: H2/H3 headings after the frontmatter.
            body_start = text.find("\n---", 3)
            body = text[body_start + 4:] if body_start != -1 else text
            sections = []
            for line in body.splitlines():
                if line.startswith("## "):
                    sections.append({"level": 2, "title": line[3:].strip()})
                elif line.startswith("### "):
                    sections.append({"level": 3, "title": line[4:].strip()})

            # Reference files (deeper docs the skill points to).
            refs_dir = skill_dir / "references"
            references = []
            if refs_dir.is_dir():
                references = sorted(
                    f.name for f in refs_dir.glob("*.md") if f.is_file()
                )

            word_count = len(re.findall(r"\w+", body))

            skills.append({
                "slug": slug,
                "name": name,
                "description": description,
                "trigger": triggers.get(slug, ""),
                "sections": sections,
                "references": references,
                "word_count": word_count,
            })

    data = {
        "skills": skills,
        "count": len(skills),
        "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M"),
    }
    return html_content.replace("__SKILLS_DATA__", json.dumps(data, ensure_ascii=False))


def _inject_roadmap_data(html_content: str) -> str:
    """Replace __ROADMAP_DATA__ with the roadmap lanes, milestones, and gates JSON."""
    from .roadmap_data import build_roadmap_data

    data = build_roadmap_data(HYPERSPACE_ROOT)
    # Escape "</" so doc text cannot close the page's script element.
    payload = json.dumps(data, ensure_ascii=True).replace("</", "<\\/")
    return html_content.replace("__ROADMAP_DATA__", payload)


def _wrap_utility_scaffold(body_html, name, icon, description=""):
    """Wrap a utility page's body in the shared settings-page layout.

    Produces the settings page head (display title, optional description as
    the hint) with the page body directly below it, so utilities and settings
    views share one page vocabulary. Utility bodies place their own
    .settings-panel cards (or wider grids) under the head.

    Args:
        body_html: The utility's own inner markup.
        name: Display title for the page head.
        icon: Lucide icon name (kept for the nav manifest; the head is text-only).
        description: Optional one-line description under the title.

    Returns:
        The body wrapped in .settings-page.utility-page > (.settings-page-head + body).
    """
    safe_name = html.escape(name)
    desc_html = ""
    if description:
        desc_html = f'<p class="settings-page-hint">{html.escape(description)}</p>'

    # Strip the page's own title heading. The pages each hand-rolled an opening
    # `<h1><i data-lucide=...> Title</h1>` line (usually nested a couple of
    # wrapper divs deep), and the scaffold head now supplies the single title,
    # so removing the in-body one prevents a double heading. Only the FIRST
    # <h1> is removed (count=1); in every utility the title heading is the first
    # <h1> in source order, so style-guide specimen headings and the
    # JS-generated export-report headings (which appear far later) are untouched.
    body_html = re.sub(r"<h1\b[^>]*>.*?</h1>\s*", "", body_html, count=1,
                       flags=re.DOTALL)

    # A page's intro paragraph (class utility-intro) moves up into the page
    # head as the hint, keeping its inline markup. An explicit nav-meta
    # description wins and the intro is dropped from the body.
    intro = re.search(r'<p\s+class="utility-intro">(.*?)</p>\s*', body_html,
                      flags=re.DOTALL)
    if intro:
        body_html = body_html[:intro.start()] + body_html[intro.end():]
        if not description:
            desc_html = f'<p class="settings-page-hint">{" ".join(intro.group(1).split())}</p>'

    return (
        '<div class="settings-page utility-page">'
        '<header class="settings-page-head">'
        f'<h1 class="settings-page-title">{safe_name}</h1>'
        f'{desc_html}'
        '</header>'
        f'{body_html}'
        '</div>'
    )


def build_utility_pages(build_id):
    """Generate utility page content fragments from HTML snippets in the utilities directory."""
    util_count = 0
    if not UTILITIES_DIR.exists():
        return util_count

    # Default icons by stem, used when a utility declares no nav-meta icon.
    _DEFAULT_ICONS = {
        "ado-dashboard": "bar-chart-3", "changelog-viewer": "scroll-text",
        "control-panel": "gauge",
        "palette-generator": "palette", "password-generator": "lock-keyhole",
        "regex-editor": "regex", "skills-map": "boxes", "style-guide": "swatch-book",
        "screensaver": "monitor", "assessment": "file-check", "portal-dashboard": "layout-dashboard",
    }

    manifest = []  # {name, icon, href, order} per utility - drives nav + command palette

    for util_file in sorted(UTILITIES_DIR.glob("*.html")):
        util_content = util_file.read_text(encoding="utf-8")

        # Data injection: if the page contains __HEALTH_DATA__, run the builder
        if "__HEALTH_DATA__" in util_content:
            util_content = _inject_health_data(util_content)

        # Data injection: if the page contains __SKILLS_DATA__, read the skill set
        if "__SKILLS_DATA__" in util_content:
            util_content = _inject_skills_data(util_content)

        # Data injection: if the page contains __ROADMAP_DATA__, parse the roadmap sources
        if "__ROADMAP_DATA__" in util_content:
            util_content = _inject_roadmap_data(util_content)

        # Optional per-file nav metadata: <!-- nav-meta: {"name": "...", "icon": "...", "order": N} -->
        nav_meta = {}
        m = re.search(r"<!--\s*nav-meta:\s*(\{.*?\})\s*-->", util_content, re.DOTALL)
        if m:
            try:
                nav_meta = json.loads(m.group(1))
            except ValueError:
                nav_meta = {}

        default_name = humanize(util_file.stem)
        util_name = nav_meta.get("name", default_name)
        util_rel = f"_utils/{util_file.stem}"
        util_icon = nav_meta.get("icon", _DEFAULT_ICONS.get(util_file.stem, "square"))
        util_desc = nav_meta.get("description", "")

        manifest.append({
            "name": util_name,
            "icon": util_icon,
            "href": f"{util_rel}/index.html",
            "order": nav_meta.get("order", 100),
        })

        # Wrap the page body in the shared settings-page layout (display head,
        # body below) so every utility reads as part of the site's page vocabulary.
        scaffolded = _wrap_utility_scaffold(util_content, util_name, util_icon, util_desc)

        fragment = build_fragment(
            scaffolded, util_name, util_rel,
            page_type="utility", source_path=f"utility: {util_file.stem}",
        )
        fragment_path = OUTPUT_DIR / "content" / f"_utils/{util_file.stem}.json"
        write_fragment(fragment, fragment_path)

        # Copy companion asset directories alongside the fragment
        companion_dir = UTILITIES_DIR / util_file.stem
        if companion_dir.is_dir():
            out_companion = OUTPUT_DIR / "_utils" / util_file.stem
            out_companion.mkdir(parents=True, exist_ok=True)
            for item in companion_dir.rglob("*"):
                if item.is_file():
                    rel_to_companion = item.relative_to(companion_dir)
                    dest = out_companion / rel_to_companion
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(item, dest)

        util_count += 1

    # Emit the manifest - the single source of truth for the utilities nav list
    # and the command palette. Sorted by declared order, then name.
    manifest.sort(key=lambda u: (u["order"], u["name"].lower()))
    manifest_path = OUTPUT_DIR / "content" / "_utils" / "_manifest.json"
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    manifest_path.write_text(
        json.dumps(manifest, ensure_ascii=False, separators=(",", ":")),
        encoding="utf-8",
    )

    return util_count

    return util_count


# ---------------------------------------------------------------------------
# Learn section - self-contained technical walkthrough of Hypervisor internals
# ---------------------------------------------------------------------------


def build_learn_pages(build_id):
    """Generate the /learn/ section as content fragments.

    Returns the number of learn pages generated.
    """
    learn_count = 0
    if not LEARN_DIR.exists():
        return learn_count

    learn_files = sorted(LEARN_DIR.glob("*.md"))
    if not learn_files:
        return learn_count

    # Build individual learn page fragments
    learn_entries = []  # (slug, title, description, order) for the index
    for md_file in learn_files:
        md_text = read_md(md_file)
        title = get_title(md_text, nice_name(md_file.name))
        content_html, toc_html = render_markdown(md_text, source_path=f"learn/{md_file.name}")

        slug = md_file.stem
        rel_path_str = f"learn/{slug}"

        fragment = build_fragment(
            content_html, title, rel_path_str,
            toc_html=toc_html, page_type="learn",
            source_path=f"learn/{md_file.name}",
        )
        fragment_path = OUTPUT_DIR / "content" / f"learn/{slug}.json"
        write_fragment(fragment, fragment_path)

        # Extract description (first non-heading, non-metadata paragraph)
        desc = ""
        for line in md_text.split("\n"):
            stripped = line.strip()
            if stripped and not stripped.startswith("#") and not stripped.startswith("-"):
                desc = stripped[:120]
                break

        learn_entries.append((slug, title, desc))
        learn_count += 1

    # Build learn index fragment
    _build_learn_index(learn_entries, build_id)
    learn_count += 1  # Count the index page

    return learn_count


def _build_learn_index(entries, build_id):
    """Generate the learn section index as a content fragment."""
    cards_html = '<div class="learn-index">\n'
    cards_html += '<div class="dir-header">\n'
    cards_html += '<div class="dir-header-top">\n'
    cards_html += '<i data-lucide="graduation-cap" class="dir-header-icon"></i>\n'
    cards_html += '<h1 class="dir-header-title">Learn Hypervisor</h1>\n'
    cards_html += '</div>\n'
    cards_html += '<div class="dir-header-desc">A guided walkthrough of how Hypervisor works - architecture, build pipeline, styling, interactivity, and design decisions.</div>\n'
    cards_html += '</div>\n'
    cards_html += '<div class="card-grid">\n'

    for i, (slug, title, desc) in enumerate(entries):
        card_num = f"{i + 1:02d}"
        cards_html += (
            f'<a href="/learn/{slug}/index.html" class="element-hover-lift card">'
            f'<span class="card-num">{card_num}</span>'
            f'<span class="card-title">{title}</span>'
            f'<span class="card-desc">{desc}</span>'
            f'</a>\n'
        )

    cards_html += '</div>\n</div>\n'

    fragment = build_fragment(
        cards_html, "Learn Hypervisor", "learn",
        page_type="learn-index", source_path="learn",
    )
    fragment_path = OUTPUT_DIR / "content" / "learn.json"
    write_fragment(fragment, fragment_path)


def build_pinboard_page(build_id):
    """Generate the pinboard as a content fragment.

    The pinboard is client-side rendered - pins are stored in localStorage
    and the JS module populates the content dynamically.
    """
    content_html = """\
<div class="dir-head">
  <div class="dir-headings">
    <h1 class="dir-title">Pinboard</h1>
    <div class="dir-desc">Documents you've pinned for quick access. Pins are stored locally in your browser.</div>
  </div>
</div>
<div class="dir-surface">
  <div class="pinboard-content"></div>
</div>"""

    fragment = build_fragment(
        content_html, "Pinboard", "_pins",
        page_type="pinboard", source_path="_pins",
    )
    fragment_path = OUTPUT_DIR / "content" / "_pins.json"
    write_fragment(fragment, fragment_path)


def build_about_page(build_id):
    """Generate the About page as a content fragment.

    Hosts the ASCII hero, tagline, and a short description of what Hypervisor
    is. Kept off the homepage so the working surface stays focused on status.
    """
    hero_file = ASSETS_DIR / "hero.txt"
    hero_ascii = ""
    if hero_file.exists():
        hero_ascii = hero_file.read_text(encoding="utf-8").rstrip("\n")

    build_ts = datetime.now().strftime("%Y-%m-%d %H:%M")

    hero_block = ""
    if hero_ascii:
        hero_block = (
            '<div class="hero-wrap">'
            f'<pre class="hero-ascii">{hero_ascii}</pre>'
            '<span class="hero-tagline">interactive shell for the hyperspace persistent memory (HPM) system.</span>'
            '</div>'
        )

    content_html = f"""\
<div class="about-page">
  {hero_block}
  <section class="about-blurb">
    <h2>What Is This?</h2>
    <p>Hypervisor is a local-only static site generator that turns a folder of markdown
    into a browsable knowledge base. It runs inside a PyWebView desktop app with live
    file watching, checkbox write-back, a full-text search index, and a Python MCP
    server for programmatic access to hyperspace documents.</p>
    <p>The homepage is a status dashboard - active work items, recent activity, and
    pinned documents. Category navigation lives in the site nav rail; this page is
    just for the brand.</p>
  </section>
  <section class="about-links">
    <h2>Explore</h2>
    <ul class="about-link-list">
      <li><a href="/learn/index.html"><i data-lucide="graduation-cap" class="doc-icon"></i> Learn - how Hypervisor works</a></li>
      <li><a href="/_pins/index.html"><i data-lucide="pin" class="doc-icon"></i> Pinboard - documents you've pinned</a></li>
      <li><a href="/index.html"><i data-lucide="activity" class="doc-icon"></i> Home - workspace pulse</a></li>
    </ul>
  </section>
  <section class="about-build">
    <span class="about-build-label">Built</span>
    <span class="about-build-value">{build_ts}</span>
  </section>
</div>"""

    fragment = build_fragment(
        content_html, "About", "_about",
        page_type="about", source_path="_about",
    )
    fragment_path = OUTPUT_DIR / "content" / "_about.json"
    write_fragment(fragment, fragment_path)


def build_raw_html_pages():
    """Copy standalone .html files from hyperspace into site output as-is (no template wrapping).

    These are raw HTML prototypes, POCs, or interactive demos that should render
    exactly as written without Hypervisor's page chrome.
    """
    count = 0
    for html_file in sorted(HYPERSPACE_ROOT.rglob("*.html")):
        rel = html_file.relative_to(HYPERSPACE_ROOT)
        # Skip files inside directories we normally skip
        if any(p in SKIP_DIRS for p in rel.parts):
            continue
        # Skip anything inside .hypervisor (utilities have their own pipeline)
        if ".hypervisor" in rel.parts:
            continue
        out_dir = OUTPUT_DIR / rel.parent / html_file.stem
        out_dir.mkdir(parents=True, exist_ok=True)
        shutil.copy2(html_file, out_dir / "index.html")
        count += 1

    return count
