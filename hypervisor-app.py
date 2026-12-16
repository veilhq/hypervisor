#!/usr/bin/env python3
"""
Hypervisor Desktop Application - PyWebView wrapper for the Hypervisor static site.

Provides a native OS window with:
- Live file watching and auto-rebuild on .md changes
- Checkbox write-back (toggle tasks directly in the rendered view)
- Metadata write-back (update Status fields from the UI)

Usage:
    pip install -r requirements-app.txt
    python hypervisor-app.py
"""

import json
import logging
import mimetypes
import os
import re
import subprocess
import sys
import threading
import time
import webbrowser
from pathlib import Path

import bottle
import webview

# ---------------------------------------------------------------------------
# Structured logging (shared ecosystem logger)
# ---------------------------------------------------------------------------
sys.path.insert(0, str(Path(__file__).parent.parent.resolve() / ".hyperkit" / "python"))
from hyper_logging import setup_logger  # noqa: E402
from window_chrome import apply_window_chrome  # noqa: E402
import app_commands  # noqa: E402
import app_registry  # noqa: E402
import run_state  # noqa: E402

logger = setup_logger("hypervisor")

# Dedicated LAN-sharing access log -> .hyperspace/.logs/lan.log. Every request
# from a non-local (LAN) client is recorded here with its address, path, and
# outcome, so the operator can see who connected, what they reached, and any
# denied/blocked attempts. Surfaces automatically in the log viewer.
lan_logger = setup_logger("lan")

# Dedicated WebView (renderer/Chromium) diagnostics log -> .hyperspace/.logs/
# webview.log. Renderer-side errors forwarded from client-diagnostics.js via the
# log_client_error bridge, plus crash-reporter setup, land here - isolated from
# hypervisor.log build noise. Surfaces automatically in the Control Panel Logs
# tab (it globs *.log). "WebView" becomes a source filter there.
webview_logger = setup_logger("webview")

import webview.http

from site_utils.config import HYPERSPACE_ROOT, OUTPUT_DIR, ASSETS_DIR, CHANGELOG_CACHE_FILE
from site_utils.claude_changelog import (
    load_claude_changelog,
    installed_claude_version,
    update_claude_cli as _update_claude_cli,
    version_key,
)
from site_utils.file_utils import read_md, _extract_assignee_from_text
from site_utils.work_items import mark_done as _mark_done
from site_utils.external_files import import_external_file as _import_external, delete_external_file as _delete_external
from site_utils.ideas import delete_idea as _delete_idea
from build import full_build, build_single_file, build_files
from watcher import FileWatcher


# ---------------------------------------------------------------------------
# LAN sharing allowlist
# ---------------------------------------------------------------------------
# When the site is reached from another machine on the LAN (not the operator's
# own webview on localhost), only document content under these top-level
# directories is served. Everything else - work items, ideas, research, etc. -
# is 404'd at the request layer so a guessed URL cannot expose it. Shared
# infrastructure (the SPA shell, JS, CSS, fonts, search index) always serves,
# since without it the allowlisted pages cannot render.
from site_utils.lan_access import (  # noqa: E402
    SHARE_DIRS, ALLOW, FORBIDDEN, INVALID_PAGE, NOT_FOUND, OFFLINE_PAGE, SEARCH,
    decide_lan_access,
)


def _lan_access_key() -> str:
    """Read the operator-chosen LAN access key from preferences.json.

    Read fresh on each request so changing the key in the UI takes effect
    without an app restart. Empty string means no key is set.
    """
    prefs_path = OUTPUT_DIR.parent / "preferences.json"
    if not prefs_path.exists():
        return ""
    try:
        prefs = json.loads(prefs_path.read_text(encoding="utf-8"))
        return str(prefs.get("lanAccessKey", "") or "").strip()
    except (json.JSONDecodeError, OSError):
        return ""


def _own_ip_addresses() -> set:
    """Return this machine's own IP addresses (loopback + LAN interfaces).

    Cached after first computation. Used to recognize the operator's own
    requests as local even when the webview loads via the LAN IP rather than
    127.0.0.1 - a request whose source IP is one of THIS machine's addresses
    came from this machine. Coworkers connect with their own (different) source
    IPs and remain gated.
    """
    global _OWN_IPS_CACHE
    try:
        return _OWN_IPS_CACHE
    except NameError:
        pass
    ips = {"127.0.0.1", "::1", "localhost"}
    try:
        import socket
        hostname = socket.gethostname()
        for info in socket.getaddrinfo(hostname, None):
            ips.add(info[4][0])
        # Also the resolved hostname IP directly.
        try:
            ips.add(socket.gethostbyname(hostname))
        except Exception:
            pass
    except Exception:
        pass
    globals()["_OWN_IPS_CACHE"] = ips
    return ips


# Fixed port the app's server binds to (also used to build the shareable URL).
LAN_PORT = 8420


def _lan_ip() -> str:
    """Best-guess routable LAN IP for building the shareable URL.

    Prefers a private-range IPv4 address (10.*, 172.16-31.*, 192.168.*) over
    loopback/link-local. Falls back to 127.0.0.1 if none is found.
    """
    import ipaddress
    candidates = []
    for ip in _own_ip_addresses():
        if ip in ("localhost", "::1", "127.0.0.1"):
            continue
        try:
            addr = ipaddress.ip_address(ip)
        except ValueError:
            continue
        if addr.version == 4 and addr.is_private and not addr.is_link_local:
            candidates.append(ip)
    return candidates[0] if candidates else "127.0.0.1"


def _lan_access_url(key: str) -> str:
    """Build the URL a coworker opens to reach the shared site.

    Includes the ?key= param when a key is set; returns the bare URL otherwise.
    """
    base = "http://%s:%d/" % (_lan_ip(), LAN_PORT)
    return base + ("?key=" + key if key else "")


def _denial_page(message: str) -> str:
    """Return a standalone black page with dimmed centered text.

    Served to LAN visitors in place of the app when access is denied, so they
    see a clear message instead of a raw browser error or a half-loaded app.
    """
    return (
        "<!doctype html><html><head><meta charset='utf-8'>"
        "<meta name='viewport' content='width=device-width,initial-scale=1'>"
        "<title>hypervisor</title>"
        "<style>"
        "html,body{margin:0;height:100%;background:#030305;}"
        "body{display:flex;align-items:center;justify-content:center;"
        "font-family:'Departure Mono','JetBrains Mono','Cascadia Code',"
        "'Courier New',monospace;}"
        ".m{color:#666;font-size:0.9rem;letter-spacing:0.15em;"
        "text-transform:lowercase;}"
        "</style></head><body>"
        "<div class='m'>" + message + "</div>"
        "</body></html>"
    )


def _request_is_local(remote_addr: str) -> bool:
    """True if the request originates from the operator's own machine.

    The operator's own webview gets the full site. It may connect via
    127.0.0.1 or via one of this machine's own LAN IPs (depending on how the
    window URL resolved), so both count as local. Coworkers connect with a
    different source IP and are treated as LAN (subject to the allowlist).
    """
    if not remote_addr:
        return False
    return remote_addr in _own_ip_addresses()


def _launch_app(app_id: str) -> dict:
    """Launch a registry app, or focus its window when it is already running (see run_state.launch)."""
    return run_state.launch(app_id, logger)


def _rag_index_status(db_path: Path) -> dict:
    """Read the RAG database read-only: size, document and chunk counts, last index time."""
    import sqlite3
    if not db_path.exists():
        return {"ok": True, "exists": False, "db_bytes": 0, "documents": 0, "chunks": 0, "last_indexed": None}
    try:
        conn = sqlite3.connect("file:%s?mode=ro" % db_path.as_posix(), uri=True, timeout=2)
        try:
            documents, last_indexed = conn.execute(
                "SELECT COUNT(*), MAX(indexed_at) FROM doc_hashes").fetchone()
            chunks = conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]
        finally:
            conn.close()
    except sqlite3.Error as e:
        logger.warning("rag_status could not read %s: %s", db_path, e)
        return {"ok": False, "error": str(e)}
    return {"ok": True, "exists": True, "db_bytes": db_path.stat().st_size,
            "documents": documents, "chunks": chunks, "last_indexed": last_indexed}


def _filtered_search_index_json(root_path: str) -> str:
    """Return the search index JSON containing only allowlisted entries.

    The on-disk search-index.json indexes the ENTIRE hyperspace (titles +
    body snippets). Serving it unfiltered to the LAN would leak every doc's
    content via search, bypassing the path allowlist. This returns a copy
    keeping only entries whose `path` is under SHARE_DIRS.
    """
    idx_path = os.path.join(root_path, "search-index.json")
    try:
        with open(idx_path, "r", encoding="utf-8") as f:
            entries = json.load(f)
    except (OSError, json.JSONDecodeError):
        return "[]"
    kept = []
    for e in entries:
        p = str(e.get("path", "")).replace("\\", "/")
        top = p.split("/", 1)[0]
        if top in SHARE_DIRS:
            kept.append(e)
    return json.dumps(kept)


_GZIP_EXTS = {'.js', '.css', '.json', '.html'}
_GZIP_CACHE = {}
_GZIP_CACHE_LOCK = threading.Lock()


def _gzip_cached(full_path: str, st) -> bytes:
    """Return gzip bytes for a file, cached on path + mtime + size."""
    import gzip
    key = (full_path, st.st_mtime_ns, st.st_size)
    with _GZIP_CACHE_LOCK:
        data = _GZIP_CACHE.get(key)
    if data is None:
        with open(full_path, 'rb') as f:
            data = gzip.compress(f.read(), compresslevel=6, mtime=0)
        with _GZIP_CACHE_LOCK:
            for old in [k for k in _GZIP_CACHE if k[0] == full_path]:
                del _GZIP_CACHE[old]
            _GZIP_CACHE[key] = data
    return data


def _accepts_gzip(header: str) -> bool:
    """True when Accept-Encoding allows gzip (explicitly or via '*') with q > 0."""
    q_by_coding = {}
    for part in header.lower().split(','):
        coding, _, params = part.strip().partition(';')
        coding = coding.strip()
        if not coding:
            continue
        q = 1.0
        for param in params.split(';'):
            key, _, val = param.strip().partition('=')
            if key.strip() == 'q':
                try:
                    q = float(val.strip())
                except ValueError:
                    q = 0.0
        q_by_coding[coding] = q
    if 'gzip' in q_by_coding:
        return q_by_coding['gzip'] > 0
    return q_by_coding.get('*', 0.0) > 0


def _etag_matches(header: str, etag: str) -> bool:
    if header.strip() == '*':
        return True
    bare = etag[2:] if etag.startswith('W/') else etag
    for tok in header.split(','):
        tok = tok.strip()
        if (tok[2:] if tok.startswith('W/') else tok) == bare:
            return True
    return False


