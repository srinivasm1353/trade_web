// Swing page: zone filter chips, and live progress while a run is in progress.
(function () {
  "use strict";
  const card = document.getElementById("swing");
  if (!card) return;

  // Filter chips
  const rows = Array.from(card.querySelectorAll("tbody tr[data-zone]"));
  const count = card.querySelector(".count");
  for (const chip of card.querySelectorAll(".chip")) {
    chip.addEventListener("click", () => {
      card.querySelectorAll(".chip").forEach((c) => c.classList.toggle("active", c === chip));
      const f = chip.dataset.filter;
      let shown = 0;
      for (const r of rows) {
        const show = f === "all" || r.dataset.zone === f;
        r.hidden = !show;
        if (show) shown += 1;
      }
      if (count) count.textContent = String(shown);
    });
  }

  // While running: show progress, reload the page when finished
  if (card.dataset.running !== "true") return;
  const statusEl = card.querySelector('[data-role="status"]');
  const poll = async () => {
    try {
      const data = await (await fetch(card.dataset.endpoint, { cache: "no-store" })).json();
      if (!data.running) return window.location.reload();
      if (statusEl) {
        statusEl.textContent = "· " + data.status + (data.progress ? ` (${data.progress[0]}/${data.progress[1]})` : "");
      }
    } catch (e) { /* try again */ }
    setTimeout(poll, 5000);
  };
  setTimeout(poll, 5000);
})();
