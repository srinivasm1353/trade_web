// Live refresh for the Intraday "Index Spot" card.
// Polls every 15 s during NSE market hours (server caches quotes to save the
// Fyers Data-API budget), every 60 s otherwise, pauses while
// the browser tab is hidden, and backs off after errors.
(function () {
  "use strict";

  const card = document.getElementById("index-card");
  if (!card) return;

  const endpoint = card.dataset.endpoint;
  const statusEl = document.getElementById("live-status");
  const updatedEl = document.getElementById("updated-at");
  const errorEl = document.getElementById("index-error");

  const LIVE_MS = 15000;
  const IDLE_MS = 60000;
  const MAX_BACKOFF_MS = 60000;
  let failures = 0;
  let timer = null;
  let inFlight = false;

  function marketOpen() {
    // NSE cash market: Mon–Fri, 09:15–15:30 IST (holidays not considered).
    const ist = new Date(Date.now() + (330 + new Date().getTimezoneOffset()) * 60000);
    const day = ist.getDay();
    const mins = ist.getHours() * 60 + ist.getMinutes();
    return day >= 1 && day <= 5 && mins >= 9 * 60 + 15 && mins <= 15 * 60 + 30;
  }

  function nextDelay() {
    if (failures > 0) return Math.min(LIVE_MS * 2 ** failures, MAX_BACKOFF_MS);
    return marketOpen() ? LIVE_MS : IDLE_MS;
  }

  function setText(row, field, value) {
    const el = row.querySelector(`[data-field="${field}"]`);
    if (el && el.textContent !== value) el.textContent = value;
  }

  function renderOi(row, oi) {
    const box = row.querySelector('[data-role="oi"]');
    if (!box || !oi) return;
    for (const key of ["pe", "ce"]) {
      const item = box.querySelector(`[data-oi="${key}"]`);
      if (!item) continue;
      const b = oi[key];
      setText(item, "strike", b ? b.strike : "-");
      setText(item, "oi", b ? b.oi : "-");
      setText(item, "oich", b ? b.oich : "");
      const ch = item.querySelector('[data-field="oich"]');
      if (ch) ch.className = b ? b.tone || "" : "";
      const edge = item.querySelector('[data-field="edge"]');
      if (edge) edge.hidden = !(b && b.edge);
    }
    setText(box, "expiry", oi.expiry || "-");
    setText(box, "pcr", oi.pcr || "-");
    setText(box, "oi_error", oi.error ? oi.error + " · " : "");
  }

  function render(data) {
    for (const r of data.rows || []) {
      const row = card.querySelector(`.index-row[data-key="${r.key}"]`);
      if (!row) continue;
      const priceEl = row.querySelector('[data-field="price"]');
      const changed = priceEl && priceEl.textContent !== r.price;
      for (const f of ["price", "change", "change_pct", "open", "high", "low", "prev_close"]) {
        setText(row, f, r[f]);
      }
      setText(row, "error", r.error || "");
      renderOi(row, r.oi);
      const wrap = row.querySelector('[data-field="change-wrap"]');
      if (wrap) wrap.className = "change " + (r.tone || "");
      if (changed && priceEl) {
        priceEl.classList.remove("flash");
        void priceEl.offsetWidth; // restart the animation
        priceEl.classList.add("flash");
      }
    }
    errorEl.hidden = !data.message;
    errorEl.textContent = data.message || "";
    if (data.updated_at) updatedEl.textContent = data.updated_at;
  }

  async function refresh() {
    if (inFlight || document.hidden) return schedule();
    inFlight = true;
    try {
      const resp = await fetch(endpoint, { headers: { Accept: "application/json" }, cache: "no-store" });
      const data = await resp.json();
      render(data);
      if (!resp.ok || data.s !== "ok") throw new Error(data.message || `HTTP ${resp.status}`);
      failures = 0;
      statusEl.classList.remove("stale");
      statusEl.title = marketOpen() ? "Live - refreshes every 15 seconds" : "Market closed - refreshes every minute";
    } catch (err) {
      failures += 1;
      statusEl.classList.add("stale");
      statusEl.title = "Not updating: " + err.message;
    } finally {
      inFlight = false;
      schedule();
    }
  }

  function schedule() {
    clearTimeout(timer);
    timer = setTimeout(refresh, nextDelay());
  }

  document.addEventListener("visibilitychange", () => {
    if (!document.hidden) refresh();
  });

  schedule();
})();
