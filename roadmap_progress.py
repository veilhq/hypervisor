"""
Roadmap progress rollup - pure functions that combine the parsed roadmap with
ADO work items into per-lane and per-milestone progress. No network access.
"""

DONE_STATES = {"Closed", "Done", "Resolved"}
REMOVED_STATE = "Removed"


def _to_int(value):
    """Return value as an int, or None when it is not numeric."""
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _percent(done, total):
    """Whole-number percentage, or None when total is zero."""
    if not total:
        return None
    return round(done / total * 100)


def rollup(roadmap, items, today=None):
    """Roll ADO items up to roadmap lanes and milestones.

    roadmap is the build_roadmap_data payload. items is a list of flat dicts
    with id, title, type, state, points, iteration, parent, url. today is
    accepted for callers that pin the date; the rollup itself is date-free.

    Returns {"lanes": {...}, "milestones": {...}, "items": {...}} keyed by
    lane id and milestone id.
    """
    lanes = roadmap.get("lanes") or []
    plan_stories = roadmap.get("plan_stories") or []
    lane_ids = [lane.get("id") for lane in lanes if lane.get("id")]

    feature_lane = {}
    for lane in lanes:
        for feature in lane.get("features") or []:
            fid = _to_int(feature)
            if fid is not None:
                feature_lane[fid] = lane["id"]

    plan_lane_by_ado = {}
    for story in plan_stories:
        ado_id = _to_int(story.get("ado_id"))
        if ado_id is not None and story.get("lane"):
            plan_lane_by_ado[ado_id] = story["lane"]

    # Map each ADO item to a lane: parent Feature first, then plan story lane.
    by_id = {}
    lane_items = {lid: [] for lid in lane_ids}
    for item in items or []:
        item_id = _to_int(item.get("id"))
        if item_id is None or item_id in by_id:
            continue
        by_id[item_id] = item
        lane_id = feature_lane.get(_to_int(item.get("parent"))) or plan_lane_by_ado.get(item_id)
        if lane_id not in lane_items:
            continue
        state = item.get("state") or ""
        lane_items[lane_id].append({
            "id": item_id,
            "title": item.get("title") or "",
            "type": item.get("type") or "",
            "state": state,
            "done": state in DONE_STATES,
            "points": item.get("points"),
            "iteration": item.get("iteration") or "",
            "parent": _to_int(item.get("parent")),
            "url": item.get("url") or "",
            "in_ado": True,
        })

    # Plan stories with no ADO item yet count as not done.
    for story in plan_stories:
        lane_id = story.get("lane")
        if lane_id not in lane_items:
            continue
        ado_id = _to_int(story.get("ado_id"))
        if ado_id is not None and ado_id in by_id:
            continue
        lane_items[lane_id].append({
            "id": story.get("id") or "",
            "title": story.get("title") or "",
            "type": "User Story",
            "state": "",
            "done": False,
            "points": story.get("points"),
            "iteration": story.get("sprint") or "",
            "parent": None,
            "url": "",
            "in_ado": False,
        })

    lane_out = {}
    for lane_id in lane_ids:
        counted = [i for i in lane_items[lane_id] if i["state"] != REMOVED_STATE]
        lane_items[lane_id] = counted
        done_items = sum(1 for i in counted if i["done"])
        total_points = sum(i["points"] or 0 for i in counted)
        done_points = sum(i["points"] or 0 for i in counted if i["done"])
        # Completion counts stories done, not points.
        percent = _percent(done_items, len(counted))
        lane_out[lane_id] = {
            "done_items": done_items,
            "total_items": len(counted),
            "done_points": done_points,
            "total_points": total_points,
            "percent": percent,
        }

    milestone_out = {}
    for milestone in roadmap.get("milestones") or []:
        due = milestone.get("due")
        planned_done = planned_total = 0
        listed = milestone.get("stories") or []
        if listed:
            # A milestone that lists its stories is done when every one of them is.
            for story_id in listed:
                state = (by_id.get(_to_int(story_id)) or {}).get("state") or ""
                if state == REMOVED_STATE:
                    continue
                planned_total += 1
                if state in DONE_STATES:
                    planned_done += 1
        elif due:
            for story in plan_stories:
                if story.get("lane") != milestone.get("lane"):
                    continue
                end = story.get("sprint_end")
                if not end or end > due:
                    continue
                ado_item = by_id.get(_to_int(story.get("ado_id")))
                state = (ado_item or {}).get("state") or ""
                if state == REMOVED_STATE:
                    continue
                planned_total += 1
                if state in DONE_STATES:
                    planned_done += 1
        milestone_out[milestone.get("id")] = {
            "planned_done": planned_done,
            "planned_total": planned_total,
            "percent": _percent(planned_done, planned_total),
        }

    return {"lanes": lane_out, "milestones": milestone_out, "items": lane_items}
