// Ticks the "erupts in" figures between page loads. Server-rendered times are
// absolute epoch seconds, so the countdown needs no timezone handling -- the
// conversion to park time already happened server-side.
(function () {
  "use strict";

  function format(seconds) {
    if (seconds <= 0) {
      var overdue = Math.abs(seconds);
      return overdue < 3600
        ? "due " + Math.round(overdue / 60) + " min ago"
        : "due " + (overdue / 3600).toFixed(1) + " h ago";
    }
    if (seconds < 3600) return "in " + Math.round(seconds / 60) + " min";
    if (seconds < 172800) return "in " + (seconds / 3600).toFixed(1) + " h";
    return "in " + (seconds / 86400).toFixed(1) + " d";
  }

  function tick() {
    var now = Date.now() / 1000;
    document.querySelectorAll("[data-countdown-to]").forEach(function (el) {
      var target = parseInt(el.getAttribute("data-countdown-to"), 10);
      if (!isFinite(target)) return;
      var value = el.querySelector(".eta-value");
      if (value) value.textContent = format(target - now);
    });
  }

  tick();
  setInterval(tick, 1000);

  // Predictions go stale as elapsed time grows, so refresh periodically. Skipped
  // while the tab is hidden to avoid pointless work in a background tab.
  setInterval(function () {
    if (!document.hidden) window.location.reload();
  }, 120000);
})();
