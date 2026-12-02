// Index intraday trade: the server checks Fyers after every 5-minute candle; this only asks
// the server (no Fyers calls) every 20 seconds and reloads the page when a new candle was checked.
(function () {
  "use strict";
  const card = document.getElementById("index-trade");
  if (!card) return;
  const statusEl = card.querySelector('[data-role="status"]');
  let timer = null;

  async function poll() {
    clearTimeout(timer);
    if (!document.hidden) {
      try {
        const data = await (await fetch(card.dataset.endpoint, { cache: "no-store" })).json();
        if (String(data.latest_end || "") !== card.dataset.latest) return window.location.reload();
        if (statusEl) {
          statusEl.textContent = data.status + (data.next_run && data.status === "Live" ? " · next check " + data.next_run : "");
        }
      } catch (e) { /* try again */ }
    }
    timer = setTimeout(poll, 20000);
  }

  document.addEventListener("visibilitychange", () => { if (!document.hidden) poll(); });
  timer = setTimeout(poll, 20000);
})();
