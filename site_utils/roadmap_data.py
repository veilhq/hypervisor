"""Roadmap data - lanes, milestones, plan stories, sprints, and gates.

Reads a fixed list of hyperspace docs (the platform roadmap, the roadmap story
plan, and the PRDs) and returns the JSON the Roadmap utility page renders.
"""

import calendar
import logging
import re
from datetime import date, datetime
from pathlib import Path

logger = logging.getLogger("hypervisor")

ROADMAP_DOC = "research/portal/platform-2-roadmap.md"
STORY_PLAN_DOC = "research/portal/roadmap-story-plan.md"

# PRDs whose open-question tables feed the gates list, with their ID prefix.
PRD_SOURCES = [
    ("research/portal/sso/single-sign-on-prd.md", "SSO"),
    ("research/portal/ordering-and-fulfillment/ordering-and-fulfillment-prd.md", "Ordering"),
    ("research/portal/guacamole-autoscaling/guacamole-autoscaling-prd.md", "Guac"),
    ("research/portal/voucher-management/voucher-management-prd.md", "Voucher"),
    ("context/cms/cms-prd.md", "CMS"),
]

PHASE_KINDS = ["plan", "development", "testing", "maintain"]

# Lane slug by keyword pattern, checked in order against a capability or feature name.
LANE_KEYWORDS = [
    ("website", r"website"),
    ("ordering", r"ordering"),
    ("sso", r"\bsso\b"),
    ("vouchers", r"voucher"),
    ("student-data", r"student data"),
    ("accessibility-508", r"\b508\b"),
    ("security", r"security"),
    ("competition", r"competition"),
    ("reporting", r"reporting"),
]

_MONTHS = {name.lower(): idx for idx, name in enumerate(calendar.month_abbr) if name}
_STATUS_RANK = {"slips": 3, "at risk": 2, "on track": 1}


# ---------------------------------------------------------------------------
# Markdown helpers
# ---------------------------------------------------------------------------

def clean_cell(text):
    """Strip bold, strike, code, and link markup from a table cell."""
    text = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", text)
    text = text.replace("**", "").replace("~~", "").replace("`", "")
    return " ".join(text.split())


def is_struck(text):
    """True when the cell's content opens with a strikethrough."""
    return text.strip().lstrip("*").startswith("~~")


def read_tables(text):
    """Return every markdown table with its heading path and raw rows.

    Each table is {"headings": {level: text}, "header": [clean names],
    "rows": [[raw cell text]]}. Raw cells keep markup so callers can
    detect strikethrough; use clean_cell for display text.
    """
    tables = []
    headings = {}
    current = None
    for line in text.splitlines():
        heading = re.match(r"^(#{1,6})\s+(.*?)\s*#*\s*$", line)
        if heading:
            level = len(heading.group(1))
            headings = {k: v for k, v in headings.items() if k < level}
            headings[level] = clean_cell(heading.group(2))
            current = None
            continue
        stripped = line.strip()
        if not stripped.startswith("|"):
            current = None
            continue
        cells = _split_row(stripped)
        if current is None:
            current = {"headings": dict(headings), "header": [clean_cell(c) for c in cells], "rows": []}
            tables.append(current)
        elif all(re.fullmatch(r":?-{2,}:?", c.strip()) for c in cells if c.strip()):
            continue
        else:
            current["rows"].append(cells)
    return tables


def _split_row(line):
    body = line.strip().strip("|").replace("\\|", "\x00")
    return [cell.replace("\x00", "|").strip() for cell in body.split("|")]


def _col(header, *names):
    """Index of the first header cell starting with any of names, else None."""
    lowered = [h.lower() for h in header]
    for name in names:
        for idx, cell in enumerate(lowered):
            if cell.startswith(name.lower()):
                return idx
    return None


def _cell(row, idx):
    if idx is None or idx >= len(row):
        return ""
    return row[idx]


def _lane_for(name):
    lowered = name.lower()
    for slug, pattern in LANE_KEYWORDS:
        if re.search(pattern, lowered):
            return slug
    return None


def _slug(name):
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-") or "lane"


# ---------------------------------------------------------------------------
# Date helpers
# ---------------------------------------------------------------------------

def _month_num(token):
    return _MONTHS.get(token.strip().lower()[:3])


def _first_day(year, month):
    return date(year, month, 1)


