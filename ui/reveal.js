/* Brings a freshly arrived result into view: smooth scroll (instant under prefers-reduced-motion), optional focus.
   Leaves the page alone when the result is already on screen, and gives up the moment the visitor scrolls, taps or
   types. Call begin() when the action starts (so scrolling while waiting counts), then show(node) when it lands. */
(function () {
  "use strict";
  var EVENTS = ["wheel", "touchstart", "keydown", "mousedown"], TRIES = 12, GAP = 16;

  function begin() {
    var stopped = false, shown = false, lastY = null, lastScroll = null;
    function stop() { stopped = true; unlisten(); }
    function unlisten() { EVENTS.forEach(function (t) { window.removeEventListener(t, stop, true); }); }
    EVENTS.forEach(function (t) { window.addEventListener(t, stop, { capture: true, passive: true }); });

    function show(node, focus) {
      if (!node || stopped) { unlisten(); return; }
      var reduce = window.matchMedia("(prefers-reduced-motion: reduce)").matches, tries = 0;
      if (!shown) {
        var r0 = node.getBoundingClientRect();
        var vh = window.innerHeight;
        if (r0.top >= 0 && (r0.bottom <= vh || r0.top < vh * 0.4)) { unlisten(); return; }  // already on screen
      }
      shown = true;
      (function aim() {
        if (stopped || tries++ >= TRIES) { unlisten(); return; }
        var r = node.getBoundingClientRect(), y = Math.round(r.top + window.scrollY);
        var atEnd = window.scrollY + window.innerHeight >= document.documentElement.scrollHeight - 1;
        if (Math.abs(r.top - GAP) > 12 && !atEnd && (lastY === null || Math.abs(y - lastY) > 2 || window.scrollY === lastScroll)) {
          // re-aim when the result moved (the page grows as it fills) or the glide stalled (something else took it)
          lastY = y;
          node.scrollIntoView({ block: "start", behavior: reduce ? "auto" : "smooth" });
        }
        lastScroll = window.scrollY;
        if (focus && tries === 1) { node.setAttribute("tabindex", "-1"); node.focus({ preventScroll: true }); }
        setTimeout(aim, 250);
      })();
    }
    return { show: show, cancel: stop };
  }

  window.RelayReveal = { begin: begin };
})();
