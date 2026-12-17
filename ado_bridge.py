"""
ADO Bridge - Azure DevOps data fetching for the Hypervisor desktop app.

Extracted from hypervisor-app.py. All methods are standalone functions that
return dicts suitable for pushing to the frontend via PyWebView bridge.
"""

import sys
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

_HYPERKIT_PYTHON = str(Path(__file__).parent.parent / ".hyperkit" / "python")
if _HYPERKIT_PYTHON not in sys.path:
    sys.path.insert(0, _HYPERKIT_PYTHON)

from hyper_logging import setup_logger  # noqa: E402

logger = setup_logger("hypervisor")

TOOLS_DIR = Path(__file__).parent / "tools"


def refresh_ado_sprint():
    """Fetch core sprint data: iteration, work items, PRs, work requests, burndown.

    This is the fast-path call for the Sprint tab - skips source control
    and pipeline data entirely.

    Returns:
        dict with sprint payload or error information.
    """
    try:
        sys.path.insert(0, str(TOOLS_DIR))
        from ado_collector import load_config, ADOClient, extract_top_level_items, ADOConfigError
        from ado_dashboard import build_dashboard_payload
        sys.path.remove(str(TOOLS_DIR)) if str(TOOLS_DIR) in sys.path else None
    except ImportError as e:
        return {"ok": False, "error": f"Failed to import ado modules: {e}"}

    try:
        config = load_config()
    except Exception as e:
        return {"ok": False, "error": str(e)}

    try:
        client = ADOClient(config["org"], pat=config.get("pat"), use_entra=config.get("use_entra", False))

        # Step 1: Get current iteration
        iteration = client.get_current_iteration(config["project"], config["team"])
        if not iteration:
            return {"ok": False, "error": "No current iteration found."}

        attrs = iteration.get("attributes", {})
        iter_path = iteration.get("path", "")
        start_date = attrs.get("startDate", "")[:10]
        finish_date = attrs.get("finishDate", "")[:10]

        # Step 2: Get work item IDs
        iter_data = client.get_iteration_work_items(
            config["project"], config["team"], iteration["id"]
        )
        top_level_ids = extract_top_level_items(iter_data)

        # Step 3: Parallel fetch
        fields = [
            "System.Id", "System.Title", "System.State",
            "System.WorkItemType", "System.AssignedTo", "System.Tags",
            "Microsoft.VSTS.Scheduling.StoryPoints",
        ]

        wiql = (
            "SELECT [System.Id], [System.Title], [System.State], "
            "[System.AssignedTo], [System.CreatedDate] "
            "FROM WorkItems "
            "WHERE [System.TeamProject] = @project "
            "AND [System.WorkItemType] = 'Work Request' "
            "AND [System.State] <> 'Done' "
            "AND [System.State] <> 'Closed' "
            "AND [System.State] <> 'Removed' "
            "ORDER BY [System.CreatedDate] DESC"
        )

        work_items = []
        pull_requests = []
        work_requests = []
        burndown_history = []

        def fetch_work_items():
            return client.get_work_items(config["project"], top_level_ids, fields=fields)

        def fetch_pull_requests():
            return client.get_pull_requests(config["project"])

        def fetch_work_requests():
            return client.query_work_items_wiql(config["project"], wiql, top=50)

        def fetch_burndown():
            if iter_path and start_date and finish_date:
                return client.get_burndown_history(
                    config["org"], config["project"], iter_path, start_date, finish_date
                )
            return []

        with ThreadPoolExecutor(max_workers=4) as executor:
            futures = {
                executor.submit(fetch_work_items): "work_items",
                executor.submit(fetch_pull_requests): "pull_requests",
                executor.submit(fetch_work_requests): "work_requests",
                executor.submit(fetch_burndown): "burndown",
            }
            for future in as_completed(futures):
                key = futures[future]
                try:
                    result = future.result()
                    if key == "work_items":
                        work_items = result
                    elif key == "pull_requests":
                        pull_requests = result
                    elif key == "work_requests":
                        work_requests = result
                    elif key == "burndown":
                        burndown_history = result
                except Exception as e:
                    logger.warning("Failed to fetch %s: %s", key, e)

        return build_dashboard_payload(
            iteration, work_items, pull_requests, work_requests, config,
            burndown_history,
        )

    except Exception as e:
        return {"ok": False, "error": str(e)}


ADO_BATCH_SIZE = 200
ROADMAP_CHILD_CAP = 1000
ROADMAP_FIELDS = [
    "System.Id", "System.Title", "System.State", "System.WorkItemType",
    "System.IterationPath", "System.Parent", "Microsoft.VSTS.Scheduling.StoryPoints",
]


