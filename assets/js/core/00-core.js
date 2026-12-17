/* === Hypervisor: Core (bridge, preferences, toasts) === */
/* Hypervisor - polished component-feel interactions */

(function () {
  "use strict";

  // --- LAN visitor: disable always-on ambient effects ---
  // A LAN visitor (viewing over the network, not the operator's local webview)
  // doesn't need the GPU-heavy ambient effects, which make the page sluggish in
  // a plain browser. Detect LAN synchronously by hostname (loopback = the
  // operator's webview; anything else = LAN) and replace the effect globals
  // with no-ops. The kit modules define the real HvNoiseField/HvCursorTrail/
  // HvCursorBox first (they load before core), so this OVERWRITES them; when
  // home-anchor / effects.js later call .start(), they hit the no-op and the
  // effect never runs. Screensaver is intentionally left enabled (idle-only,
  // not an always-on drain).
  (function disableAmbientEffectsForLan() {
    var h = window.location.hostname;
    var isLocal = (h === "127.0.0.1" || h === "localhost" || h === "::1" || h === "");
    if (isLocal) return;
    var noop = function () {};
    window.HvNoiseField = { start: noop, stop: noop };
    window.HvCursorTrail = { start: noop, stop: noop };
    window.HvCursorBox = { start: noop, stop: noop };
  })();

  // --- PyWebView bridge detection ---
  // PyWebView injects window.pywebview asynchronously AFTER DOMContentLoaded.
  // We can't check it at parse time. Instead, use a mutable flag that gets
  // set when the "pywebviewready" event fires, and defer desktop-only init
  // to that event.
  window.isDesktopApp = false;

  // --- Persistent preferences (desktop app) ---
  // Single source of truth: preferences.json on disk.
  // localStorage is an expendable cache - losing it is fine, prefs.json has the truth.
  // One load on init, direct writes via bridge after that. No queue, no coordination.

  window.savePreference = function savePreference(key, value) {
    try { localStorage.setItem(key, value); } catch (e) {}
    if (window.isDesktopApp && window.pywebview && window.pywebview.api) {
      try { window.pywebview.api.save_preference(key, value); } catch (e) {}
    }
  };

  function initDesktopFeatures() {
    window.isDesktopApp = true;
    document.body.classList.add("app-mode-desktop");
    var api = window.pywebview.api;

    // --- Single load: get all prefs (flat keys + userGradientMaps) ---
    try {
      var prefs = api.load_preferences();
      if (prefs && typeof prefs.then === "function") {
        prefs.then(function (data) { applyAllPreferences(data); });
      } else if (prefs && typeof prefs === "object") {
        applyAllPreferences(prefs);
      }
    } catch (e) {
      // Bridge failed - dismiss splash after safety timeout
    }

    // --- Show and wire fullscreen toggle ---
    var fsBtn = document.getElementById("fullscreen-toggle");
    var fsRow = document.getElementById("fullscreen-row");
    if (fsRow) fsRow.style.display = "";

    var fsShortcutRow = document.getElementById("shortcut-fullscreen");
    if (fsShortcutRow) fsShortcutRow.style.display = "";

    var fsIsFullscreen = false;
    function toggleFullscreen() {
      api.toggle_fullscreen();
      fsIsFullscreen = !fsIsFullscreen;
      var icon = document.getElementById("fullscreen-toggle-icon");
      if (icon) {
        icon.setAttribute("data-lucide", fsIsFullscreen ? "minimize" : "maximize");
        if (window.lucide) lucide.createIcons({ attrs: { "stroke-width": 2 } });
      }
    }
    if (fsBtn) {
      fsBtn.addEventListener("click", toggleFullscreen);
    }
    document.addEventListener("keydown", function (e) {
      if (e.key === "F11" || (e.key === "f" && document.activeElement !== searchInput && !document.activeElement.closest("input, textarea, [contenteditable]"))) {
        e.preventDefault();
        toggleFullscreen();
      }
    });

    // --- Show and wire rebuild button ---
    var rebuildRow = document.getElementById("rebuild-row");
    var rebuildBtn = document.getElementById("rebuild-btn");
    if (rebuildRow) rebuildRow.style.display = "";
    if (rebuildBtn) {
      rebuildBtn.addEventListener("click", function () {
        var icon = document.getElementById("rebuild-btn-icon");
        if (icon) icon.style.animation = "spin 0.6s linear infinite";
        // Clear splash flag so it re-appears after a hard rebuild
        try { sessionStorage.removeItem("__hv_splash_seen"); } catch (e) {}
        api.rebuild().then(function () {
          if (icon) icon.style.animation = "";
        });
      });
    }

    // --- Show and wire save-theme-as-default button ---
    var saveThemeRow = document.getElementById("save-theme-row");
    var saveThemeBtn = document.getElementById("save-theme-btn");
    if (saveThemeRow) saveThemeRow.style.display = "";

    // --- Wire launcher icon row (homepage orchestrator) ---
    // Runs on navigate because launcher icons are in the home content fragment,
    // not the static shell - they don't exist at initial script execution time.
    function wireLaunchers() {
      var launcherBoxes = document.querySelectorAll('.launcher-box[data-launch]');
      for (var i = 0; i < launcherBoxes.length; i++) {
        (function (box) {
          if (box.__launcherWired) return;
          box.__launcherWired = true;
          box.addEventListener('click', function () {
            var action = box.getAttribute('data-launch');
            if (action && api[action]) api[action]();
          });
        })(launcherBoxes[i]);
      }
    }
    wireLaunchers();
    if (window.__router) {
      window.__router.onNavigate(null, wireLaunchers);
    }

    // Delegated: "New document" button on templated directory pages.
    document.addEventListener('click', function (e) {
      var btn = e.target.closest && e.target.closest('[data-new-doc-dir]');
      if (!btn || !api.new_document_from_template) return;
      api.new_document_from_template(btn.getAttribute('data-new-doc-dir'), btn.getAttribute('data-new-doc-template'));
    });

    if (saveThemeBtn) {
      saveThemeBtn.addEventListener("click", function () {
        // Theme state is already persisted to preferences.json on every change.
        // This button is just a reassurance UX element now.
        if (window.__hypervisorToast) window.__hypervisorToast({ variant: "success", message: "theme preferences are saved" });
      });
    }

    // --- Register "open in new window" action ---
    var A = (window.__hvActions = window.__hvActions || {});
    A.register("openInNewWindow", function () {
      if (!(window.pywebview && window.pywebview.api && window.pywebview.api.open_in_new_window)) return;
      var path = window.location.pathname || "/index.html";
      window.pywebview.api.open_in_new_window(path);
    });
  }

  // --- Apply all preferences from the single load_preferences() payload ---
  function applyAllPreferences(data) {
    if (!data || typeof data !== "object") {
      if (window.__dismissSplash) window.__dismissSplash();
      return;
    }

    // Seed localStorage as an expendable cache (other modules may read it)
    Object.keys(data).forEach(function (k) {
      if (k === "hypervisor-pins") return;       // pins.js has merge logic
      if (k === "userGradientMaps") return;      // nested object, not a flat string
      if (typeof data[k] === "string" || typeof data[k] === "number" || typeof data[k] === "boolean") {
        try { localStorage.setItem(k, data[k]); } catch (e) {}
      }
    });

    // --- Theme: palette mode, accent, gradient map ---
    if (data["hypervisor-palette-mode"]) {
      window.paletteMode = data["hypervisor-palette-mode"];
    }
    var accentHex = data["hypervisor-accent"];
    var cp = document.getElementById("accent-color");
    if (accentHex) {
      if (cp) cp.value = accentHex;
    } else {
      accentHex = (cp && cp.value) || "#e0e0e0";
    }

    // Inject user gradient maps into theme module BEFORE applying preset
    var userMaps = data["userGradientMaps"];
    if (userMaps && typeof userMaps === "object" && typeof window.__setUserGradientMaps === "function") {
      window.__setUserGradientMaps(userMaps);
    }

    // Apply gradient map preset or custom accent
    // A theme never set resolves to the mono preset; a saved accent alone stays custom.
    var loadedThemeMode = data["hypervisor-theme-mode"] || (data["hypervisor-accent"] ? "custom" : "preset");
    var loadedGradientMap = data["hypervisor-gradient-map"] || (loadedThemeMode === "preset" ? "mono" : "");
    if (loadedThemeMode === "preset" && loadedGradientMap && typeof applyGradientMap === "function") {
      applyGradientMap(loadedGradientMap);
    } else {
      applyAccent(accentHex);
    }

    // Update UI controls
    if (typeof populatePresetSelect === "function") populatePresetSelect();
    if (typeof updatePresetSelector === "function") updatePresetSelector();
    if (typeof updateModeButton === "function") updateModeButton();

    // --- Screensaver ---
    if (window.__screensaver) {
      if (data["hypervisor-screensaver-mode"]) {
        window.__screensaver.setMode(data["hypervisor-screensaver-mode"]);
      }
      if (data["hypervisor-screensaver-palette"] === "1") {
        window.__screensaver.setUsePalette(true);
      } else if (data["hypervisor-screensaver-palette"] === "0") {
        window.__screensaver.setUsePalette(false);
      }
      if (data["hypervisor-screensaver-clock-face"] &&
          typeof window.__screensaver.setClockFace === "function") {
        window.__screensaver.setClockFace(data["hypervisor-screensaver-clock-face"]);
      } else if (data["hypervisor-screensaver-clock"] === "0" &&
                 typeof window.__screensaver.setClockFace === "function") {
        // Legacy on/off pref: clock turned off maps to the "none" face.
        window.__screensaver.setClockFace("none");
      }
      if (data["hypervisor-screensaver-idle"]) {
        var idle = parseInt(data["hypervisor-screensaver-idle"], 10);
        if (!isNaN(idle) && idle >= 0) {
          window.__screensaver.setIdleTimeout(idle);
        }
      }
    }

    // --- Zen mode ---
    // Restore the persisted body-level mode class. zen-mode.js owns the class
    // name and exposes apply() as the setter; apply() does not re-persist, so
    // this restore is a pure read of the saved state.
    if (window.__zenMode && typeof window.__zenMode.apply === "function") {
      window.__zenMode.apply(data["hypervisor-zen-mode"] === "1");
    }

    // --- Zoom ---
    if (data["hypervisor-zoom"]) {
      var z = parseInt(data["hypervisor-zoom"], 10);
      if (z >= 50 && z <= 200) {
        var zLabel = document.getElementById("zoom-level");
        var zIn = document.getElementById("zoom-in");
        var zOut = document.getElementById("zoom-out");
        var zBase = 14;
        document.documentElement.style.fontSize = (zBase * z / 100) + "px";
        document.documentElement.style.setProperty("--mono-step", String(Math.max(1, Math.round(z / 100))));
        if (zLabel) zLabel.textContent = z + "%";
        if (zIn) zIn.classList.toggle("active", z > 100);
        if (zOut) zOut.classList.toggle("active", z < 100);
      }
    }

    // --- Done: dismiss splash ---
    if (window.__dismissSplash) window.__dismissSplash();
  }

  // Listen for the pywebview bridge to become available
  window.addEventListener("pywebviewready", function () {
    initDesktopFeatures();
  });

  // --- Scroll position preservation ---
  // No longer needed - SPA router preserves scroll naturally.
  // Left as a no-op for any code that references __hv_scroll.

  // --- Reload helper for desktop app ---
  // The Python process calls this to reload content via the SPA router.
  window.__hypervisorReload = function () {
    // Mark inactive tabs as stale before reloading active tab
    if (window.__tabs) window.__tabs.markAllStale();
    if (window.__router) {
      window.__router.reload();
    } else {
      // Fallback: full page reload if router not ready
      window.location.reload();
    }
  };

  // --- Toast notifications ---
  // Relocated to .hyperkit/js/toast.js. window.HvToast and
  // window.__hypervisorToast are defined there, loaded before this script.

  // --- Custom confirm dialog ---
  // Replaces native window.confirm with a styled modal that matches the terminal aesthetic.
  // Usage: window.__hypervisorConfirm("message", { danger: true }).then(ok => { ... })
  (function initConfirm() {
    window.__hypervisorConfirm = function (message, opts) {
      opts = opts || {};
      return new Promise(function (resolve) {
        var overlay = document.createElement("div");
        overlay.className = "confirm-dialog-overlay";

        var box = document.createElement("div");
        box.className = "confirm-dialog-box";
        box.setAttribute("role", opts.danger ? "alertdialog" : "dialog");
        box.setAttribute("aria-modal", "true");
        box.setAttribute("aria-label", String(message));

        // Head cluster: the prose question + optional mono subject read as one
        // tight group, separated from the actions by the box's section gap.
        var head = document.createElement("div");
        head.className = "confirm-dialog-head";

        // Informational icon above the title. Default `info`; a danger dialog
        // defaults to `alert-triangle`. Callers override via opts.icon, or pass
        // opts.icon = false to suppress it.
        var cIconName = opts.icon;
        if (cIconName === undefined) cIconName = opts.danger ? "alert-triangle" : "info";
        if (cIconName) {
          var cIcon = document.createElement("i");
          cIcon.className = "confirm-dialog-icon" + (opts.danger ? " confirm-dialog-icon-danger" : "");
          cIcon.setAttribute("data-lucide", cIconName);
          head.appendChild(cIcon);
        }

        var msg = document.createElement("div");
        msg.className = "confirm-dialog-message";
        msg.textContent = message;

        var actions = document.createElement("div");
        actions.className = "confirm-dialog-actions";

        var cancelBtn = document.createElement("button");
        cancelBtn.className = "confirm-dialog-btn";
        cancelBtn.textContent = opts.cancelLabel || "cancel";

        var confirmBtn = document.createElement("button");
        confirmBtn.className = "confirm-dialog-btn" + (opts.danger ? " confirm-dialog-btn-danger" : "");
        confirmBtn.textContent = opts.confirmLabel || "confirm";

        actions.appendChild(cancelBtn);
        actions.appendChild(confirmBtn);
        head.appendChild(msg);
        // Optional mono data line (the slug/filename the action targets), kept
        // visually distinct from the proportional prose question above it.
        if (opts.subject) {
          var subj = document.createElement("div");
          subj.className = "confirm-dialog-subject";
          subj.textContent = opts.subject;
          head.appendChild(subj);
        }
        box.appendChild(head);
        box.appendChild(actions);
        overlay.appendChild(box);
        document.body.appendChild(overlay);
        if (window.lucide) lucide.createIcons({ nodes: box.querySelectorAll("[data-lucide]"), attrs: { "stroke-width": 2 } });

        // Animate in
        requestAnimationFrame(function () {
          overlay.classList.add("visible");
        });

        function dismiss(result) {
          overlay.classList.remove("visible");
          setTimeout(function () {
            if (overlay.parentNode) overlay.parentNode.removeChild(overlay);
          }, 150);
          resolve(result);
        }

        cancelBtn.addEventListener("click", function () { dismiss(false); });
        confirmBtn.addEventListener("click", function () { dismiss(true); });
        overlay.addEventListener("click", function (e) {
          if (e.target === overlay) dismiss(false);
        });

        // Keyboard support
        function onKey(e) {
          if (e.key === "Escape") { dismiss(false); document.removeEventListener("keydown", onKey); }
          if (e.key === "Enter") { dismiss(true); document.removeEventListener("keydown", onKey); }
        }
        document.addEventListener("keydown", onKey);

        confirmBtn.focus();
      });
    };
  })();

  // --- Custom prompt dialog (styled text input) ---
  // Replaces native window.prompt with a modal matching the terminal aesthetic.
  // Usage: window.__hypervisorPrompt("label", { value, placeholder, confirmLabel,
  //        cancelLabel, hint }).then(val => { val is the string, or null if cancelled })
  (function initPrompt() {
    window.__hypervisorPrompt = function (message, opts) {
      opts = opts || {};
      return new Promise(function (resolve) {
        var overlay = document.createElement("div");
        overlay.className = "confirm-dialog-overlay prompt-dialog-overlay";

        var box = document.createElement("div");
        box.className = "confirm-dialog-box prompt-dialog";
        box.setAttribute("role", "dialog");
        box.setAttribute("aria-modal", "true");
        box.setAttribute("aria-label", String(message));

        // Head cluster: question + optional subject + hint read as one tight
        // group above the input.
        var head = document.createElement("div");
        head.className = "confirm-dialog-head";

        // Informational icon above the title. Default `info`; override via
        // opts.icon, or pass opts.icon = false to suppress it.
        var pIconName = opts.icon;
        if (pIconName === undefined) pIconName = "info";
        if (pIconName) {
          var pIcon = document.createElement("i");
          pIcon.className = "confirm-dialog-icon";
          pIcon.setAttribute("data-lucide", pIconName);
          head.appendChild(pIcon);
        }

        var msg = document.createElement("div");
        msg.className = "confirm-dialog-message";
        msg.textContent = message;

        var input = document.createElement("input");
        input.type = "text";
        input.className = "prompt-dialog-input";
        input.value = opts.value || "";
        if (opts.placeholder) input.placeholder = opts.placeholder;
        input.autocomplete = "off";
        input.spellcheck = false;

        head.appendChild(msg);

        // Optional mono data line (the slug the action targets).
        if (opts.subject) {
          var subj = document.createElement("div");
          subj.className = "confirm-dialog-subject";
          subj.textContent = opts.subject;
          head.appendChild(subj);
        }

        if (opts.hint) {
          var hint = document.createElement("div");
          hint.className = "prompt-dialog-hint";
          hint.textContent = opts.hint;
          head.appendChild(hint);
        }

        box.appendChild(head);
        box.appendChild(input);

        var actions = document.createElement("div");
        actions.className = "confirm-dialog-actions";

        var cancelBtn = document.createElement("button");
        cancelBtn.className = "confirm-dialog-btn";
        cancelBtn.textContent = opts.cancelLabel || "cancel";

        var confirmBtn = document.createElement("button");
        confirmBtn.className = "confirm-dialog-btn";
        confirmBtn.textContent = opts.confirmLabel || "save";

        actions.appendChild(cancelBtn);
        actions.appendChild(confirmBtn);
        box.appendChild(actions);
        overlay.appendChild(box);
        document.body.appendChild(overlay);
        if (window.lucide) lucide.createIcons({ nodes: box.querySelectorAll("[data-lucide]"), attrs: { "stroke-width": 2 } });

        requestAnimationFrame(function () { overlay.classList.add("visible"); });

        // Optional suggestions: a filterable dropdown; free text is still accepted.
        var suggestList = null;
        if (opts.suggestions && opts.suggestions.length && window.__hypervisorSuggest) {
          suggestList = window.__hypervisorSuggest(input, opts.suggestions);
        }

        function dismiss(result) {
          overlay.classList.remove("visible");
          setTimeout(function () {
            if (overlay.parentNode) overlay.parentNode.removeChild(overlay);
          }, 150);
          document.removeEventListener("keydown", onKey);
          if (suggestList) suggestList.destroy();
          resolve(result);
        }

        cancelBtn.addEventListener("click", function () { dismiss(null); });
        confirmBtn.addEventListener("click", function () { dismiss(input.value); });
        overlay.addEventListener("click", function (e) {
          if (e.target === overlay) dismiss(null);
        });

        function onKey(e) {
          if (e.key === "Escape") dismiss(null);
          if (e.key === "Enter") dismiss(input.value);
        }
        document.addEventListener("keydown", onKey);

        // Focus + select the input so an existing key is easy to replace.
        input.focus();
        input.select();
      });
    };
  })();

  // --- Initialize Lucide icons ---
  if (window.lucide) {
    lucide.createIcons({
      attrs: { 'stroke-width': 2 }
    });
  }

  // --- Activate custom cursors (body starts as cursor:none to prevent flicker) ---
  if (!document.documentElement.classList.contains("a11y-system-cursors")) {
    document.body.classList.add("a11y-cursors-active");
  }

  // Re-check after a11y restore (the a11y init runs later and may add the class)
  // This is handled in the a11y init itself via the restore loop.

  window.searchInput = document.getElementById("search");
  window.resultsBox = document.getElementById("search-results");
  window.scrollBtn = document.getElementById("scroll-top");
  window.topbar = document.querySelector(".topbar");
  window.index = [];
  window.selectedIdx = -1;

  // Load search index from external JSON file
  fetch("/search-index.json").then(function (res) {
    if (!res.ok) return;
    return res.json();
  }).then(function (data) {
    if (data && Array.isArray(data)) {
      window.index = data;
      // Fire a custom event so other modules know the index is ready
      window.dispatchEvent(new CustomEvent("searchIndexReady"));
    }
  }).catch(function () {});

})();