def _last_day(year, month):
    return date(year, month, calendar.monthrange(year, month)[1])


def parse_month(text):
    """'Dec 2026' -> (2026, 12); anything else -> None."""
    match = re.fullmatch(r"([A-Za-z]{3,9})\s+(\d{4})", clean_cell(text))
    if not match or not _month_num(match.group(1)):
        return None
    return int(match.group(2)), _month_num(match.group(1))


def parse_phase_range(text):
    """Parse a phase cell into (start, end, open_ended) or None.

    Accepts 'Oct 2026', 'Oct-Nov 2026', 'Dec 2026-May 2027', and
    'Aug 2027 on'. A dash or blank cell returns None.
    """
    value = clean_cell(text)
    if value in ("", "-"):
        return None
    on = re.fullmatch(r"(.+?)\s+on", value)
    if on:
        month = parse_month(on.group(1))
        return (_first_day(*month), None, True) if month else None
    single = parse_month(value)
    if single:
        return _first_day(*single), _last_day(*single), False
    match = re.fullmatch(r"([A-Za-z]{3,9})(?:\s+(\d{4}))?\s*-\s*([A-Za-z]{3,9})\s+(\d{4})", value)
    if not match:
        return None
    start_m, end_m = _month_num(match.group(1)), _month_num(match.group(3))
    end_y = int(match.group(4))
    if not start_m or not end_m:
        return None
    start_y = int(match.group(2)) if match.group(2) else (end_y if start_m <= end_m else end_y - 1)
    return _first_day(start_y, start_m), _last_day(end_y, end_m), False


def parse_plan_target(text):
    """Parse a story plan target: 'Dec 18, 2026' or 'Dec 2026' -> date.

    'Start Apr 2027' names a start, not a due date, so it returns None.
    """
    value = clean_cell(text)
    day = re.fullmatch(r"([A-Za-z]{3,9})\.?\s+(\d{1,2}),?\s+(\d{4})", value)
    if day and _month_num(day.group(1)):
        try:
            return date(int(day.group(3)), _month_num(day.group(1)), int(day.group(2)))
        except ValueError:
            return None
    month = parse_month(value)
    return _last_day(*month) if month else None


def _parse_points(text):
    match = re.fullmatch(r"~?(\d+)", clean_cell(text))
    return int(match.group(1)) if match else None


# ---------------------------------------------------------------------------
# Source parsers
# ---------------------------------------------------------------------------

def _read_source(root, rel, errors):
    path = Path(root) / rel
    try:
        return path.read_text(encoding="utf-8-sig")
    except FileNotFoundError:
        errors.append("Missing source doc: %s" % rel)
    except (OSError, UnicodeDecodeError) as exc:
        errors.append("Could not read %s: %s" % (rel, exc))
    return None


def _find_table(tables, required, h2_prefix=None, h3=None):
    """First table whose header has every required column and matching headings."""
    for table in tables:
        h2 = table["headings"].get(2, "")
        if h2_prefix and not h2.startswith(h2_prefix):
            continue
        if h3 and table["headings"].get(3, "") != h3:
            continue
        if all(_col(table["header"], name) is not None for name in required):
            return table
    return None


def parse_phases(tables, errors):
    """Lanes from the FY27 Phases table, in table order."""
    table = _find_table(tables, ["Capability", "Plan", "Development"], "FY27 Roadmap", "Phases")
    if table is None:
        errors.append("No FY27 Phases table in %s" % ROADMAP_DOC)
        return []
    header = table["header"]
    cols = {
        "capability": _col(header, "Capability"),
        "plan": _col(header, "Plan"),
        "development": _col(header, "Development"),
        "testing": _col(header, "Testing"),
        "maintain": _col(header, "Maintain"),
        "feature": _col(header, "ADO Feature"),
    }
    source = {"doc": ROADMAP_DOC, "heading": table["headings"].get(2, "")}
    lanes, seen = [], set()
    for row in table["rows"]:
        capability = clean_cell(_cell(row, cols["capability"]))
        if not capability:
            continue
        lane_id = _lane_for(capability) or _slug(capability)
        if lane_id in seen:
            lane_id = _slug(capability)
        seen.add(lane_id)
        phases = []
        for kind in PHASE_KINDS:
            raw = _cell(row, cols[kind])
            parsed = parse_phase_range(raw)
            if parsed is None:
                if clean_cell(raw) not in ("", "-"):
                    errors.append("Unreadable %s phase '%s' for %s" % (kind, clean_cell(raw), capability))
                continue
            start, end, open_ended = parsed
            phases.append({"kind": kind, "start": start, "end": end, "open": open_ended})
        features = [int(n) for n in re.findall(r"\d+", clean_cell(_cell(row, cols["feature"])))]
        lanes.append({"id": lane_id, "capability": capability, "features": features,
                      "phases": phases, "source": source})
    return lanes