def _static_response(file: str, root: str):
    """Serve a site file with ETag/Last-Modified revalidation (304) and
    cached gzip for text assets. Cache-Control: no-cache keeps content fresh."""
    import email.utils
    root_abs = os.path.join(os.path.abspath(root), '')
    full_path = os.path.abspath(os.path.join(root_abs, file.strip('/\\')))
    if not full_path.startswith(root_abs):
        return bottle.HTTPError(403, "Access denied.")
    st = os.stat(full_path)
    gz = (
        os.path.splitext(file)[1].lower() in _GZIP_EXTS
        and _accepts_gzip(bottle.request.headers.get('Accept-Encoding', ''))
        and not bottle.request.headers.get('Range')
    )
    etag = 'W/"%x-%x%s"' % (st.st_mtime_ns, st.st_size, '-gz' if gz else '')
    last_mod = email.utils.formatdate(int(st.st_mtime), usegmt=True)

    inm = bottle.request.headers.get('If-None-Match')
    if inm is not None:
        fresh = _etag_matches(inm, etag)
    else:
        ims = bottle.request.headers.get('If-Modified-Since')
        try:
            ims_dt = email.utils.parsedate_to_datetime(ims) if ims else None
            fresh = ims_dt is not None and int(st.st_mtime) <= int(ims_dt.timestamp())
        except (TypeError, ValueError, OverflowError):
            fresh = False
    if fresh:
        resp = bottle.HTTPResponse(status=304)
        if gz:
            resp.set_header('Vary', 'Accept-Encoding')
    elif gz:
        body = _gzip_cached(full_path, st)
        resp = bottle.HTTPResponse(body)
        mime = mimetypes.guess_type(file)[0] or 'application/octet-stream'
        resp.set_header('Content-Type', mime + '; charset=UTF-8')
        resp.set_header('Content-Encoding', 'gzip')
        resp.set_header('Content-Length', str(len(body)))
        resp.set_header('Vary', 'Accept-Encoding')
    else:
        resp = bottle.static_file(file, root=root)
    resp.set_header('ETag', etag)
    resp.set_header('Last-Modified', last_mod)
    resp.set_header('Cache-Control', 'no-cache')
    return resp


# ---------------------------------------------------------------------------
# Custom BottleServer - adds a 404 handler that serves site/404.html
# ---------------------------------------------------------------------------

class _HypervisorBottleServer(webview.http.BottleServer):
    """BottleServer subclass that serves site/404.html for missing paths
    instead of Bottle's default white error page."""

    @classmethod
    def start_server(cls, urls, http_port, keyfile=None, certfile=None):
        try:
            from webview import settings as _settings
        except ImportError:
            from webview import _settings

        from webview.util import abspath, is_app, is_local_url

        apps = [u for u in urls if is_app(u)]
        server = cls()

        if len(apps) > 0:
            # WSGI app mode - delegate to parent unchanged
            return super().start_server(urls, http_port, keyfile, certfile)

        # --- Static file mode: replicate parent logic + add 404 handler ---
        local_urls = [u for u in urls if is_local_url(u)]
        common_path = (
            os.path.dirname(os.path.commonpath(local_urls)) if len(local_urls) > 0 else None
        )
        server.root_path = abspath(common_path) if common_path is not None else None

        app = bottle.Bottle()

        @app.post(f'/js_api/{server.uid}')
        def js_api():
            # The PyWebView bridge is for the operator's own local webview only.
            # It is never a legitimate call path for a LAN visitor, so reject
            # any non-local origin outright - this keeps the bridge surface off
            # the network entirely rather than relying on the callback registry
            # being unreachable in practice.
            if not _request_is_local(bottle.request.remote_addr):
                lan_logger.warning("BLOCK %s  js_api  (bridge blocked for LAN)",
                                   bottle.request.remote_addr or "?")
                return bottle.HTTPError(403, "Forbidden")
            bottle.response.headers['Access-Control-Allow-Origin'] = '*'
            bottle.response.headers['Access-Control-Allow-Methods'] = (
                'PUT, GET, POST, DELETE, OPTIONS'
            )
            bottle.response.headers['Access-Control-Allow-Headers'] = (
                'Origin, Accept, Content-Type, X-Requested-With, X-CSRF-Token'
            )
            body = json.loads(bottle.request.body.read().decode('utf-8'))
            if body['uid'] in server.js_callback:
                return json.dumps(server.js_callback[body['uid']](body))

        @app.route('/lan-mode')
        def lan_mode():
            """Report whether the requester is a LAN (non-local) client.

            The client uses this to strip the full-workspace nav rail for LAN
            visitors - they navigate the shared surface via the Project Context
            dashboard, not the whole-hyperspace nav. Localhost gets lan=false
            and keeps the full nav.
            """
            bottle.response.content_type = 'application/json'
            bottle.response.set_header('Cache-Control', 'no-cache, no-store, must-revalidate')
            is_lan = not _request_is_local(bottle.request.remote_addr)
            return json.dumps({"lan": is_lan})

        @app.route('/')
        @app.route('/<file:path>')
        def asset(file='index.html'):
            if not server.root_path:
                return ''

            # LAN access control. The decision is made by decide_lan_access; this
            # route applies logging, cookies and responses. A valid ?key= plants
            # the auth cookie on the served file response (static_file() returns a
            # fresh HTTPResponse, so the cookie is applied there).
            _plant_cookie = None
            _is_local = _request_is_local(bottle.request.remote_addr)
            if not _is_local:
                addr = bottle.request.remote_addr or "?"
                _dec = decide_lan_access(
                    _is_local, file,
                    bottle.request.query.get('key', ''),
                    bottle.request.get_cookie('lan_access_key', ''),
                    _lan_access_key(),
                )
                _plant_cookie = _dec.plant_cookie
                if _dec.key_accepted:
                    lan_logger.info("AUTH  %s  (key accepted, cookie set)", addr)
                if _dec.log_level:
                    _args = (addr, file) if _dec.log_with_path else (addr,)
                    getattr(lan_logger, _dec.log_level)(_dec.log_fmt, *_args)
                if _dec.cookie_on_response:
                    bottle.response.set_cookie('lan_access_key', _dec.plant_cookie, path='/', httponly=True)
                if _dec.action in (OFFLINE_PAGE, INVALID_PAGE):
                    bottle.response.content_type = 'text/html; charset=utf-8'
                    return _denial_page("visor is offline" if _dec.action == OFFLINE_PAGE else "invalid code")
                if _dec.action == FORBIDDEN:
                    return bottle.HTTPError(403, "Forbidden")
                if _dec.action == NOT_FOUND:
                    return bottle.HTTPError(404, "Not found")
                if _dec.action == SEARCH:
                    bottle.response.content_type = 'application/json'
                    bottle.response.set_header('Cache-Control', 'no-cache, no-store, must-revalidate')
                    return _filtered_search_index_json(server.root_path)
                file = _dec.path


            # Check if the file exists on disk
            full_path = os.path.join(server.root_path, file)
            if os.path.isfile(full_path):
                resp = _static_response(file, server.root_path)
                if _plant_cookie:
                    resp.set_cookie('lan_access_key', _plant_cookie, path='/', httponly=True)
                return resp

            # SPA fallback: for HTML page requests that don't match a real file,
            # serve index.html so the client-side router can handle the path.
            # Static assets (.js, .css, .json, .ico, etc.) should still 404.
            ext = os.path.splitext(file)[1].lower()
            static_extensions = {'.js', '.css', '.json', '.ico', '.png', '.jpg', '.svg', '.woff', '.woff2', '.ttf'}
            if ext in static_extensions:
                # Real static file not found - let Bottle return 404
                return bottle.static_file(file, root=server.root_path)

            # HTML navigation request - serve the SPA shell
            resp = _static_response('index.html', server.root_path)
            if _plant_cookie:
                resp.set_cookie('lan_access_key', _plant_cookie, path='/', httponly=True)
            return resp

        # --- Custom 404: serve the SPA shell for missing routes ---
        @app.error(404)
        def custom_404(error):
            if server.root_path:
                shell = os.path.join(server.root_path, 'index.html')
                if os.path.isfile(shell):
                    bottle.response.content_type = 'text/html; charset=utf-8'
                    with open(shell, 'r', encoding='utf-8') as f:
                        return f.read()
            return error.body

        server.root_path = abspath(common_path) if common_path is not None else None
        server.port = http_port or webview.http._get_random_port()

        if keyfile and certfile:
            server_adapter = webview.http.SSLWSGIRefServer()
            server_adapter.port = server.port
            setattr(server_adapter, 'pywebview_keyfile', keyfile)
            setattr(server_adapter, 'pywebview_certfile', certfile)
        else:
            server_adapter = webview.http.ThreadedAdapter

        server.thread = threading.Thread(
            target=lambda: bottle.run(
                app=app, server=server_adapter, host='0.0.0.0', port=server.port,
                quiet=not _settings.get('debug', False)
            ),
            daemon=True,
        )
        server.thread.start()

        server.running = True
        protocol = 'https' if keyfile and certfile else 'http'
        server.address = f'{protocol}://127.0.0.1:{server.port}/'
        cls.common_path = common_path
        server.js_api_endpoint = f'{server.address}js_api/{server.uid}'

        return server.address, common_path, server


