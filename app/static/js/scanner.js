// Day H5 / Day L5 lists. The server scans Fyers every 5 minutes; this only
// reads the latest results (no Fyers calls), every 20 seconds.
(function () {
  "use strict";

  const statusEl = document.getElementById("scan-status");
  if (!statusEl) return;
  const endpoint = statusEl.dataset.endpoint;
  const cards = Array.from(document.querySelectorAll(".scan-card"));
  const POLL_MS = 20000;

  const fmt = new Intl.NumberFormat("en-IN", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  const num = (v) => (v === null || v === undefined || Number.isNaN(v) ? "-" : fmt.format(v));
  const pct = (v) => (v === null || v === undefined ? "-" : (v > 0 ? "+" : "") + v.toFixed(2) + "%");

  function el(tag, attrs, text) {
    const e = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs || {})) {
      if (v !== undefined && v !== null && v !== false) e.setAttribute(k, v);
    }
    if (text !== undefined) e.textContent = text;
    return e;
  }

  function chartUrl(symbol) {
    // TradingView writes "&" in NSE symbols as "_" (M&M -> M_M)
    return "https://www.tradingview.com/chart/?symbol=" + encodeURIComponent("NSE:" + symbol.replace(/&/g, "_"));
  }

  function renderSide(card, side, data) {
    const rows = data[side] || [];
    const word = side === "H5" ? "above" : "below";
    const body = card.querySelector('[data-role="rows"]');
    card.querySelector('[data-role="count"]').textContent = rows.length ? String(rows.length) : "";
    card.querySelector('[data-role="scan-time"]').textContent = data.last_scan ? "Scanned " + data.last_scan : "";
    card.querySelector('[data-role="window"]').textContent = data.window ? `Candle ${data.window}` : "";

    const frag = document.createDocumentFragment();
    if (!rows.length) {
      const tr = el("tr");
      const msg = data.window
        ? `No stock crossed ${word} ${side} in the ${data.window} candle.`
        : (data.status || "Waiting for the first scan…");
      tr.appendChild(el("td", { colspan: 5, class: "muted" }, msg));
      frag.appendChild(tr);
    }
    for (const r of rows) {
      const tr = el("tr");
      const extra = r.earlier_crossings ? ` · also crossed ${r.earlier_crossings}× earlier today` : "";
      tr.title = `${r.name || r.symbol} · day change ${pct(r.chg_pct)}${extra}`;
      const sym = el("td");
      sym.appendChild(el("a", { href: chartUrl(r.symbol), target: "_blank", rel: "noopener noreferrer",
                                title: "Open chart on TradingView" }, r.symbol));
      if (r.past10) sym.appendChild(el("span", { class: "tag", title: `Also closed ${word} ${side === "H5" ? "H10" : "L10"}` },
                                         side === "H5" ? "H10" : "L10"));
      tr.appendChild(sym);
      tr.appendChild(el("td", { class: "sector", title: r.industry || "" }, r.sector || "-"));
      tr.appendChild(el("td", { class: "num" }, num(r.close)));
      tr.appendChild(el("td", { class: "num muted" }, num(r.level)));
      tr.appendChild(el("td", { class: "num " + (r.dist_pct > 0 ? "up" : r.dist_pct < 0 ? "down" : "") }, pct(r.dist_pct)));
      frag.appendChild(tr);
    }
    body.replaceChildren(frag);
  }

  function renderStatus(data) {
    const parts = [];
    if (data.session) parts.push(`Session ${data.session}${data.live ? " (live)" : ""}`);
    if (data.status && data.status !== "Live") parts.push(data.status);
    if (data.next_scan && data.live) parts.push(`next scan ${data.next_scan}`);
    if (data.universe) parts.push(data.universe);
    if (data.usage) parts.push(`Fyers data calls today ${data.usage.used_today.toLocaleString("en-IN")}/${data.usage.daily_limit.toLocaleString("en-IN")}`);
    statusEl.replaceChildren();
    statusEl.appendChild(el("div", {}, parts.join(" · ")));
    for (const n of data.notes || []) statusEl.appendChild(el("div", { class: "note" }, n));
    if (data.usage && data.usage.paused) statusEl.appendChild(el("div", { class: "note warn" }, "Fyers rate limit reached - pausing for a minute."));
  }

  let timer = null;
  async function refresh() {
    clearTimeout(timer);
    if (!document.hidden) {
      try {
        const resp = await fetch(endpoint, { headers: { Accept: "application/json" }, cache: "no-store" });
        const data = await resp.json();
        for (const card of cards) renderSide(card, card.dataset.side, data);
        renderStatus(data);
      } catch (err) {
        statusEl.textContent = "Couldn't load scan results: " + err.message;
      }
    }
    timer = setTimeout(refresh, POLL_MS);
  }

  document.addEventListener("visibilitychange", () => { if (!document.hidden) refresh(); });
  refresh();
})();