def parse_plan_milestones(tables):
    """Story plan milestone rows by name: {name: {"target", "status", "feature"}}."""
    found = {}
    for table in tables:
        if table["headings"].get(2, "") != "Feature targets":
            continue
        header = table["header"]
        if _col(header, "Milestone") is None or _col(header, "Target") is None:
            continue
        name_col, target_col, status_col = _col(header, "Milestone"), _col(header, "Target"), _col(header, "Status")
        for row in table["rows"]:
            name = clean_cell(_cell(row, name_col))
            if name:
                found[name] = {
                    "target": parse_plan_target(_cell(row, target_col)),
                    "status": clean_cell(_cell(row, status_col)),
                    "feature": table["headings"].get(3, ""),
                }
    return found


def parse_milestones(tables, lanes, plan_milestones, errors):
    """FY27 milestone rows joined to story plan milestones by the Plan milestone column."""
    table = _find_table(tables, ["Capability", "Milestone", "Target"], "FY27 Roadmap", "Milestones")
    if table is None:
        errors.append("No FY27 Milestones table in %s" % ROADMAP_DOC)
        return []
    header = table["header"]
    cols = {key: _col(header, name) for key, name in (
        ("capability", "Capability"), ("name", "Milestone"), ("target", "Target"),
        ("type", "Type"), ("billable", "Billable"), ("plan", "Plan milestone"),
        ("owner", "Owner"), ("status", "Status"), ("stories", "Stories"))}
    lane_by_capability = {lane["capability"]: lane["id"] for lane in lanes}
    source = {"doc": ROADMAP_DOC, "heading": table["headings"].get(2, "")}
    counters, milestones = {}, []
    for row in table["rows"]:
        capability = clean_cell(_cell(row, cols["capability"]))
        name = clean_cell(_cell(row, cols["name"]))
        if not capability or not name:
            continue
        lane_id = lane_by_capability.get(capability)
        if lane_id is None:
            lane_id = _lane_for(capability) or _slug(capability)
            errors.append("Milestone '%s' names capability '%s' with no phase row" % (name, capability))
        counters[lane_id] = counters.get(lane_id, 0) + 1
        target_text = clean_cell(_cell(row, cols["target"]))
        month = parse_month(target_text)
        if month is None and target_text.lower() != "to be scheduled":
            errors.append("Unreadable target '%s' for milestone '%s'" % (target_text, name))
        kind = clean_cell(_cell(row, cols["type"])).lower()
        milestones.append({
            "id": "%s-%d" % (lane_id, counters[lane_id]),
            "lane": lane_id,
            "name": name,
            "target_month": "%04d-%02d" % month if month else None,
            "due": _last_day(*month).isoformat() if month else None,
            "unscheduled": month is None,
            "type": kind if kind in ("internal", "external", "both") else "internal",
            "billable": clean_cell(_cell(row, cols["billable"])).lower() in ("yes", "y", "$", "true"),
            "plan": _join_plan(clean_cell(_cell(row, cols["plan"])), plan_milestones, name, errors),
            # Vendor-owned milestones have no internal completion signal; Status "Done" records completion by hand.
            "vendor": clean_cell(_cell(row, cols["owner"])).lower() == "vendor",
            "done": clean_cell(_cell(row, cols["status"])).lower() == "done",
            # ADO story ids that make up the milestone; empty means "count by date".
            "stories": [int(n) for n in re.findall(r"\d+", clean_cell(_cell(row, cols["stories"])))],
            "source": source,
        })
    return milestones


def _join_plan(cell, plan_milestones, name, errors):
    names = [part.strip() for part in cell.split(";") if part.strip()]
    if not names:
        return None
    targets, statuses = [], []
    for plan_name in names:
        plan = plan_milestones.get(plan_name)
        if plan is None:
            errors.append("Milestone '%s' names unknown plan milestone '%s'" % (name, plan_name))
            continue
        if plan["target"]:
            targets.append(plan["target"])
        if plan["status"]:
            statuses.append(plan["status"])
    # The latest plan date and the worst plan status speak for a multi-row join.
    status = max(statuses, key=lambda s: _STATUS_RANK.get(s.lower(), 0)) if statuses else ""
    return {"names": names, "target": max(targets).isoformat() if targets else None, "status": status}