def refresh_roadmap_progress():
    """Fetch ADO progress for the Roadmap page: Feature children plus plan stories.

    Returns:
        dict with per-lane and per-milestone rollups, or {"ok": False, "error"}.
    """
    from datetime import datetime

    try:
        sys.path.insert(0, str(TOOLS_DIR))
        from ado_collector import load_config, ADOClient
        sys.path.remove(str(TOOLS_DIR)) if str(TOOLS_DIR) in sys.path else None
        from roadmap_progress import rollup
        from site_utils.roadmap_data import build_roadmap_data
    except ImportError as e:
        logger.error("Roadmap progress import failed: %s", e)
        return {"ok": False, "error": f"Failed to import roadmap modules: {e}"}

    try:
        config = load_config()
    except Exception as e:
        logger.error("Roadmap progress config load failed: %s", e)
        return {"ok": False, "error": str(e)}

    try:
        roadmap = build_roadmap_data(Path(__file__).parent.parent)
        errors = []
        client = ADOClient(config["org"], pat=config.get("pat"), use_entra=config.get("use_entra", False))
        project = config["project"]
        edit_base = f"https://dev.azure.com/{config['org']}/{project}/_workitems/edit/"

        # One request for every team iteration: the dates drive plan drift, and the current one is today's.
        iteration = None
        iteration_dates = {}
        try:
            today = datetime.now().strftime("%Y-%m-%d")
            for it in client.get_team_iterations(project, config["team"]):
                attrs = it.get("attributes", {})
                start = (attrs.get("startDate") or "")[:10]
                end = (attrs.get("finishDate") or "")[:10]
                if not (start and end):
                    continue
                iteration_dates[it.get("name", "")] = (start, end)
                if start <= today <= end:
                    iteration = {"name": it.get("name", ""), "start": start, "end": end}
        except Exception as e:
            logger.warning("Roadmap progress: team iteration fetch failed: %s", e)
            errors.append(f"Iteration dates unavailable: {e}")

        feature_ids = sorted({
            int(f) for lane in roadmap.get("lanes", []) for f in lane.get("features") or []
            if str(f).isdigit()
        })
        ids = set()
        if feature_ids:
            wiql = (
                "SELECT [System.Id] FROM WorkItems "
                "WHERE [System.TeamProject] = @project "
                f"AND [System.Parent] IN ({', '.join(str(f) for f in feature_ids)}) "
                "AND [System.WorkItemType] IN ('User Story', 'Bug')"
            )
            child_ids = client.query_work_item_ids(project, wiql, top=ROADMAP_CHILD_CAP)
            if len(child_ids) >= ROADMAP_CHILD_CAP:
                logger.warning("Roadmap progress: Feature child query hit the %d item cap", ROADMAP_CHILD_CAP)
                errors.append(f"Feature child query returned {len(child_ids)} items; results may be truncated.")
            ids.update(int(c) for c in child_ids)
        for story in roadmap.get("plan_stories", []):
            if story.get("ado_id") is not None:
                ids.add(int(story["ado_id"]))
        for milestone in roadmap.get("milestones", []):
            ids.update(int(s) for s in milestone.get("stories") or [])

        raw = []
        ordered = sorted(ids)
        for i in range(0, len(ordered), ADO_BATCH_SIZE):
            raw.extend(client.get_work_items(project, ordered[i:i + ADO_BATCH_SIZE], fields=ROADMAP_FIELDS))

        items = []
        for wi in raw:
            fields = wi.get("fields", {})
            iteration_path = fields.get("System.IterationPath") or ""
            items.append({
                "id": wi.get("id"),
                "title": fields.get("System.Title", ""),
                "type": fields.get("System.WorkItemType", ""),
                "state": fields.get("System.State", ""),
                "points": fields.get("Microsoft.VSTS.Scheduling.StoryPoints"),
                "iteration": iteration_path.split("\\")[-1],
                "parent": fields.get("System.Parent"),
                "url": f"{edit_base}{wi.get('id')}",
            })

        result = rollup(roadmap, items, roadmap.get("today"), iteration_dates)
        logger.info(
            "Roadmap progress: %d ADO items across %d features, %d lanes, %d milestones",
            len(items), len(feature_ids), len(result["lanes"]), len(result["milestones"]),
        )
        return {
            "ok": True,
            "fetched": datetime.now().strftime("%Y-%m-%d %H:%M"),
            "iteration": iteration,
            "lanes": result["lanes"],
            "milestones": result["milestones"],
            "items": result["items"],
            "errors": errors,
        }

    except Exception as e:
        logger.error("Roadmap progress refresh failed: %s", e)
        return {"ok": False, "error": str(e)}