class HypervisorAPI:
    """Python <-> JavaScript bridge exposed to the PyWebView window.

    Methods on this class are callable from JavaScript via window.pywebview.api.
    """

    def __init__(self, watcher):
        self._window = None
        self._watcher = watcher
        self._prefs_lock = __import__("threading").Lock()
        self._writeback_lock = __import__("threading").Lock()

    def set_window(self, window):
        """Set the window reference after creation (needed for evaluate_js)."""
        self._window = window

    def log_client_error(self, payload):
        """Log a renderer-side error/diagnostic into hypervisor.log.

        Called from the JS crash-capture module (client-diagnostics.js) on
        window.onerror, unhandledrejection, and visibility/memory signals, so
        renderer failures that precede a WebView2 crash are captured server-side
        (the renderer process log is otherwise lost when it dies).

        Args:
            payload: dict with keys like kind, message, source, line, col,
                     stack, url. Tolerant of partial/missing fields.
        """
        try:
            if isinstance(payload, str):
                payload = {"kind": "error", "message": payload}
            payload = payload or {}
            kind = str(payload.get("kind", "error"))
            msg = str(payload.get("message", ""))
            url = str(payload.get("url", ""))
            src = str(payload.get("source", ""))
            line = payload.get("line", "")
            col = payload.get("col", "")
            stack = str(payload.get("stack", ""))
            webview_logger.error(
                "client-%s @ %s :: %s (%s:%s:%s)%s",
                kind, url, msg, src, line, col,
                ("\n" + stack) if stack else "",
            )
        except Exception as e:  # never let logging crash the bridge
            webview_logger.error("log_client_error failed: %s", e)
        return True

    def _broadcast_js(self, js_code):
        """Evaluate JS in all open windows."""
        for win in webview.windows:
            try:
                win.evaluate_js(js_code)
            except (OSError, RuntimeError) as e:
                logger.debug("JS broadcast failed for window %s: %s", win.title, e)

    def toggle_checkbox(self, file_path, line_number, checked):
        """Toggle a task checkbox in the source .md file.

        Args:
            file_path: Path relative to .hyperspace/ (e.g. "work/to-do/item/story.md")
            line_number: 0-indexed line number in the source file
            checked: True if the box is currently checked (will be unchecked), False if open (will be checked)
        """
        full_path = HYPERSPACE_ROOT / file_path
        if not full_path.exists():
            return {"ok": False, "error": f"File not found: {file_path}"}

        # Serialize all write operations on the same file - PyWebView dispatches
        # bridge calls on worker threads, so rapid checkbox clicks can race.
        with self._writeback_lock:
            # Tell the watcher to ignore events for this file - covers both the
            # immediate write and any delayed filesystem notifications on Windows.
            self._watcher.ignore_path(str(full_path), grace_seconds=2.0)

            lines = read_md(full_path).splitlines()

            if line_number < 0 or line_number >= len(lines):
                return {"ok": False, "error": f"Line {line_number} out of range"}

            line = lines[line_number]
            if checked:
                lines[line_number] = line.replace("- [x]", "- [ ]", 1).replace("- [X]", "- [ ]", 1)
            else:
                lines[line_number] = line.replace("- [ ]", "- [x]", 1)

            full_path.write_text("\n".join(lines) + "\n", encoding="utf-8")

        # Rebuild the HTML on disk in the background - no page reload.
        # The JS side already did an optimistic visual toggle, so reloading
        # would just cause a content blink for no benefit.
        threading.Thread(target=_locked_build_single, args=(file_path,), daemon=True).start()

        return {"ok": True}

    def update_metadata(self, file_path, field, value):
        """Update a metadata field in the source .md file's header.

        Args:
            file_path: Path relative to .hyperspace/ (e.g. "work/to-do/item/idea.md")
            field: Metadata field name (e.g. "Status")
            value: New value for the field
        """
        with self._writeback_lock:
            result = self._write_metadata_field(file_path, field, value, grace_seconds=2.0)
        if not result["ok"]:
            return result

        # Rebuild in the background - no page reload.
        # The JS side already updated the status text optimistically.
        threading.Thread(target=_locked_build_single, args=(file_path,), daemon=True).start()

        return {"ok": True}

    def _write_metadata_field(self, file_path, field, value, grace_seconds):
        """Rewrite (or insert) one "- Field: value" line in a document header.

        Caller must hold self._writeback_lock. Does not rebuild. Returns an
        ok/error dict so batch callers can collect per-file outcomes.
        """
        full_path = HYPERSPACE_ROOT / file_path
        if not full_path.exists():
            return {"ok": False, "error": f"File not found: {file_path}"}

        # Tell the watcher to ignore events for this file
        self._watcher.ignore_path(str(full_path), grace_seconds=grace_seconds)

        text = read_md(full_path)
        lines = text.splitlines()

        # Find the metadata line matching "- Field: value" pattern. The value may
        # be empty (a cleared Assignee), which must still match so a later set
        # rewrites the line instead of inserting a duplicate.
        pattern = re.compile(r'^(\s*-\s*' + re.escape(field) + r'\s*:\s*)(.*)$', re.IGNORECASE)
        found = False
        for i, line in enumerate(lines):
            m = pattern.match(line)
            if m:
                lines[i] = m.group(1) + value
                found = True
                break

        if not found:
            # Try to insert the field in the metadata block (after Assignee or Project)
            insert_after = None
            for i, line in enumerate(lines):
                if re.match(r'^\s*-\s*(Assignee|Project|Status)\s*:', line, re.IGNORECASE):
                    insert_after = i
                if line.strip() == '---' and insert_after is not None:
                    break
            if insert_after is not None:
                lines.insert(insert_after + 1, f"- {field}: {value}")
                found = True

        if not found:
            return {"ok": False, "error": f"Field '{field}' not found in {file_path}"}

        full_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return {"ok": True}

    def list_assignees(self):
        """Return the distinct Assignee names used across work items, sorted."""
        names = {}
        for path in (HYPERSPACE_ROOT / "work").rglob("*.md"):
            try:
                name = _extract_assignee_from_text(read_md(path))
            except Exception as e:
                logger.debug("assignee scan skipped %s: %s", path, e)
                continue
            if name:
                names.setdefault(name.casefold(), name)
        return sorted(names.values(), key=str.casefold)

    def update_metadata_bulk(self, file_paths, field, value):
        """Set one metadata field to the same value across many documents.

        Takes the writeback lock once, suppresses the watcher for every path,
        rewrites each file, then runs a single full rebuild instead of one
        background rebuild per file (N racing rebuilds would each regenerate
        the search/backlink indexes and parent list pages).

        Args:
            file_paths: List of paths relative to .hyperspace/
            field: Metadata field name (e.g. "Horizon")
            value: New value for the field

        Returns:
            {"ok": bool, "updated": int, "failed": int,
             "results": [{"path", "ok", "error"?}, ...]}
            "ok" is True only when every file succeeded.
        """
        if not file_paths:
            return {"ok": False, "error": "No files selected", "updated": 0, "failed": 0, "results": []}
        if "\n" in value or "\r" in value:
            return {"ok": False, "error": "Value must be a single line", "updated": 0, "failed": 0, "results": []}

        results = []
        with self._writeback_lock:
            for fp in file_paths:
                try:
                    res = self._write_metadata_field(fp, field, value, grace_seconds=5.0)
                except Exception as e:
                    logger.error("bulk metadata write failed for %s: %s", fp, e)
                    res = {"ok": False, "error": str(e)}
                entry = {"path": fp, "ok": res["ok"]}
                if not res["ok"]:
                    entry["error"] = res.get("error", "unknown error")
                results.append(entry)

        updated = sum(1 for r in results if r["ok"])
        failed = len(results) - updated
        logger.info("bulk metadata: %s=%s on %d files (%d failed)", field, value, updated, failed)

        if updated:
            try:
                _locked_full_build()
            except Exception as e:
                logger.error("rebuild after bulk metadata update failed: %s", e)

        return {"ok": failed == 0, "updated": updated, "failed": failed, "results": results}

    def flush_rebuild_queue(self):
        """Rebuild any queued file changes now instead of waiting out the hold."""
        flushed = self._watcher.flush()
        logger.info("rebuild queue flushed from UI: %d change(s)", flushed)
        return {"ok": True, "flushed": flushed}

    def rebuild(self):
        """Force a full site rebuild from the UI."""
        _locked_full_build()
        # Reload all open windows after rebuild
        for win in webview.windows:
            try:
                win.evaluate_js(
                    "try{sessionStorage.removeItem('__hv_splash_seen')}catch(e){};"
                    "window.location.reload();"
                )
            except (OSError, RuntimeError) as e:
                logger.debug("Reload broadcast failed for window %s: %s", win.title, e)
        return {"ok": True}

    def semantic_search(self, query, top_k=5, tags=None, doc_type=None, project=None, source_type=None):
        """Search hyperspace by meaning - direct Python call, no MCP round-trip.

        Called from the Hypervisor frontend (search bar, related sidebar) via
        window.pywebview.api.semantic_search(). Returns results directly since
        the RAG engine lives in the same process.

        Args:
            query: Natural language search query.
            top_k: Max results (default 5).
            tags: Filter by tags (AND logic).
            doc_type: Filter by document type.
            project: Filter by project name.
            source_type: Filter by 'doc' or 'kb'.

        Returns:
            List of dicts with: path, title, section, content, similarity,
            score, doc_type, source_type, tags, updated.
        """
        try:
            from hv_mcp.rag import get_rag
            rag = get_rag()
            return rag.search(
                query=query,
                top_k=top_k,
                tags=tags,
                doc_type=doc_type,
                project=project,
                source_type=source_type,
            )
        except Exception as e:
            logger.error("semantic_search bridge failed: %s", e)
            return []

    def mcp_status(self):
        """Current MCP service state for the topbar control."""
        try:
            return {"ok": True, **_mcp_service_status()}
        except Exception as e:
            logger.error("mcp_status failed: %s", e)
            return {"ok": False, "error": str(e)}

    def mcp_stop(self):
        """Stop the shared MCP service on explicit user request."""
        try:
            return _stop_mcp_service()
        except Exception as e:
            logger.error("mcp_stop failed: %s", e)
            return {"ok": False, "error": str(e)}

    def mcp_restart(self):
        """Bounce the shared MCP service, picking up any code changes."""
        try:
            return _start_mcp_service(replace=True)
        except Exception as e:
            logger.error("mcp_restart failed: %s", e)
            return {"ok": False, "error": str(e)}

    def mcp_start(self):
        """Start the MCP service if it isn't running; attach if it is."""
        try:
            return _start_mcp_service(replace=False)
        except Exception as e:
            logger.error("mcp_start failed: %s", e)
            return {"ok": False, "error": str(e)}

    def launch_app(self, app_id: str):
        """Launch a registry app by id, or focus it when already running (see _launch_app)."""
        return _launch_app(app_id)

    def app_status(self):
        """Run state of every registry app plus the MCP service, for the Control Panel.

        Each row also carries the newest ERROR line of its log and whether it has
        build and test commands.
        """
        rows = []
        for entry in app_registry.apps():
            row = run_state.status(entry.id)
            row.update(label=entry.label, kind=entry.kind)
            rows.append(row)
        mcp = _mcp_service_status()
        rows.append({"id": "mcp", "label": app_registry.get_app("mcp").label, "kind": "service",
                     "state": "running" if mcp["running"] else "stopped",
                     "pid": mcp["pid"], "uptime": None})
        for row in rows:
            entry = app_registry.get_app(row["id"])
            row.update(last_error=app_commands.last_error_line(entry.log_path),
                       has_build=bool(entry.build), has_test=bool(entry.test),
                       is_self=entry.id == "hypervisor")
        return rows

    def app_icons(self):
        """Inline brand-mark SVG for each registry app, keyed by id."""
        from site_utils.config import eco_app_icon_svg
        return {entry.id: eco_app_icon_svg(entry.id, "cp-app-icon") for entry in app_registry.apps()}

    def rebuild_app(self, app_id: str):
        """Run an app's build command in its folder; returns ok, exit_code, seconds, output."""
        lock = _rebuild_lock if app_id == "hypervisor" else None
        try:
            return app_commands.run_command(app_id, "build", logger, lock=lock)
        except Exception as e:
            logger.error("rebuild_app %s failed: %s", app_id, e)
            return {"ok": False, "error": str(e)}

    def run_app_tests(self, app_id: str):
        """Run an app's test command in its folder; returns ok, exit_code, seconds, output."""
        try:
            return app_commands.run_command(app_id, "test", logger)
        except Exception as e:
            logger.error("run_app_tests %s failed: %s", app_id, e)
            return {"ok": False, "error": str(e)}

    def open_app_folder(self, app_id: str):
        """Open an app's folder in File Explorer."""
        try:
            folder = app_registry.get_app(app_id).app_dir
        except KeyError:
            return {"ok": False, "error": "unknown app %s" % app_id}
        if not folder.is_dir():
            return {"ok": False, "error": "folder not found: %s" % folder}
        try:
            subprocess.Popen(["explorer", str(folder)])
        except OSError as e:
            logger.error("open_app_folder %s failed: %s", app_id, e)
            return {"ok": False, "error": str(e)}
        return {"ok": True}

    def rag_status(self):
        """Size, document and chunk counts, and last index time of the RAG index.

        Reads the database directly so the embedding model is never loaded.
        """
        from hv_mcp.config import STATE_DIR
        return _rag_index_status(STATE_DIR / "rag.db")

    def stop_app(self, app_id: str):
        """Ask an app to close, ending it after its stop timeout (see run_state.stop)."""
        try:
            if app_registry.get_app(app_id).kind != "app":
                return {"ok": False, "error": "%s is not an app" % app_id}
        except KeyError:
            return {"ok": False, "error": "unknown app %s" % app_id}
        return run_state.stop(app_id, logger=logger)

    def launch_hyperagent(self):
        """Launch Hyperagent (see _launch_app)."""
        return _launch_app("hyperagent")

    def launch_dither_widget(self):
        """Launch HyperField (see _launch_app)."""
        return _launch_app("hyperfield")

    def launch_hyperline(self):
        """Launch Hyperline (see _launch_app)."""
        return _launch_app("hyperline")

    def launch_hypernote(self):
        """Launch Hypernote (see _launch_app)."""
        return _launch_app("hypernote")

    def new_document_from_template(self, directory: str, template: str):
        """Open Hypernote on a template, exporting into the given hyperspace directory."""
        script = HYPERSPACE_ROOT / ".hypernote" / "hypernote.py"
        if not script.exists():
            return {"ok": False, "error": "hypernote.py not found"}
        try:
            subprocess.Popen(
                ["pythonw", str(script), "--template", template, "--dir", directory],
                cwd=str(script.parent),
                creationflags=subprocess.DETACHED_PROCESS | subprocess.CREATE_NO_WINDOW,
            )
            logger.info("new document from %s in %s", template, directory)
            return {"ok": True}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def launch_hypercycle(self):
        """Launch Hypercycle (see _launch_app)."""
        return _launch_app("hypercycle")

    def launch_hypereye(self):
        """Launch HyperEye (see _launch_app)."""
        return _launch_app("hypereye")

    def launch_hyperbridge(self):
        """Launch Hyperbridge (see _launch_app)."""
        return _launch_app("hyperbridge")

    def launch_dev(self, preset=None):
        """Launch the local dev environment.

        Args:
            preset: Preset name (e.g., 'full', 'cms', 'portal-only').
                    Skips the interactive menu and launches directly.
                    If None, opens the interactive launcher console.
        """
        launch_dir = HYPERSPACE_ROOT.parent / ".launch"
        launch_script = launch_dir / "launch.js"
        if not launch_script.exists():
            return {"ok": False, "error": ".launch/launch.js not found"}
        try:
            if preset:
                # Direct launch with preset - no interactive console needed
                subprocess.Popen(
                    ["node", str(launch_script), "--preset", preset],
                    cwd=str(HYPERSPACE_ROOT.parent),
                    creationflags=subprocess.CREATE_NEW_CONSOLE,
                )
            else:
                # Fallback to interactive menu
                script = HYPERSPACE_ROOT.parent / "launch.cmd"
                subprocess.Popen(
                    ["cmd", "/c", str(script)],
                    cwd=str(HYPERSPACE_ROOT.parent),
                    creationflags=subprocess.CREATE_NEW_CONSOLE,
                )
            return {"ok": True}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def import_external_file(self, filename, content, encoding="text"):
        """Import a dropped file into .external/ directory.

        Args:
            filename: Original filename (e.g., "meeting-notes.md", "chart.png")
            content: Text content, or base64 string when encoding="base64"
            encoding: "text" (default) or "base64" for images/binaries

        Returns:
            dict with ok/error status and path of imported file
        """
        try:
            result = _import_external(filename, content, encoding=encoding)
            if result["ok"]:
                _locked_full_build()
                self._broadcast_js("window.__hypervisorReload()")
            return result
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def delete_external_file(self, filename):
        """Delete a file from the .external/ directory.

        Args:
            filename: Filename relative to .external/ (e.g., "meeting-notes.md")

        Returns:
            dict with ok/error status
        """
        try:
            result = _delete_external(filename)
            if result["ok"]:
                _locked_full_build()
                self._broadcast_js("window.__hypervisorReload()")
            return result
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def delete_idea(self, filename):
        """Delete an idea file from the ideas/ directory.

        Used when an idea has been implemented or is no longer relevant.

        Args:
            filename: Filename relative to ideas/ (e.g., "my-cool-idea.md")

        Returns:
            dict with ok/error status
        """
        try:
            source_full = str(HYPERSPACE_ROOT / "ideas" / filename)
            self._watcher.ignore_path(source_full, grace_seconds=3.0)

            result = _delete_idea(filename)
            if result["ok"]:
                _locked_full_build()
                self._broadcast_js("window.__hypervisorReload()")
            return result
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def delete_document(self, file_path):
        """Delete a hyperspace document (.md file) from disk.

        Removes the source file, triggers a full rebuild, and navigates the
        UI back to the parent directory index.

        Args:
            file_path: Path relative to .hyperspace/ (e.g. "work/to-do/my-item.md")

        Returns:
            dict with ok status and the parent path navigated to, or error.
        """
        full_path = HYPERSPACE_ROOT / file_path
        if not full_path.exists():
            return {"ok": False, "error": f"File not found: {file_path}"}

        # Safety: only allow deletion of .md files within hyperspace
        if not file_path.endswith(".md"):
            return {"ok": False, "error": "Only .md files can be deleted"}

        # Resolve and verify the file is inside HYPERSPACE_ROOT
        resolved = full_path.resolve()
        if not str(resolved).startswith(str(HYPERSPACE_ROOT.resolve())):
            return {"ok": False, "error": "Path escapes hyperspace root"}

        try:
            # Suppress watcher before deletion
            self._watcher.ignore_path(str(full_path), grace_seconds=3.0)
            full_path.unlink()
        except Exception as e:
            return {"ok": False, "error": str(e)}

        # Full rebuild to remove the page from the site
        _locked_full_build()

        # Navigate to the parent directory index
        parent_rel = str(Path(file_path).parent).replace("\\", "/")
        nav_path = f"/{parent_rel}/index.html" if parent_rel != "." else "/index.html"

        win = webview.active_window()
        if win:
            win.evaluate_js(
                "if(window.__router){"
                "  window.__router.navigate('" + nav_path + "');"
                "  if(window.__hypervisorToast)window.__hypervisorToast({variant:'success',message:'deleted'});"
                "}else{window.location.href='" + nav_path + "';}"
            )

        return {"ok": True, "navigated_to": nav_path}

    def read_file(self, file_path):
        """Read raw markdown content from a hyperspace document.

        Args:
            file_path: Path relative to .hyperspace/ (e.g. "work/to-do/my-item.md")

        Returns:
            dict with ok status and content string, or error.
        """
        full_path = HYPERSPACE_ROOT / file_path
        if not full_path.exists():
            return {"ok": False, "error": f"File not found: {file_path}"}
        try:
            content = read_md(full_path)
            return {"ok": True, "content": content}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def write_file(self, file_path, content):
        """Write content to a hyperspace document.

        Persists the content to disk and triggers a single-file rebuild.
        The watcher is suppressed to avoid duplicate rebuilds.

        Args:
            file_path: Path relative to .hyperspace/ (e.g. "work/to-do/my-item.md")
            content: Full file content to write (UTF-8 string)

        Returns:
            dict with ok status, or error.
        """
        full_path = HYPERSPACE_ROOT / file_path
        if not full_path.exists():
            return {"ok": False, "error": f"File not found: {file_path}"}

        # Suppress watcher to avoid duplicate rebuild
        self._watcher.ignore_path(str(full_path), grace_seconds=2.0)

        try:
            full_path.write_text(content, encoding="utf-8")
        except Exception as e:
            return {"ok": False, "error": str(e)}

        # Rebuild in background
        threading.Thread(target=_locked_build_single, args=(file_path,), daemon=True).start()

        return {"ok": True}

    def save_theme_defaults(self, accent, palette_mode, bw_theme, mode=None, gradient_map=None, palette=None):
        """DEPRECATED: Theme state now lives entirely in preferences.json.
        Kept as a no-op for backward compat with any JS that still calls it.
        """
        return {"ok": True}

    def get_status(self):
        """Return current application status for diagnostics."""
        return {
            "ok": True,
            "hyperspace_root": str(HYPERSPACE_ROOT),
            "output_dir": str(OUTPUT_DIR),
            "site_exists": OUTPUT_DIR.exists(),
        }

    def toggle_fullscreen(self):
        """Toggle the window between fullscreen and windowed mode."""
        win = webview.active_window()
        if win:
            win.toggle_fullscreen()
        return {"ok": True}

    def _atomic_write_prefs(self, prefs_path, prefs):
        """Atomically persist the prefs dict to prefs_path (temp file + rename).

        On Windows, os.replace can raise PermissionError (WinError 5) when the
        destination is momentarily locked by another process holding a handle --
        an AV scanner, the file indexer, or a concurrent reader. The lock is
        transient, so retry with a short backoff before giving up rather than
        surfacing a spurious failure to the UI. Callers hold self._prefs_lock.
        """
        import time
        tmp_path = prefs_path.with_suffix(".tmp")
        tmp_path.write_text(json.dumps(prefs, indent=2), encoding="utf-8")
        last_err = None
        for attempt in range(5):
            try:
                tmp_path.replace(prefs_path)
                last_err = None
                break
            except PermissionError as err:
                last_err = err
                time.sleep(0.05 * (attempt + 1))
        if last_err is not None:
            # Clean up the temp file so a failed write doesn't leave a dangling
            # .tmp behind, then report the failure to the caller.
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass
            logger.error("preferences write failed after retries: %s", last_err)
            return {"ok": False, "error": str(last_err)}
        return {"ok": True}

    def save_preference(self, key, value):
        """Persist a user preference to disk so it survives app restarts.

        Preferences are stored in .hypervisor/preferences.json.
        Uses a lock + atomic write (temp file -> rename) to prevent concurrent
        bridge calls from reading a half-written file and nuking existing data.
        """
        prefs_path = OUTPUT_DIR.parent / "preferences.json"
        with self._prefs_lock:
            prefs = {}
            if prefs_path.exists():
                try:
                    prefs = json.loads(prefs_path.read_text(encoding="utf-8"))
                except (json.JSONDecodeError, OSError):
                    # File is corrupt or unreadable - DON'T overwrite blindly.
                    # Try once more after a brief pause (write may be in-flight).
                    import time
                    time.sleep(0.05)
                    try:
                        prefs = json.loads(prefs_path.read_text(encoding="utf-8"))
                    except (json.JSONDecodeError, OSError):
                        prefs = {}
            prefs[key] = value
            return self._atomic_write_prefs(prefs_path, prefs)

    def load_preferences(self):
        """Load all saved preferences from disk."""
        prefs_path = OUTPUT_DIR.parent / "preferences.json"
        if not prefs_path.exists():
            return {}
        try:
            return json.loads(prefs_path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            return {}

    def get_lan_key(self):
        """Return the current LAN access key (empty string if unset).

        Used by the 'share key' drawer control to prefill the current value and
        show the full access URL a coworker would open.
        """
        key = _lan_access_key()
        return {"ok": True, "key": key, "url": _lan_access_url(key)}

    def set_lan_key(self, key):
        """Set (or clear) the LAN sharing access key.

        Persists to preferences.json under 'lanAccessKey'. An empty value
        disables LAN sharing entirely (the server denies all non-local
        requests when no key is set). Read fresh by the server per request,
        so the change takes effect immediately without an app restart.
        """
        self.save_preference("lanAccessKey", (key or "").strip())
        _k = (key or "").strip()
        return {"ok": True, "key": _k, "url": _lan_access_url(_k)}

    def save_preferences_batch(self, updates):
        """Merge multiple preference keys into preferences.json in one write.

        Args:
            updates: Dict of {key: value} pairs to merge into the file.
                     Preserves all existing keys not in updates (e.g. userGradientMaps).
        """
        prefs_path = OUTPUT_DIR.parent / "preferences.json"
        with self._prefs_lock:
            prefs = {}
            if prefs_path.exists():
                try:
                    prefs = json.loads(prefs_path.read_text(encoding="utf-8"))
                except (json.JSONDecodeError, OSError):
                    import time
                    time.sleep(0.05)
                    try:
                        prefs = json.loads(prefs_path.read_text(encoding="utf-8"))
                    except (json.JSONDecodeError, OSError):
                        prefs = {}
            # Merge flat keys only - skip nested objects passed from JS
            for k, v in updates.items():
                if isinstance(v, str) or isinstance(v, (int, float, bool)):
                    prefs[k] = v
            return self._atomic_write_prefs(prefs_path, prefs)

    def get_user_gradient_maps(self):
        """DEPRECATED: User maps are now returned as part of load_preferences().
        Kept for backward compat with palette-generator.html.
        """
        prefs_path = OUTPUT_DIR.parent / "preferences.json"
        if not prefs_path.exists():
            return {}
        try:
            prefs = json.loads(prefs_path.read_text(encoding="utf-8"))
            return prefs.get("userGradientMaps", {})
        except (json.JSONDecodeError, OSError):
            return {}

    def save_user_gradient_map(self, key, data):
        """Save a user-created gradient map preset.

        Args:
            key: Unique key for the preset (kebab-case, e.g. 'my-sunset')
            data: Dict with name, description, accent, warm, cool, comp, and
                  optional semantics {success, warning, error, info}
        """
        prefs_path = OUTPUT_DIR.parent / "preferences.json"
        with self._prefs_lock:
            prefs = {}
            if prefs_path.exists():
                try:
                    prefs = json.loads(prefs_path.read_text(encoding="utf-8"))
                except (json.JSONDecodeError, OSError):
                    prefs = {}
            if "userGradientMaps" not in prefs:
                prefs["userGradientMaps"] = {}
            prefs["userGradientMaps"][key] = data
            result = self._atomic_write_prefs(prefs_path, prefs)
            if not result.get("ok"):
                return result
        return {"ok": True, "key": key}

    def delete_user_gradient_map(self, key):
        """Delete a user-created gradient map preset by key.

        Args:
            key: The preset key to remove.
        """
        prefs_path = OUTPUT_DIR.parent / "preferences.json"
        with self._prefs_lock:
            if not prefs_path.exists():
                return {"ok": False, "error": "No preferences file"}
            try:
                prefs = json.loads(prefs_path.read_text(encoding="utf-8"))
            except (json.JSONDecodeError, OSError):
                return {"ok": False, "error": "Failed to read preferences"}
            maps = prefs.get("userGradientMaps", {})
            if key not in maps:
                return {"ok": False, "error": f"Preset '{key}' not found"}
            del maps[key]
            prefs["userGradientMaps"] = maps
            return self._atomic_write_prefs(prefs_path, prefs)

    def mark_done(self, file_path):
        """Move a work item from work/to-do/ to work/done/ and update index.

        Delegates file operations to site_utils.work_items, then handles
        watcher suppression, rebuild, and UI navigation.

        Args:
            file_path: Path relative to .hyperspace/ (e.g. "work/to-do/my-item.md")
        """
        try:
            # Suppress watcher BEFORE the file operation to prevent race conditions.
            # The watcher seeing the source modification could trigger a build that
            # locks the file, blocking the rename/delete on Windows.
            source_full = str(HYPERSPACE_ROOT / file_path)
            filename = Path(file_path).name
            dest_full = str(HYPERSPACE_ROOT / "work" / "done" / filename)
            self._watcher.ignore_path(source_full, grace_seconds=3.0)
            self._watcher.ignore_path(dest_full, grace_seconds=3.0)

            result = _mark_done(file_path)
            if not result["ok"]:
                return result

            # Full rebuild + navigate to work/to-do index via SPA router
            _locked_full_build()
            win = webview.active_window()
            if win:
                win.evaluate_js(
                    "if(window.__router){"
                    "  window.__router.navigate('/work/to-do/index.html');"
                    "  if(window.__hypervisorToast)window.__hypervisorToast({variant:'success',message:'moved to done'});"
                    "}else{window.location.href='/work/to-do/index.html';}"
                )

            return {"ok": True, "new_path": result["new_path"]}

        except Exception as e:
            return {"ok": False, "error": str(e)}

    def mark_done_bulk(self, file_paths):
        """Move many work items from work/to-do/ to work/done/ in one pass.

        Suppresses the watcher for every source/dest pair up front, moves each
        file, then runs one full rebuild. Ineligible items (missing, not in
        work/to-do/, or already present in done/) are skipped and reported
        rather than aborting the batch. Navigation is left to the caller so
        the frontend can reload the list it is showing.

        Returns:
            {"ok": bool, "moved": int, "failed": int,
             "results": [{"path", "ok", "new_path"?, "error"?}, ...]}
        """
        if not file_paths:
            return {"ok": False, "error": "No files selected", "moved": 0, "failed": 0, "results": []}

        done_dir = HYPERSPACE_ROOT / "work" / "done"
        for fp in file_paths:
            self._watcher.ignore_path(str(HYPERSPACE_ROOT / fp), grace_seconds=5.0)
            self._watcher.ignore_path(str(done_dir / Path(fp).name), grace_seconds=5.0)

        results = []
        for fp in file_paths:
            try:
                res = _mark_done(fp)
            except Exception as e:
                logger.error("bulk mark done failed for %s: %s", fp, e)
                res = {"ok": False, "error": str(e)}
            entry = {"path": fp, "ok": res["ok"]}
            if res["ok"]:
                entry["new_path"] = res["new_path"]
            else:
                entry["error"] = res.get("error", "unknown error")
            results.append(entry)

        moved = sum(1 for r in results if r["ok"])
        failed = len(results) - moved
        logger.info("bulk mark done: %d moved, %d skipped", moved, failed)

        if moved:
            try:
                _locked_full_build()
            except Exception as e:
                logger.error("rebuild after bulk mark done failed: %s", e)

        return {"ok": failed == 0, "moved": moved, "failed": failed, "results": results}

    def open_in_explorer(self, file_path):
        """Open Windows File Explorer with the source file selected.

        Args:
            file_path: Path relative to .hyperspace/ (e.g. "work/to-do/item/idea.md")
        """
        import subprocess
        full_path = HYPERSPACE_ROOT / file_path
        if not full_path.exists():
            return {"ok": False, "error": f"File not found: {file_path}"}
        # Resolve to absolute path and normalize for Windows
        abs_path = str(full_path.resolve())
        try:
            subprocess.Popen(["explorer", "/select,", abs_path])
        except Exception as e:
            return {"ok": False, "error": str(e)}
        return {"ok": True}

    def open_in_new_window(self, path="/index.html"):
        """Open a document in a separate OS window.

        Args:
            path: URL path to open (e.g. "/work/to-do/my-item/index.html")
        """
        try:
            # Derive the server base URL from the main window's current URL
            current_url = self._window.get_current_url() or ""
            # Extract scheme + host + port (e.g. "http://127.0.0.1:54321")
            from urllib.parse import urlparse
            parsed = urlparse(current_url)
            base = f"{parsed.scheme}://{parsed.netloc}"
            url = base + path
            webview.create_window(
                "Hypervisor",
                url,
                js_api=self,
                width=1200,
                height=800,
                min_size=(800, 600),
            )
            return {"ok": True}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def open_external_url(self, url):
        """Open an external URL in the system's default browser.

        Args:
            url: Full URL string (must start with http:// or https://)
        """
        if not url or not url.startswith(("http://", "https://")):
            return {"ok": False, "error": "Invalid URL"}
        try:
            webbrowser.open(url)
        except Exception as e:
            return {"ok": False, "error": str(e)}
        return {"ok": True}

    def save_export(self, html_content, suggested_filename):
        """Save exported HTML content via a native Save As dialog.

        Args:
            html_content: The full HTML string to save
            suggested_filename: Suggested filename for the save dialog
        """
        if not self._window:
            return {"ok": False, "error": "No window available"}

        try:
            result = self._window.create_file_dialog(
                webview.SAVE_DIALOG,
                save_filename=suggested_filename,
                file_types=("HTML Files (*.html)",),
            )
            if result:
                # result is a string path on save dialog
                save_path = result if isinstance(result, str) else str(result)
                Path(save_path).write_text(html_content, encoding="utf-8")
                return {"ok": True, "path": save_path}
            else:
                return {"ok": False, "error": "cancelled"}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def save_export_zip(self, suggested_filename, source_rel_path):
        """Save a document as a zip containing a self-contained HTML page and its source markdown.

        The HTML is rendered server-side through the real site page template
        (build_export_page), so the exported layout always matches the live
        site. The CSS is inlined and the runtime stripped, producing a single
        standalone file.

        Args:
            suggested_filename: Suggested zip filename for the save dialog
            source_rel_path: Relative path to the source .md file within .hyperspace/
        """
        import zipfile
        import io

        from site_utils.markdown_processing import render_markdown
        from site_utils.file_utils import get_title, nice_name
        from site_utils.page_generation import build_export_page

        if not self._window:
            return {"ok": False, "error": "No window available"}

        # Read the source markdown from disk
        md_path = HYPERSPACE_ROOT / source_rel_path
        if not md_path.exists():
            return {"ok": False, "error": f"Source file not found: {source_rel_path}"}

        try:
            md_content = read_md(md_path)
        except Exception as e:
            return {"ok": False, "error": f"Failed to read source: {e}"}

        # Render the self-contained page through the real site template.
        try:
            rel_posix = str(source_rel_path).replace("\\", "/")
            title = get_title(md_content, nice_name(Path(rel_posix).name))
            content_html, toc_html = render_markdown(md_content, source_path=rel_posix)
            html_content = build_export_page(content_html, title, rel_posix, toc_html=toc_html)
        except Exception as e:
            logger.exception("export render failed for %s", source_rel_path)
            return {"ok": False, "error": f"Failed to render export: {e}"}

        try:
            result = self._window.create_file_dialog(
                webview.SAVE_DIALOG,
                save_filename=suggested_filename,
                file_types=("ZIP Archives (*.zip)",),
            )
            if not result:
                return {"ok": False, "error": "cancelled"}

            save_path = result if isinstance(result, str) else str(result)

            # Derive filenames for zip contents from the base name
            base_name = Path(suggested_filename).stem
            html_name = base_name + ".html"
            md_name = Path(source_rel_path).name

            # Build the zip in memory, then write to disk
            buf = io.BytesIO()
            with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
                zf.writestr(html_name, html_content)
                zf.writestr(md_name, md_content)

            Path(save_path).write_bytes(buf.getvalue())
            return {"ok": True, "path": save_path}

        except Exception as e:
            return {"ok": False, "error": str(e)}

    # --- Scratch Buffer / Daily Journal ---

    def open_scratch(self, date=None):
        """Load a scratch file by date, or today's file (creating if absent).

        Args:
            date: Optional date string "YYYY-MM-DD". Defaults to today.

        Returns:
            dict with ok, date, content, and whether the file was just created.
        """
        from datetime import datetime as _dt

        scratch_dir = HYPERSPACE_ROOT / ".scratch"
        scratch_dir.mkdir(exist_ok=True)

        target_date = date or _dt.now().strftime("%Y-%m-%d")
        file_path = scratch_dir / f"{target_date}.md"

        created = False
        if not file_path.exists():
            # Initialize with a header
            file_path.write_text(f"# Scratch \u2014 {target_date}\n\n", encoding="utf-8")
            created = True

        content = read_md(file_path)
        return {"ok": True, "date": target_date, "content": content, "created": created}

    def save_scratch(self, date, content):
        """Save scratch content for a given date.

        Args:
            date: Date string "YYYY-MM-DD"
            content: Full file content to write

        Returns:
            dict with ok status.
        """
        scratch_dir = HYPERSPACE_ROOT / ".scratch"
        scratch_dir.mkdir(exist_ok=True)

        file_path = scratch_dir / f"{date}.md"
        try:
            file_path.write_text(content, encoding="utf-8")
            return {"ok": True}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def list_scratch(self):
        """List all scratch files with dates and entry counts.

        Only files whose stem is a YYYY-MM-DD date are surfaced; stray non-date
        markdown (e.g. a report digest dropped into .scratch/) is skipped so it
        can't render as an "undefined NaN" row in the history view.

        Returns:
            dict with ok and files list [{date, entries, size}], newest first.
        """
        scratch_dir = HYPERSPACE_ROOT / ".scratch"
        if not scratch_dir.exists():
            return {"ok": True, "files": []}

        date_stem = re.compile(r"^\d{4}-\d{2}-\d{2}$")
        files = []
        for f in sorted(scratch_dir.glob("*.md"), reverse=True):
            # Date is the filename stem (YYYY-MM-DD). Skip anything that isn't a
            # daily scratch file - the history view formats the stem as a date.
            date = f.stem
            if not date_stem.match(date):
                logger.debug("list_scratch: skipping non-date file %s", f.name)
                continue
            content = read_md(f)
            # Count entries by counting ## HH:MM headings
            entries = content.count("\n## ")
            files.append({"date": date, "entries": entries, "size": len(content)})

        return {"ok": True, "files": files}

    def delete_scratch(self, date):
        """Delete a scratch file by date.

        Args:
            date: Date string "YYYY-MM-DD"

        Returns:
            dict with ok status.
        """
        scratch_dir = HYPERSPACE_ROOT / ".scratch"
        file_path = scratch_dir / f"{date}.md"

        if not file_path.exists():
            return {"ok": False, "error": f"Scratch file not found: {date}"}

        try:
            file_path.unlink()
            return {"ok": True}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def refresh_health_dashboard(self):
        """Fetch live hyperspace health analytics for the dashboard.

        Calls the hv_mcp analytics functions directly to return fresh data
        including health report, stale documents, and tag analytics.

        Returns:
            dict with health, stale, tags data and timestamp.
        """
        try:
            from datetime import datetime as _dt
            from hv_mcp.index import rebuild_index
            from hv_mcp.analytics import health_report, stale_documents, tag_analytics

            rebuild_index()

            return {
                "ok": True,
                "health": health_report(),
                "stale": stale_documents(days=30),
                "tags": tag_analytics(),
                "timestamp": _dt.now().strftime("%Y-%m-%d %H:%M"),
            }
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def refresh_claude_changelog(self):
        """Return Claude Code release notes for the viewer.

        Returns:
            dict with ok, versions (newest-first), installed (local CLI version
            or None), latest, source ("live", "cache", or "empty").
        """
        try:
            versions, source = load_claude_changelog()
            installed = installed_claude_version()
            latest = versions[0]["version"] if versions else None
            return {
                "ok": True,
                "versions": versions,
                "count": len(versions),
                "installed": installed,
                "latest": latest,
                "update_available": bool(
                    installed and latest and version_key(latest) > version_key(installed)),
                "source": source,
            }
        except Exception as e:
            logger.warning("refresh_claude_changelog failed: %s", e)
            return {"ok": False, "error": str(e)}

    def update_claude_cli(self):
        """Run `claude update` for the viewer's Update button.

        Returns:
            dict with ok, version (installed after the run), output.
        """
        logger.info("update_claude_cli: running claude update")
        result = _update_claude_cli()
        logger.info("update_claude_cli: ok=%s version=%s", result["ok"], result["version"])
        return result

    def refresh_changelog(self):
        """Return the persistent kiro-cli changelog archive for the viewer.

        Reads the archive written by hyperagent (which owns capture, since it
        detects CLI updates and talks to the binary). If the archive is empty
        or missing - e.g. no update has fired yet - falls back to a one-shot
        self-contained capture via `kiro-cli version --changelog=all` so the
        viewer isn't blank on first use.

        Returns:
            dict with ok, versions (newest-first), captured timestamp, source.
        """
        try:
            versions = self._read_changelog_cache()
            source = "cache"
            if not versions:
                versions = self._capture_changelog_fallback()
                source = "live" if versions else "empty"
            return {
                "ok": True,
                "versions": versions,
                "count": len(versions),
                "source": source,
            }
        except Exception as e:
            logger.warning("refresh_changelog failed: %s", e)
            return {"ok": False, "error": str(e)}

    def _read_changelog_cache(self):
        """Read the changelog archive JSON. Returns a list of version blocks."""
        if not CHANGELOG_CACHE_FILE.exists():
            return []
        try:
            data = json.loads(CHANGELOG_CACHE_FILE.read_text(encoding="utf-8"))
            return data.get("versions", []) if isinstance(data, dict) else []
        except Exception as e:
            logger.debug("_read_changelog_cache failed: %s", e)
            return []

    def _capture_changelog_fallback(self):
        """Self-contained one-shot capture when the archive is empty.

        Shells out to `kiro-cli version --changelog=all`, parses all version
        blocks, and writes them to the archive so subsequent reads hit cache.
        Kept independent of hyperagent's helpers to preserve app decoupling -
        hyperagent remains the primary writer via the update pipeline.
        """
        kiro = shutil.which("kiro-cli")
        if not kiro:
            fallback = Path(os.environ.get("USERPROFILE", "")) / ".kiro" / "bin" / "kiro-cli.exe"
            kiro = str(fallback) if fallback.exists() else None
        if not kiro:
            return []
        flags = 0x08000000 if os.name == "nt" else 0
        try:
            r = subprocess.run(
                [kiro, "version", "--changelog=all"],
                capture_output=True, text=True, timeout=10,
                creationflags=flags,
            )
            if r.returncode != 0 or not r.stdout.strip():
                return []
        except Exception as e:
            logger.debug("_capture_changelog_fallback subprocess failed: %s", e)
            return []

        blocks = self._parse_changelog_blocks(r.stdout)
        if not blocks:
            return []
        try:
            CHANGELOG_CACHE_FILE.parent.mkdir(parents=True, exist_ok=True)
            from datetime import datetime as _dt
            CHANGELOG_CACHE_FILE.write_text(json.dumps({
                "captured": _dt.now().strftime("%Y-%m-%dT%H:%M:%S"),
                "versions": blocks,
            }, indent=2), encoding="utf-8")
        except Exception as e:
            logger.debug("_capture_changelog_fallback write failed: %s", e)
        return blocks

    @staticmethod
    def _parse_changelog_blocks(text):
        """Parse `kiro-cli version --changelog` stdout into version blocks."""
        header_re = re.compile(r"^Version\s+(\S+)\s+\((\d{4}-\d{2}-\d{2})\)\s*$")
        entry_re = re.compile(r"^\s*-\s*(Added|Changed|Fixed|Security|Deprecated):\s*(.*)$")
        tag_re = re.compile(r"^\[([^\]]+)\]\s*(.*)$")
        blocks = []
        current = None
        for line in text.splitlines():
            h = header_re.match(line)
            if h:
                if current and current["entries"]:
                    blocks.append(current)
                current = {"version": h.group(1), "date": h.group(2), "entries": []}
                continue
            e = entry_re.match(line)
            if e and current is not None:
                body = e.group(2).strip()
                tag = None
                tm = tag_re.match(body)
                if tm:
                    tag = tm.group(1)
                    body = tm.group(2).strip()
                current["entries"].append({"type": e.group(1), "tag": tag, "text": body})
        if current and current["entries"]:
            blocks.append(current)
        return blocks

    def fix_violations(self, dry_run=True):
        """Run schema migration to auto-fix metadata violations.

        Handles fixable issues: Date->Created rename, bold->dash-prefixed,
        missing Created/Updated, date format normalization, metadata reordering.

        Does NOT fix: unknown tags, tag count issues, missing titles, unknown projects.

        Args:
            dry_run: If True, preview changes without writing. If False, apply fixes.

        Returns:
            dict with migration results including what was (or would be) fixed,
            plus remaining_violations that require manual intervention.
        """
        try:
            from hv_mcp.migration import migrate_document
            from hv_mcp.validation import validate_all

            result = migrate_document(path="all", dry_run=dry_run)
            result["ok"] = True

            # Include remaining violations that migration can't fix
            validation = validate_all()
            result["remaining_violations"] = validation.get("top_issues", [])
            result["total_violations"] = validation.get("violations", 0)

            return result
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def refresh_ado_sprint(self):
        """Fetch core sprint data (delegated to ado_bridge)."""
        from ado_bridge import refresh_ado_sprint
        return refresh_ado_sprint()

    def refresh_roadmap_progress(self):
        """Fetch Roadmap page ADO progress (delegated to ado_bridge)."""
        from ado_bridge import refresh_roadmap_progress
        return refresh_roadmap_progress()

    def refresh_ado_source(self):
        """Fetch source control data (delegated to ado_bridge)."""
        from ado_bridge import refresh_ado_source
        return refresh_ado_source()

    def refresh_ado_dashboard(self):
        """Full dashboard refresh (delegated to ado_bridge)."""
        from ado_bridge import refresh_ado_dashboard
        return refresh_ado_dashboard()

    def refresh_ado_pipelines_full(self):
        """Fetch recent + active pipeline runs (delegated to ado_bridge)."""
        from ado_bridge import refresh_ado_pipelines_full
        return refresh_ado_pipelines_full()

    def refresh_ado_pipelines(self):
        """Lightweight pipeline poll (delegated to ado_bridge)."""
        from ado_bridge import refresh_ado_pipelines
        return refresh_ado_pipelines()

    def set_range_token(self, token, base="dev"):
        """Seed the range monitoring session with a pasted portal access_token."""
        from range_bridge import set_range_token
        return set_range_token(token, base)

    def clear_range_token(self):
        """Drop the in-memory range monitoring session."""
        from range_bridge import clear_range_token
        return clear_range_token()

    def range_session_status(self):
        """Report whether a live range session exists (for restoring UI on reload)."""
        from range_bridge import range_session_status
        return range_session_status()

    def refresh_range(self):
        """Fetch range monitoring data (delegated to range_bridge)."""
        from range_bridge import refresh_range
        return refresh_range()

    def refresh_sessions(self):
        """Fetch active session counts by role (delegated to range_bridge)."""
        from range_bridge import refresh_sessions
        return refresh_sessions()

    def refresh_classrooms(self):
        """Fetch active classroom count (delegated to range_bridge)."""
        from range_bridge import refresh_classrooms
        return refresh_classrooms()


    # -----------------------------------------------------------------------
    # Sprint Management
    # -----------------------------------------------------------------------

    def end_sprint(self):
        """End the current sprint - cascade Horizon values forward.

        Called by the End Sprint button in the actions drawer.
        Returns a summary dict with transition counts.
        """
        try:
            import sys
            hypervisor_dir = Path(__file__).resolve().parent
            if str(hypervisor_dir) not in sys.path:
                sys.path.insert(0, str(hypervisor_dir))
            from hv_mcp.sprint import end_sprint as _end_sprint
            result = _end_sprint()
            if result.get("success"):
                logger.info("end_sprint completed: %d files updated", result.get("files_updated", 0))
            return result
        except Exception as e:
            logger.error("end_sprint failed: %s", e)
            return {"error": str(e)}

    # -----------------------------------------------------------------------
    # Logs (Control Panel Logs tab)
    # -----------------------------------------------------------------------

    def list_log_files(self):
        """List available log files in .hyperspace/.logs/.

        Returns:
            dict with ok and files list [{name, size_bytes, modified}].
        """
        log_dir = HYPERSPACE_ROOT / ".logs"
        if not log_dir.exists():
            return {"ok": True, "files": []}

        files = []
        for f in sorted(log_dir.glob("*.log")):
            try:
                stat = f.stat()
                files.append({
                    "name": f.name,
                    "size_bytes": stat.st_size,
                    "modified": stat.st_mtime,
                })
            except OSError:
                continue

        return {"ok": True, "files": files}

    def read_log_tail(self, filename, lines=200, after_line=0):
        """Read the last N lines from a log file, or lines after a given index.

        Args:
            filename: Log filename (e.g. "hypervisor.log") - must be in .logs/
            lines: Maximum number of lines to return (default 200)
            after_line: If > 0, return only lines after this index (for polling)

        Returns:
            dict with ok, lines list, and total_lines count.
        """
        log_dir = HYPERSPACE_ROOT / ".logs"
        log_path = log_dir / filename

        # Security: prevent path traversal
        try:
            log_path = log_path.resolve()
            if not str(log_path).startswith(str(log_dir.resolve())):
                return {"ok": False, "error": "Invalid filename"}
        except (OSError, ValueError):
            return {"ok": False, "error": "Invalid filename"}

        if not log_path.exists():
            return {"ok": True, "lines": [], "total_lines": 0}

        try:
            content = log_path.read_text(encoding="utf-8", errors="replace")
            all_lines = content.splitlines()
            total = len(all_lines)

            if after_line > 0:
                # Return only new lines since last poll
                result_lines = all_lines[after_line:]
            else:
                # Return last N lines
                result_lines = all_lines[-lines:] if len(all_lines) > lines else all_lines

            return {
                "ok": True,
                "lines": result_lines,
                "total_lines": total,
            }
        except Exception as e:
            return {"ok": False, "error": str(e)}


# Serializes every full/incremental rebuild (watcher, startup, and UI actions).
_rebuild_lock = threading.RLock()


def _locked_full_build():
    """Run a quiet full build under the shared rebuild lock."""
    with _rebuild_lock:
        return full_build(quiet=True)


def _locked_build_single(file_path):
    """Rebuild one document under the shared rebuild lock."""
    with _rebuild_lock:
        return build_single_file(file_path)


def _shell_fingerprint():
    """Hash the SPA shell (index.html, style.css, js/) with the build ID removed."""
    import hashlib
    try:
        build_id = json.loads((OUTPUT_DIR / "_build.json").read_text(encoding="utf-8"))["buildId"]
    except (OSError, ValueError, KeyError):
        build_id = None
    digest = hashlib.sha1()
    paths = [OUTPUT_DIR / "index.html", OUTPUT_DIR / "style.css"]
    paths += sorted((OUTPUT_DIR / "js").rglob("*.js"))
    for path in paths:
        try:
            data = path.read_bytes()
        except OSError:
            continue
        if build_id:
            data = data.replace(str(build_id).encode(), b"")
        digest.update(path.name.encode() + b"\0" + data)
    return digest.hexdigest()


def on_queue_changed(count, full):
    """Tell the UI how many changes are waiting in the rebuild queue (0 clears it)."""
    if not _window:
        return
    js = "if(window.__hvRebuildQueue)window.__hvRebuildQueue(%d,%s);" % (
        int(count), "true" if full else "false")
    try:
        for win in webview.windows:
            win.evaluate_js(js)
    except (OSError, RuntimeError) as e:
        logger.debug("Queue notice failed: %s", e)


def on_file_changed(rel_paths, full):
    """Callback from the file watcher with one batch of queued changes.

    Args:
        rel_paths: Relative paths of changed .md files to rebuild incrementally.
        full: True when a deletion, move, or HTML change requires a full rebuild.
    """
    global _window, _api

    with _rebuild_lock:
        if full:
            print("  File deleted or moved - full rebuild")
            full_build(quiet=True)
        elif rel_paths:
            print(f"  Files changed: {len(rel_paths)}")
            build_files(rel_paths)
        else:
            return

        # RAG incremental reindex (desktop-app path - fires alongside the MCP
        # server's watcher hook, but only one will do real work because the DB
        # uses content-hash dedup).
        if full:
            rag_msgs = [_rag_index_file(None)]
        else:
            rag_msgs = [_rag_index_file(p) for p in rel_paths]
    rag_msgs = [m for m in rag_msgs if m]
    if not rag_msgs:
        rag_msg = None
    elif len(rag_msgs) == 1:
        rag_msg = rag_msgs[0]
    else:
        rag_msg = "RAG indexed %d docs" % len(rag_msgs)
    rel_path = rel_paths[0] if len(rel_paths) == 1 and not full else None

    if _window:
        try:
            # With the SPA router, __hypervisorReload re-fetches the current fragment.
            # Show a toast notification after reload completes.
            if len(rel_paths) > 1 and not full:
                reload_toast = (
                    "window.__hypervisorReload();"
                    "if(window.__hypervisorToast)window.__hypervisorToast({variant:'info',message:'updated: " + str(len(rel_paths)) + " files',dedupeKey:'live-reload'});"
                )
            elif rel_path:
                safe_path = rel_path.replace("\\", "/").replace("'", "\\'")
                reload_toast = (
                    "window.__hypervisorReload();"
                    "if(window.__hypervisorToast)window.__hypervisorToast({variant:'info',message:'updated: " + safe_path + "',dedupeKey:'live-reload'});"
                )
            else:
                reload_toast = (
                    "window.__hypervisorReload();"
                    "if(window.__hypervisorToast)window.__hypervisorToast({variant:'info',message:'full rebuild complete',dedupeKey:'live-reload'});"
                )
            # RAG toast (separate from the reload toast - uses its own dedupeKey)
            rag_toast = ""
            if rag_msg:
                safe_rag = rag_msg.replace("'", "\\'")
                rag_toast = (
                    "if(window.__hypervisorToast)window.__hypervisorToast("
                    "{variant:'info',icon:'brain',message:'" + safe_rag + "',dedupeKey:'rag-index'});"
                )
            js_code = reload_toast + rag_toast
            for win in webview.windows:
                try:
                    win.evaluate_js(js_code)
                except (OSError, RuntimeError) as e:
                    logger.debug("Reload broadcast failed: %s", e)
        except (OSError, RuntimeError):
            pass  # Window may be closing during shutdown


def _rag_index_file(rel_path):
    """Index a single file into the RAG and return a toast message, or None.

    Returns None when the RAG hasn't been initialized yet (first semantic_search
    call triggers the cold build - until then the desktop app doesn't load the
    embedding model eagerly).
    """
    try:
        from hv_mcp.rag import is_initialized, is_indexable, get_rag
        if not is_initialized():
            return None
        if rel_path and not is_indexable(rel_path):
            return None
        rag = get_rag()
        if rel_path:
            n = rag.index_document(rel_path)
            if n > 0:
                short = rel_path.rsplit("/", 1)[-1].replace(".md", "")
                return f"RAG indexed {short} ({n} chunks)"
        else:
            # Full rebuild - just reindex changed documents
            result = rag.reindex_changed()
            indexed = result.get("documents_indexed", 0)
            if indexed > 0:
                return f"RAG reindexed {indexed} docs ({result.get('chunks_written', 0)} chunks)"
        return None
    except Exception as exc:
        from hv_mcp.rag import logger as rag_logger
        rag_logger.warning("desktop index failed: %s", exc)
        return None


# ---------------------------------------------------------------------------
# MCP Service Supervisor - launch the shared HTTP MCP server as a subprocess
# ---------------------------------------------------------------------------

_MCP_SERVER_SCRIPT = Path(__file__).parent / "mcp-server.py"
_MCP_LOCK = _MCP_SERVER_SCRIPT.parent / ".mcp_service_running"
_MCP_PORT = 8321
_mcp_service_proc: subprocess.Popen | None = None


def _pid_alive(pid: int) -> bool:
    """True if a process with this PID exists and has not exited."""
    return run_state.pid_alive(pid)


def _terminate_pid(pid: int) -> bool:
    """Terminate a process by PID, even one we hold no Popen handle for.

    Needed because the MCP service outlives the desktop app, so a freshly
    started Hypervisor must be able to stop a service a previous instance launched.
    """
    return run_state.terminate_pid(pid)


def _mcp_port_open(timeout: float = 0.3) -> bool:
    """True if something is accepting connections on the MCP port."""
    import socket
    try:
        with socket.create_connection(("127.0.0.1", _MCP_PORT), timeout=timeout):
            return True
    except OSError:
        return False


def _read_mcp_lock() -> int | None:
    """Return the PID from the lock file if it names a live process.

    Removes the lock file when it is stale or unparseable.
    """
    if not _MCP_LOCK.exists():
        return None
    try:
        pid = int(_MCP_LOCK.read_text(encoding="utf-8").strip().split("\n")[0])
    except (ValueError, OSError, IndexError):
        _MCP_LOCK.unlink(missing_ok=True)
        return None
    if _pid_alive(pid):
        return pid
    _MCP_LOCK.unlink(missing_ok=True)
    return None


def _mcp_service_status() -> dict:
    """Current MCP service state, for the bridge and the UI control."""
    pid = _read_mcp_lock()
    owned = _mcp_service_proc is not None and pid == _mcp_service_proc.pid
    return {
        "running": pid is not None,
        "pid": pid,
        "port": _MCP_PORT,
        "port_open": _mcp_port_open(),
        "owned": owned,
    }


def _start_mcp_service(replace: bool = True) -> dict:
    """Launch the shared MCP HTTP service, replacing any running instance.

    The service deliberately outlives the desktop app (see _stop_mcp_service),
    so on startup we replace whatever is already running. That guarantees the
    live service reflects current code - without it, editing mcp-server.py and
    restarting Hypervisor would silently keep serving the old code, because the
    lock-file check would find the previous instance and skip launching.

    Pass replace=False to attach to an existing service instead of bouncing it.
    """
    global _mcp_service_proc

    existing = _read_mcp_lock()
    if existing is not None:
        if not replace:
            logger.info("MCP service already running (PID %d), attaching", existing)
            return {"ok": True, "pid": existing, "action": "attached"}
        logger.info(
            "replacing running MCP service (PID %d) so the service picks up current code",
            existing,
        )
        _terminate_pid(existing)
        # Wait for the port to actually free. The new process exits(1) if it
        # finds the port taken, so launching early guarantees a dead service.
        for _ in range(20):
            if not _mcp_port_open():
                break
            time.sleep(0.25)
        else:
            logger.error(
                "port %d still held 5s after terminating PID %d - not launching",
                _MCP_PORT, existing,
            )
            return {"ok": False, "error": f"port {_MCP_PORT} still in use after terminate"}
        _MCP_LOCK.unlink(missing_ok=True)

    # Orphan guard: port busy with no valid lock file. Can happen if the lock
    # was removed while the process lived, or a stray instance is up. Launching
    # anyway would just produce an immediate exit(1).
    if _mcp_port_open():
        logger.error(
            "port %d is in use but no valid lock file exists - a stray MCP "
            "instance may be running. Not launching.", _MCP_PORT,
        )
        return {"ok": False, "error": f"port {_MCP_PORT} in use by an unknown process"}

    logger.info("launching MCP HTTP service")
    _mcp_service_proc = subprocess.Popen(
        [sys.executable, str(_MCP_SERVER_SCRIPT), "--http"],
        cwd=str(_MCP_SERVER_SCRIPT.parent),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        stdin=subprocess.DEVNULL,
    )
    pid = _mcp_service_proc.pid
    logger.info("MCP service launched (PID %d)", pid)

    # Wait for readiness (port accepting connections)
    for _ in range(20):  # up to 10 seconds
        time.sleep(0.5)
        if _mcp_service_proc.poll() is not None:
            code = _mcp_service_proc.returncode
            logger.error(
                "MCP service exited during startup (code %d). "
                "Hypervisor tools will be unavailable to agent sessions.", code,
            )
            _mcp_service_proc = None
            return {"ok": False, "error": f"service exited during startup (code {code})"}
        if _mcp_port_open():
            logger.info("MCP service ready (port %d accepting connections)", _MCP_PORT)
            return {"ok": True, "pid": pid, "action": "launched"}

    logger.warning(
        "MCP service did not become ready within 10s. "
        "It may still be loading - tools might be temporarily unavailable."
    )
    return {"ok": True, "pid": pid, "action": "launched", "warning": "not ready within 10s"}


def _stop_mcp_service() -> dict:
    """Stop the MCP service.

    Deliberately NOT called when Hypervisor's window closes. The MCP service is
    shared - agent sessions depend on it - so tying its lifetime to a GUI window
    silently removes every hyperspace tool from every running session. It is
    stopped only on explicit request, or replaced on the next app start.

    Handles both the case where we own the Popen handle and the case where the
    service was launched by a previous Hypervisor instance.
    """
    global _mcp_service_proc

    if _mcp_service_proc is not None:
        pid = _mcp_service_proc.pid
        logger.info("stopping MCP service (PID %d, owned)", pid)
        try:
            _mcp_service_proc.terminate()
            _mcp_service_proc.wait(timeout=5)
        except (subprocess.TimeoutExpired, OSError):
            try:
                _mcp_service_proc.kill()
            except OSError:
                pass
        _mcp_service_proc = None
        _MCP_LOCK.unlink(missing_ok=True)
        return {"ok": True, "pid": pid, "action": "stopped"}

    pid = _read_mcp_lock()
    if pid is None:
        logger.info("stop requested but no MCP service is running")
        return {"ok": True, "action": "not running"}

    logger.info("stopping MCP service (PID %d, from lock file)", pid)
    ok = _terminate_pid(pid)
    _MCP_LOCK.unlink(missing_ok=True)
    if not ok:
        return {"ok": False, "error": f"could not terminate PID {pid}"}
    return {"ok": True, "pid": pid, "action": "stopped"}


def _init_rag_background():
    """Eagerly initialize the RAG engine on a background thread at app start.

    Loads the embedding model (~3-5s) and runs reindex_changed() to sync any
    docs modified since last session. Once complete, the watcher's toast path
    and the bridge's semantic_search method work immediately.
    """
    import threading

    def _run():
        try:
            from hv_mcp.rag import get_rag, logger as rag_logger
            rag = get_rag()
            result = rag.reindex_changed()
            indexed = result.get("documents_indexed", 0)
            total = result.get("total_chunks", 0)
            rag_logger.info(
                "eager init complete - %d indexed, %d total chunks",
                indexed, total,
            )
            # Toast success
            msg = f"RAG ready - {total} chunks"
            if indexed > 0:
                msg += f" ({indexed} docs updated)"
            for win in webview.windows:
                try:
                    win.evaluate_js(
                        "if(window.__hypervisorToast)window.__hypervisorToast("
                        "{variant:'success',icon:'brain',message:'" + msg + "',dedupeKey:'rag-init'});"
                    )
                except (OSError, RuntimeError):
                    pass
        except Exception as exc:
            from hv_mcp.rag import logger as rag_logger
            rag_logger.warning("eager init failed: %s", exc)
            err_msg = str(exc).replace("'", "\\'")[:80]
            for win in webview.windows:
                try:
                    win.evaluate_js(
                        "if(window.__hypervisorToast)window.__hypervisorToast("
                        "{variant:'error',icon:'brain',message:'RAG init failed: " + err_msg + "',dedupeKey:'rag-init'});"
                    )
                except (OSError, RuntimeError):
                    pass

    t = threading.Thread(target=_run, daemon=True, name="rag-init")
    t.start()


def start_watcher_thread(watcher):
    """Background thread that runs the file watcher."""
    watcher.start()


# Module-level references for the callback
_window = None
_api = None


def main():
    global _window, _api

    run_state.set_app_id("hypervisor")

    print("Hypervisor Desktop: starting ...")

    # Signal that the desktop app is running - MCP tools check this to avoid
    # triggering duplicate site builds (the desktop watcher handles rebuilds).
    app_lock = OUTPUT_DIR.parent / ".app_running"
    app_lock.write_text(str(os.getpid()), encoding="utf-8")

    from launch_build import off_scale_notice, notice_js

    # Open the window on the previous build and rebuild in the background.
    # Only the first-ever launch (no site/ yet) has to block on the build.
    site_ready = (OUTPUT_DIR / "index.html").exists()
    if not site_ready:
        build_id = full_build()
        print(f"  Build complete (id: {build_id})")

    # Set up file watcher
    watcher = FileWatcher(on_file_changed, hold_seconds=3.0, max_hold_seconds=15.0,
                          queue_callback=on_queue_changed)

    # Set up the JS bridge API
    api = HypervisorAPI(watcher)
    _api = api

    # Create the native window - pass the file path so pywebview treats it
    # as a local URL and starts its HTTP server (needed for the js_api bridge).
    index_path = str((OUTPUT_DIR / "index.html").resolve())
    window = webview.create_window(
        "Hypervisor",
        index_path,
        js_api=api,
        width=1400,
        height=900,
        min_size=(800, 600),
        background_color='#000000',
    )
    _window = window
    api.set_window(window)
    run_state.register("hypervisor", window, logger)

    def on_loaded():
        """Called when the webview finishes loading a page."""
        # The SPA shell defines __hypervisorReload in app.js (uses the router).
        # No need to inject a reload helper - just ensure the bridge is ready.
        pass

    window.events.loaded += on_loaded

    def startup_build():
        """Start the watcher, then rebuild the site behind the open window."""
        start_watcher_thread(watcher)
        if site_ready:
            before = _shell_fingerprint()
            started = time.perf_counter()
            try:
                with _rebuild_lock:
                    build_id = full_build(quiet=True)
            except Exception:  # noqa: BLE001 - keep the window usable on the previous build
                logger.exception("startup background build failed")
                for win in webview.windows:
                    try:
                        win.evaluate_js(
                            "if(window.__hypervisorToast)window.__hypervisorToast("
                            "{variant:'error',message:'startup rebuild failed - see hypervisor.log'});")
                    except (OSError, RuntimeError):
                        pass
                return
            logger.info("startup background build %s done in %.1fs",
                        build_id, time.perf_counter() - started)
            # A changed shell (index.html/app.js/style.css) needs a full page
            # load; otherwise the router just re-fetches the current fragment.
            js = ("window.location.reload();" if _shell_fingerprint() != before
                  else "if(window.__hypervisorReload)window.__hypervisorReload();")
            for win in webview.windows:
                try:
                    win.evaluate_js(js)
                except (OSError, RuntimeError) as e:
                    logger.debug("startup reload failed: %s", e)

    # Start the watcher on a background thread
    def background():
        threading.Thread(target=startup_build, daemon=True, name="startup-build").start()
        time.sleep(1)
        lint_notice = off_scale_notice("Hypervisor", Path(__file__).parent)
        if lint_notice:
            threading.Timer(2.0, lambda: window.evaluate_js(notice_js(lint_notice))).start()
        apply_window_chrome("Hypervisor", (ASSETS_DIR / "hypervisor.ico").resolve(), logger)
        # Launch the shared MCP HTTP service (if not already running)
        _start_mcp_service()
        # RAG init is no longer eager - the shared MCP service owns the
        # embedding model. The desktop app's search bar lazy-loads on first
        # use via get_rag().model @property, and the watcher's _rag_index_file
        # skips until RAG is initialized.

    # Start PyWebView - pass our custom server class so the internal HTTP
    # server uses our 404 handler instead of Bottle's default white page.
    # private_mode=False + storage_path pins localStorage to a fixed location
    # on disk so it persists across app restarts (regardless of port changes).
    icon_path = str((ASSETS_DIR / "hypervisor.ico").resolve())
    storage_dir = str((OUTPUT_DIR.parent / ".webview_data").resolve())

    # Enable WebView2 (Edge/Chromium) crash minidumps so a hard renderer crash
    # leaves a trace. We deliberately DO NOT pass --enable-logging/--log-file:
    # bare --enable-logging routes Chromium logging to stderr, which allocates a
    # visible console window on Windows and emits only benign DPI/LLM noise.
    # The actionable renderer signal (JS errors, unhandled rejections, memory
    # climb) is already forwarded into hypervisor.log by client-diagnostics.js
    # via the log_client_error bridge - no second file, no terminal. The one
    # thing the bridge can't catch is a hard process crash, so we keep the
    # silent crash reporter, which writes minidumps without a console.
    # No-op on non-WebView2 backends (the env var is ignored).
    try:
        _logs_dir = HYPERSPACE_ROOT / ".logs"
        _logs_dir.mkdir(parents=True, exist_ok=True)
        _wv_crashes = str((_logs_dir / "webview2-crashes").resolve())
        os.makedirs(_wv_crashes, exist_ok=True)
        os.environ["WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS"] = (
            "--enable-crash-reporter "
            f'--crash-dumps-dir="{_wv_crashes}"'
        )
        webview_logger.info("WebView2 crash minidumps -> %s", _wv_crashes)
    except Exception as e:
        webview_logger.warning("Could not enable WebView2 crash reporting: %s", e)

    # Pin a fixed port so the LAN access URL (http://<lan-ip>:8420/) is stable
    # across launches. Without this, pywebview picks a random port each start.
    webview.start(background, debug=False, icon=icon_path,
                  private_mode=False, storage_path=storage_dir,
                  server=_HypervisorBottleServer, http_port=LAN_PORT)

    # Cleanup
    print("  Window closed - shutting down")
    watcher.stop()
    # The MCP service is deliberately left running. It is a shared service that
    # agent sessions depend on, so stopping it here would silently remove every
    # hyperspace tool from every open session. The next Hypervisor start
    # replaces it (see _start_mcp_service), and it can be stopped on demand from
    # the MCP control in the topbar.
    _mcp = _mcp_service_status()
    if _mcp["running"]:
        logger.info(
            "window closed - leaving MCP service running (PID %s, port %d) for agent sessions",
            _mcp["pid"], _mcp["port"],
        )
    else:
        logger.info("window closed - no MCP service running")
    try:
        app_lock.unlink()
    except OSError:
        pass
    print("  Done")


if __name__ == "__main__":
    main()