def parse_sprints(text):
    """Sprints from '### Sprint NN (YYYY-MM-DD to YYYY-MM-DD)' headings; NN may be a block like 30-31."""
    sprints = []
    pattern = re.compile(r"^###\s+Sprint\s+(\d+(?:-\d+)?)\s*\((\d{4}-\d{2}-\d{2})\s+to\s+(\d{4}-\d{2}-\d{2})\)", re.M)
    for match in pattern.finditer(text):
        sprints.append({"name": "Sprint %s" % match.group(1), "start": match.group(2), "end": match.group(3)})
    sprints.sort(key=lambda s: s["start"])
    return sprints


def _sprint_name(text):
    match = re.search(r"\bS(?:print)?\s*(\d+(?:-\d+)?)\b", clean_cell(text), re.I)
    return "Sprint %s" % match.group(1) if match else ""


def _story(story_id, title, lane, sprint, points, sprints_by_name):
    sprint_row = sprints_by_name.get(sprint, {})
    return {
        "id": story_id,
        "ado_id": int(story_id) if story_id.isdigit() else None,
        "title": title,
        "lane": lane,
        "sprint": sprint,
        "sprint_start": sprint_row.get("start"),
        "sprint_end": sprint_row.get("end"),
        "points": points,
    }


def parse_plan_stories(tables, sprints, errors):
    """Plan stories from feature story tables, then any extras from the sprint tables."""
    sprints_by_name = {s["name"]: s for s in sprints}
    stories, order = {}, []
    for table in tables:
        h2, h3 = table["headings"].get(2, ""), table["headings"].get(3, "")
        header = table["header"]
        id_col = _col(header, "ID")
        if id_col is None or _col(header, "Story") is None:
            continue
        if h2 == "Feature targets":
            lane = _lane_for(h3)
            sprint_col = _col(header, "Suggested sprint")
        elif h2 == "Stories by sprint":
            lane = None
            sprint_col = None
        else:
            continue
        for row in table["rows"]:
            story_id = clean_cell(_cell(row, id_col))
            if not story_id or story_id in stories:
                continue
            row_lane = lane or _lane_for(clean_cell(_cell(row, _col(header, "Feature"))))
            if row_lane is None:
                errors.append("Plan story %s has no lane" % story_id)
                continue
            sprint = _sprint_name(_cell(row, sprint_col)) if sprint_col is not None else _sprint_name(h3)
            stories[story_id] = _story(story_id, clean_cell(_cell(row, _col(header, "Story"))), row_lane,
                                       sprint, _parse_points(_cell(row, _col(header, "Pts"))), sprints_by_name)
            order.append(story_id)
    return [stories[key] for key in order]


def parse_roadmap_gates(tables):
    """Open rows of the roadmap's Decisions and Gates table."""
    table = _find_table(tables, ["Item", "Blocks"], "Decisions and Gates")
    if table is None:
        return []
    header = table["header"]
    status_cols = [idx for idx, name in enumerate(header) if "status" in name.lower()]
    status_col = status_cols[-1] if status_cols else None
    source = {"doc": ROADMAP_DOC, "heading": table["headings"].get(2, "")}
    gates = []
    for number, row in enumerate(table["rows"], start=1):
        if not clean_cell(_cell(row, status_col)).lower().startswith("open"):
            continue
        item = clean_cell(_cell(row, _col(header, "Item")))
        match = re.match(r"^([A-Z][\w-]*\s+Q\d+)\b:?\s*(.*)$", item)
        gate_id, text = (match.group(1), match.group(2) or item) if match else ("Gate %d" % number, item)
        gates.append({"group": "Roadmap", "id": gate_id, "text": text, "needed_by": "", "owner": "",
                      "blocks": clean_cell(_cell(row, _col(header, "Blocks"))), "source": source})
    return gates