def refresh_ado_source():
    """Fetch source control data: repos, commits, branches, conflict detection.

    Returns:
        dict with source payload or error information.
    """
    try:
        sys.path.insert(0, str(TOOLS_DIR))
        from ado_collector import load_config, ADOClient, ADOConfigError
        from ado_dashboard import detect_conflicts
        sys.path.remove(str(TOOLS_DIR)) if str(TOOLS_DIR) in sys.path else None
    except ImportError as e:
        return {"ok": False, "error": f"Failed to import ado modules: {e}"}

    try:
        config = load_config()
    except Exception as e:
        return {"ok": False, "error": str(e)}

    try:
        client = ADOClient(config["org"], pat=config.get("pat"), use_entra=config.get("use_entra", False))
        repos = client.get_repos(config["project"])

        commits = []
        branches = []
        conflicts = []

        if repos:
            with ThreadPoolExecutor(max_workers=2) as executor:
                commit_future = executor.submit(
                    client.get_recent_commits, config["project"], repos, 30
                )
                branch_future = executor.submit(
                    client.get_branches_overview, config["project"], repos
                )

                try:
                    commits = commit_future.result()
                except Exception as e:
                    logger.warning("Failed to fetch commits: %s", e)

                try:
                    branches = branch_future.result()
                except Exception as e:
                    logger.warning("Failed to fetch branches: %s", e)

            if branches:
                try:
                    branch_diffs = client.get_branch_diffs(
                        config["project"], repos, branches
                    )
                    conflicts = detect_conflicts(branch_diffs)
                except Exception as e:
                    logger.warning("Failed to detect branch conflicts: %s", e)

        return {
            "ok": True,
            "commits": commits,
            "branches": branches,
            "conflicts": conflicts,
            "repo_count": len(repos),
        }

    except Exception as e:
        return {"ok": False, "error": str(e)}


def refresh_ado_dashboard():
    """Full dashboard refresh - fetches all tabs in parallel.

    Returns:
        dict with complete dashboard data or error information.
    """
    with ThreadPoolExecutor(max_workers=3) as executor:
        sprint_future = executor.submit(refresh_ado_sprint)
        source_future = executor.submit(refresh_ado_source)
        pipelines_future = executor.submit(refresh_ado_pipelines_full)

    sprint_data = sprint_future.result()
    if not sprint_data or not sprint_data.get("ok"):
        return sprint_data

    # Merge source data
    source_data = source_future.result()
    if source_data and source_data.get("ok"):
        sprint_data["commits"] = source_data.get("commits", [])
        sprint_data["branches"] = source_data.get("branches", [])
        sprint_data["conflicts"] = source_data.get("conflicts", [])
        sprint_data["repo_count"] = source_data.get("repo_count", 0)

    # Merge pipeline data
    pipeline_data = pipelines_future.result()
    if pipeline_data and pipeline_data.get("ok"):
        sprint_data["pipeline_runs"] = pipeline_data.get("pipeline_runs", [])
        sprint_data["active_pipelines"] = pipeline_data.get("active_pipelines", [])

    return sprint_data


def refresh_ado_pipelines_full():
    """Fetch both recent and active pipeline runs.

    Returns:
        dict with pipeline_runs and active_pipelines or error.
    """
    try:
        sys.path.insert(0, str(TOOLS_DIR))
        from ado_collector import load_config, ADOClient, ADOConfigError
        sys.path.remove(str(TOOLS_DIR)) if str(TOOLS_DIR) in sys.path else None
    except ImportError as e:
        return {"ok": False, "error": f"Failed to import ado modules: {e}"}

    try:
        config = load_config()
    except Exception as e:
        return {"ok": False, "error": str(e)}

    try:
        client = ADOClient(config["org"], pat=config.get("pat"), use_entra=config.get("use_entra", False))

        with ThreadPoolExecutor(max_workers=2) as executor:
            runs_future = executor.submit(client.get_pipeline_runs, config["project"], 5)
            active_future = executor.submit(client.get_active_pipeline_runs, config["project"])

            pipeline_runs = []
            active_pipelines = []
            try:
                pipeline_runs = runs_future.result()
            except Exception as e:
                logger.warning("Failed to fetch pipeline runs: %s", e)
            try:
                active_pipelines = active_future.result()
            except Exception as e:
                logger.warning("Failed to fetch active pipelines: %s", e)

        return {"ok": True, "pipeline_runs": pipeline_runs, "active_pipelines": active_pipelines}

    except Exception as e:
        return {"ok": False, "error": str(e)}


def refresh_ado_pipelines():
    """Lightweight poll - fetch only active/queued pipeline runs.

    Used by the 60s auto-poll on the Pipelines tab.

    Returns:
        dict with active_pipelines list or error.
    """
    try:
        sys.path.insert(0, str(TOOLS_DIR))
        from ado_collector import load_config, ADOClient, ADOConfigError
        sys.path.remove(str(TOOLS_DIR)) if str(TOOLS_DIR) in sys.path else None
    except ImportError as e:
        return {"ok": False, "error": f"Failed to import ado modules: {e}"}

    try:
        config = load_config()
    except Exception as e:
        return {"ok": False, "error": str(e)}

    try:
        client = ADOClient(config["org"], pat=config.get("pat"), use_entra=config.get("use_entra", False))
        active_pipelines = client.get_active_pipeline_runs(config["project"])
        return {"ok": True, "active_pipelines": active_pipelines}
    except Exception as e:
        return {"ok": False, "error": str(e)}
