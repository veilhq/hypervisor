// Reference grid: search filters entry tiles across sheets; clicking a tile copies its value.
(function () {
  "use strict";

  function filterGrid(grid, query) {
    var terms = query.toLowerCase().split(/\s+/).filter(Boolean);
    grid.querySelectorAll(".ref-tile").forEach(function (tile) {
      var text = tile.getAttribute("data-search") || "";
      tile.hidden = !terms.every(function (t) { return text.indexOf(t) !== -1; });
    });
    // Innermost groups first so a sheet hides once all its sections are hidden.
    var groups = Array.prototype.slice.call(grid.querySelectorAll("[data-ref-group]")).reverse();
    groups.forEach(function (group) {
      group.hidden = !group.querySelector(".ref-tile:not([hidden])");
    });
    var empty = grid.querySelector("[data-ref-empty]");
    if (empty) empty.hidden = !!grid.querySelector(".ref-tile:not([hidden])");
  }

  function toast(message, variant) {
    if (window.HvToast) window.HvToast.show({ message: message, variant: variant });
  }

  function copyValue(value) {
    if (!navigator.clipboard) {
      toast("Clipboard unavailable", "error");
      return;
    }
    navigator.clipboard.writeText(value).then(
      function () { toast("Copied " + value, "success"); },
      function () { toast("Copy failed", "error"); }
    );
  }

  document.addEventListener("input", function (e) {
    var input = e.target.closest && e.target.closest("[data-ref-search]");
    if (!input) return;
    var grid = input.closest("[data-ref-grid]");
    if (grid) filterGrid(grid, input.value);
  });

  document.addEventListener("click", function (e) {
    // Innermost copy target wins: a code button inside a glyph tile copies just that code.
    var target = e.target.closest && e.target.closest("[data-ref-grid] [data-copy]");
    if (target) copyValue(target.getAttribute("data-copy"));
  });
})();