def parse_prd_gates(text, rel, prefix):
    """Open questions from a PRD's '# | Question' table, in either column shape."""
    tables = read_tables(text)
    title_match = re.search(r"^#\s+(.+)$", text, re.M)
    group = clean_cell(title_match.group(1)) if title_match else rel
    gates = []
    for table in tables:
        header = table["header"]
        num_col, q_col = _col(header, "#"), _col(header, "Question")
        if num_col is None or q_col is None:
            continue
        status_col, owner_col = _col(header, "Status"), _col(header, "Owner")
        needed_col = _col(header, "Needed by")
        heading = table["headings"][max(table["headings"])] if table["headings"] else ""
        for row in table["rows"]:
            raw_q = _cell(row, q_col)
            if is_struck(raw_q):
                continue
            question = clean_cell(raw_q)
            if status_col is not None:
                if clean_cell(_cell(row, status_col)).lower() == "decided":
                    continue
            elif re.search(r"\b(Resolved|Decided)\b", question):
                continue
            number = clean_cell(_cell(row, num_col))
            if not question or not number:
                continue
            label = number if number.upper().startswith("Q") else "Q%s" % number
            gates.append({"group": group, "id": "%s %s" % (prefix, label), "text": question,
                          "needed_by": clean_cell(_cell(row, needed_col)), "owner": clean_cell(_cell(row, owner_col)),
                          "blocks": "", "source": {"doc": rel, "heading": heading}})
    return gates


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def _domain(lanes, milestones):
    starts = [p["start"] for lane in lanes for p in lane["phases"]]
    ends = [p["end"] for lane in lanes for p in lane["phases"] if p["end"]]
    for milestone in milestones:
        if milestone["due"]:
            due = date.fromisoformat(milestone["due"])
            starts.append(_first_day(due.year, due.month))
            ends.append(due)
    if not starts:
        return None, None
    start, end = min(starts), max(ends or starts)
    return _first_day(start.year, start.month), _last_day(end.year, end.month)


def build_roadmap_data(hyperspace_root, today=None):
    """Build the Roadmap page JSON from the fixed source list. Never raises.

    Problems with any one source are recorded in "errors" and that source's
    collections come back empty.
    """
    today = today or date.today()
    errors = []
    lanes, milestones, plan_stories, sprints, gates = [], [], [], [], []

    roadmap_text = _read_source(hyperspace_root, ROADMAP_DOC, errors)
    plan_text = _read_source(hyperspace_root, STORY_PLAN_DOC, errors)
    plan_milestones = {}
    if plan_text is not None:
        try:
            plan_tables = read_tables(plan_text)
            plan_milestones = parse_plan_milestones(plan_tables)
            sprints = parse_sprints(plan_text)
            plan_stories = parse_plan_stories(plan_tables, sprints, errors)
        except Exception as exc:  # noqa: BLE001 - one bad doc must not break the build
            errors.append("Could not parse %s: %s" % (STORY_PLAN_DOC, exc))
    if roadmap_text is not None:
        try:
            roadmap_tables = read_tables(roadmap_text)
            lanes = parse_phases(roadmap_tables, errors)
            milestones = parse_milestones(roadmap_tables, lanes, plan_milestones, errors)
            gates.extend(parse_roadmap_gates(roadmap_tables))
        except Exception as exc:  # noqa: BLE001
            errors.append("Could not parse %s: %s" % (ROADMAP_DOC, exc))
    for rel, prefix in PRD_SOURCES:
        text = _read_source(hyperspace_root, rel, errors)
        if text is None:
            continue
        try:
            gates.extend(parse_prd_gates(text, rel, prefix))
        except Exception as exc:  # noqa: BLE001
            errors.append("Could not parse %s: %s" % (rel, exc))

    domain_start, domain_end = _domain(lanes, milestones)
    for lane in lanes:
        for phase in lane["phases"]:
            end = phase["end"] or domain_end or phase["start"]
            phase["start"], phase["end"] = phase["start"].isoformat(), end.isoformat()
            del phase["open"]

    for message in errors:
        logger.warning("roadmap data: %s", message)
    return {
        "generated": datetime.now().strftime("%Y-%m-%d %H:%M"),
        "today": today.isoformat(),
        "domain": {"start": domain_start.isoformat() if domain_start else None,
                   "end": domain_end.isoformat() if domain_end else None},
        "phase_kinds": list(PHASE_KINDS),
        "lanes": lanes,
        "milestones": milestones,
        "plan_stories": plan_stories,
        "sprints": sprints,
        "gates": gates,
        "errors": errors,
    }
