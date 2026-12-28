/* TradeWithRony — Terminal 3 Paper Trading (Virtual Money Auto-Bot) UI Controller */

(() => {
  let _active = false;
  let _timer = null;
  let _inFlight = false;
  let _lastState = null;
  let _filterAcc = "all";
  let _editingAccId = null;

  const fmtINR = (val) =>
    Number(val || 0).toLocaleString("en-IN", {
      minimumFractionDigits: 2,
      maximumFractionDigits: 2,
    });

  const fmtSignedINR = (val) => {
    const n = Number(val || 0);
    const sign = n > 0 ? "+" : (n < 0 ? "-" : "");
    return `${sign}₹${fmtINR(Math.abs(n))}`;
  };

  const pnlClass = (val) => (Number(val || 0) >= 0 ? "pos" : "neg");

  const el = (tag, cls, text) => {
    const node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text !== undefined && text !== null) node.textContent = String(text);
    return node;
  };

  const MODE_LABEL = {
    spot: "Spot",
    option: "ATM Opt",
    both: "Spot + Opt",
  };

  async function apiJson(url, options = {}) {
    const resp = await fetch(url, {
      headers: { "Content-Type": "application/json", ...(options.headers || {}) },
      ...options,
    });
    if (!resp.ok) {
      let msg = `HTTP ${resp.status}`;
      try {
        const j = await resp.json();
        if (j && j.detail) msg = String(j.detail);
      } catch {}
      throw new Error(msg);
    }
    return resp.json();
  }

  function renderSummary(data) {
    const s = data.summary || {};
    const m = data.meta || {};
    const setTxt = (id, text, cls) => {
      const node = document.getElementById(id);
      if (!node) return;
      node.textContent = text;
      if (cls !== undefined) node.className = cls;
    };
    setTxt("paper-sum-equity", `₹${fmtINR(s.total_equity)}`);
    setTxt("paper-sum-cash", `₹${fmtINR(s.total_cash)}`);
    setTxt("paper-sum-invested", `₹${fmtINR(s.total_invested)}`);
    setTxt("paper-sum-realized", fmtSignedINR(s.total_realized), `paper-kpi-val ${pnlClass(s.total_realized)}`);
    setTxt("paper-sum-unrealized", fmtSignedINR(s.total_unrealized), `paper-kpi-val ${pnlClass(s.total_unrealized)}`);
    setTxt("paper-sum-today", fmtSignedINR(s.total_today_pnl), `paper-kpi-val ${pnlClass(s.total_today_pnl)}`);
    setTxt("paper-sum-open", String(s.open_positions || 0));

    // BIG unmistakable Profit / Loss Hero Banner
    const applyHero = (cardId, statusId, amtId, subId, val, subText, flatLabel) => {
      const card = document.getElementById(cardId);
      const stEl = document.getElementById(statusId);
      const amtEl = document.getElementById(amtId);
      const subEl = document.getElementById(subId);
      const n = Number(val || 0);
      const stateCls = n > 0.005 ? "profit" : (n < -0.005 ? "loss" : "flat");
      const label = n > 0.005 ? "PROFIT" : (n < -0.005 ? "LOSS" : flatLabel);
      if (card) card.className = `paper-hero-card ${stateCls}`;
      if (stEl) stEl.textContent = label;
      if (amtEl) amtEl.textContent = fmtSignedINR(n);
      if (subEl) subEl.textContent = subText;
    };
    const startCap = Number(s.total_starting || 300000);
    const totalPnl = Number(s.total_pnl || 0);
    const totalPct = startCap > 0 ? (totalPnl / startCap) * 100 : 0;
    const pctSign = totalPct > 0 ? "+" : "";
    applyHero(
      "paper-hero-total",
      "paper-hero-total-status",
      "paper-hero-total-amt",
      "paper-hero-total-pct",
      totalPnl,
      `${pctSign}${totalPct.toFixed(2)}% on ₹${startCap.toLocaleString("en-IN")}`,
      "NO P&L YET"
    );
    applyHero(
      "paper-hero-today",
      "paper-hero-today-status",
      "paper-hero-today-amt",
      "paper-hero-today-sub",
      s.total_today_pnl,
      `Open: ${s.open_positions || 0} • Closed: ${s.closed_trades || 0}`,
      "NO TRADES"
    );

    const badge = document.getElementById("paper-market-status");
    const dbBadge = document.getElementById("paper-db-badge");
    const dbLbl = document.getElementById("paper-db-path-lbl");
    const isSim = data.db_mode === "simulation" || m.mode === "simulation";
    if (dbLbl) {
      dbLbl.textContent = isSim ? "data/paper_trading_sim.db" : "data/paper_trading_live.db";
    }
    if (dbBadge) {
      if (isSim) {
        dbBadge.textContent = "SIMULATION DEMO DATA • 0 Real Orders";
        dbBadge.style.background = "#fef3c7";
        dbBadge.style.color = "#92400e";
        dbBadge.style.borderColor = "#f59e0b";
      } else {
        dbBadge.textContent = "LIVE PAPER DB • 0 Real Orders";
        dbBadge.style.background = "#dcfce7";
        dbBadge.style.color = "#166534";
        dbBadge.style.borderColor = "#86efac";
      }
    }
    if (badge) {
      if (m.mode === "simulation") {
        badge.textContent = "SIM AUTO-BOT ACTIVE (Demo Feed)";
        badge.className = "paper-status-pill sim";
      } else if (m.market_open) {
        badge.textContent = "LIVE MARKET • 3 Nifty Strategies Active";
        badge.className = "paper-status-pill live";
      } else {
        badge.textContent = "Market Closed — Auto-Bot Armed for Next Session";
        badge.className = "paper-status-pill closed";
      }
    }

    const timeEl = document.getElementById("paper-server-time");
    if (timeEl) timeEl.textContent = data.server_time_ist ? `${data.server_time_ist} IST` : "--";
  }

  function renderAccounts(data) {
    const grid = document.getElementById("paper-accounts-grid");
    if (!grid) return;
    grid.innerHTML = "";
    const accounts = data.accounts || [];
    accounts.forEach((acc) => {
      const col = el("div", "col-12 col-lg-4 d-flex");
      const totP = Number(acc.total_pnl || 0);
      const accTone = totP > 0.005 ? " acc-profit" : (totP < -0.005 ? " acc-loss" : "");
      const card = el("div", `card paper-acc-card w-100${accTone}${_filterAcc === acc.account_id ? " selected" : ""}`);
      card.dataset.accountId = acc.account_id;

      // Header row
      const hdr = el("div", "paper-acc-hdr");
      const titleBox = el("div", "paper-acc-title-box");
      titleBox.appendChild(el("div", "paper-acc-title", acc.label));
      titleBox.appendChild(el("div", "paper-acc-desc", acc.description));
      hdr.appendChild(titleBox);

      const autoBtn = el("button", `paper-auto-btn${acc.enabled ? " on" : ""}`, acc.enabled ? "AUTO ON" : "AUTO OFF");
      autoBtn.type = "button";
      autoBtn.title = "Toggle Auto-Bot entries for this strategy";
      autoBtn.addEventListener("click", async (e) => {
        e.stopPropagation();
        try {
          const next = await apiJson(`/api/paper/account/${acc.account_id}/settings`, {
            method: "POST",
            body: JSON.stringify({ enabled: !acc.enabled }),
          });
          renderAll(next);
        } catch (err) {
          alert(`Toggle failed: ${err.message}`);
        }
      });
      hdr.appendChild(autoBtn);
      card.appendChild(hdr);

      // Meta badges
      const metaRow = el("div", "paper-acc-meta");
      metaRow.appendChild(el("span", "paper-tag mode", `Mode: ${MODE_LABEL[acc.trade_mode] || acc.trade_mode}`));
      const isPdh = String(acc.account_id || "").startsWith("nifty_pdh_");
      if (isPdh) {
        metaRow.appendChild(el("span", "paper-tag", `${acc.option_lots} Lot • SL ${acc.spot_sl_pct} / Tgt ${acc.spot_target_pct} pts`));
      } else if (acc.account_id === "nifty_signal") {
        metaRow.appendChild(el("span", "paper-tag", `${acc.option_lots} Lot • 1:2 RR • Cutoff ${acc.entry_cutoff_time || "14:45"}`));
      } else {
        if (acc.trade_mode === "option" || acc.trade_mode === "both") {
          metaRow.appendChild(el("span", "paper-tag", `${acc.option_lots} Lot • SL ${acc.sl_pct}% / Tgt ${acc.target_pct}%`));
        }
        if (acc.trade_mode === "spot" || acc.trade_mode === "both") {
          metaRow.appendChild(el("span", "paper-tag", `₹${Number(acc.per_trade_capital).toLocaleString("en-IN")}/tr • SL ${acc.spot_sl_pct}% / Tgt ${acc.spot_target_pct}%`));
        }
      }
      metaRow.appendChild(el("span", `paper-tag${acc.trailing_sl ? " mode" : ""}`, acc.trailing_sl ? "TSL ON (+1R BE)" : "TSL OFF"));
      if (acc.kill_switched_today) {
        metaRow.appendChild(el("span", "paper-tag danger", "Daily Loss Limit Hit"));
      }
      card.appendChild(metaRow);

      // Bold per-strategy Profit / Loss box
      const pnlState = totP > 0.005 ? "profit" : (totP < -0.005 ? "loss" : "flat");
      const pnlWord = totP > 0.005 ? "PROFIT" : (totP < -0.005 ? "LOSS" : "FLAT");
      const pnlBox = el("div", `paper-acc-pnl-box ${pnlState}`);
      pnlBox.appendChild(el("span", `paper-pl-pill ${pnlState}`, pnlWord));
      pnlBox.appendChild(el("span", "paper-acc-pnl-val", fmtSignedINR(totP)));
      card.appendChild(pnlBox);

      // Mini KPI grid
      const kpis = el("div", "paper-acc-kpis");
      const addKpi = (lbl, val, cls = "") => {
        const box = el("div", "paper-mini-kpi");
        box.appendChild(el("div", "mk-lbl", lbl));
        box.appendChild(el("div", `mk-val ${cls}`, val));
        kpis.appendChild(box);
      };
      addKpi("Available Cash", `₹${fmtINR(acc.cash_balance)}`);
      addKpi("Invested", `₹${fmtINR(acc.invested)}`);
      addKpi("Unrealized P&L", fmtSignedINR(acc.unrealized_pnl), pnlClass(acc.unrealized_pnl));
      addKpi("Realized Net P&L", fmtSignedINR(acc.realized_pnl), pnlClass(acc.realized_pnl));
      addKpi("Win Rate", `${Number(acc.win_rate || 0).toFixed(1)}% (${acc.wins}/${acc.closed_count})`);
      addKpi("Max DD / Charges", `₹${fmtINR(Math.abs(acc.max_drawdown))} / ₹${fmtINR(acc.total_charges)}`);
      card.appendChild(kpis);

      // Actions
      const acts = el("div", "paper-acc-actions");
      const filterBtn = el("button", `paper-btn-sm${_filterAcc === acc.account_id ? " active" : ""}`, _filterAcc === acc.account_id ? "Showing This" : "Filter Trades");
      filterBtn.type = "button";
      filterBtn.addEventListener("click", () => {
        _filterAcc = _filterAcc === acc.account_id ? "all" : acc.account_id;
        if (_lastState) renderAll(_lastState);
      });

      const cfgBtn = el("button", "paper-btn-sm", "Settings");
      cfgBtn.type = "button";
      cfgBtn.addEventListener("click", () => openSettingsModal(acc));

      const resetBtn = el("button", "paper-btn-sm danger-outline", "Reset");
      resetBtn.type = "button";
      resetBtn.addEventListener("click", async () => {
        if (!window.confirm(`${acc.label} ને ₹${Number(acc.starting_capital).toLocaleString("en-IN")} પર Reset કરવું છે? (આ strategy ના open અને closed trades સાફ થશે)`)) {
          return;
        }
        try {
          const next = await apiJson(`/api/paper/account/${acc.account_id}/reset`, {
            method: "POST",
            body: JSON.stringify({}),
          });
          renderAll(next);
        } catch (err) {
          alert(`Reset failed: ${err.message}`);
        }
      });

      acts.appendChild(filterBtn);
      acts.appendChild(cfgBtn);
      acts.appendChild(resetBtn);
      card.appendChild(acts);

      col.appendChild(card);
      grid.appendChild(col);
    });
  }

  function accountShortMap(data) {
    const map = {};
    (data.accounts || []).forEach((a) => { map[a.account_id] = a.short_label || a.account_id; });
    return map;
  }

  function renderPositions(data) {
    const tbody = document.getElementById("paper-positions-body");
    const cntEl = document.getElementById("paper-open-cnt-badge");
    if (!tbody) return;
    const accMap = accountShortMap(data);
    const rows = (data.positions || []).filter((p) => _filterAcc === "all" || p.account_id === _filterAcc);
    if (cntEl) cntEl.textContent = String(rows.length);
    tbody.innerHTML = "";
    if (rows.length === 0) {
      const tr = el("tr");
      const td = el("td", "paper-empty", "કોઈ Open Paper Position નથી. Strategy signal મળતાં Auto-Bot અહીં trade લેશે.");
      td.colSpan = 11;
      tr.appendChild(td);
      tbody.appendChild(tr);
      return;
    }

    rows.forEach((p) => {
      const netVal = Number(p.unrealized_net || 0);
      const rowTone = netVal > 0.005 ? "row-profit" : (netVal < -0.005 ? "row-loss" : "");
      const pillState = netVal > 0.005 ? "profit" : (netVal < -0.005 ? "loss" : "flat");
      const pillWord = netVal > 0.005 ? "PROFIT" : (netVal < -0.005 ? "LOSS" : "FLAT");
      const tr = el("tr", rowTone);
      tr.appendChild(el("td", "fw-bold", accMap[p.account_id] || p.account_id));
      const instTd = el("td");
      instTd.appendChild(el("div", "fw-bold", p.instrument));
      instTd.appendChild(el("div", "paper-sub-line", p.signal_reason || ""));
      tr.appendChild(instTd);
      tr.appendChild(el("td", "", p.instrument_type === "OPTION" ? `OPT (${p.lots}L)` : "SPOT"));
      tr.appendChild(el("td", p.direction === "SELL" ? "neg fw-bold" : "pos fw-bold", p.direction));
      tr.appendChild(el("td", "text-end", String(p.qty)));
      tr.appendChild(el("td", "text-end", `₹${fmtINR(p.entry_price)}`));
      tr.appendChild(el("td", "text-end fw-bold", `₹${fmtINR(p.current_ltp)}`));

      const progTd = el("td");
      if (Number(p.sl_spot || 0) > 0) {
        progTd.appendChild(el("div", "paper-sub-line", `Spot SL ₹${fmtINR(p.sl_spot)} → Tgt ₹${fmtINR(p.target_spot)}`));
      } else {
        progTd.appendChild(el("div", "paper-sub-line", `SL ₹${fmtINR(p.sl_price)} → Tgt ₹${fmtINR(p.target_price)}`));
      }
      const barWrap = el("div", "paper-prog-track");
      const barFill = el("div", `paper-prog-fill ${pnlClass(p.unrealized_net)}`);
      barFill.style.width = `${Math.max(0, Math.min(100, Number(p.progress_pct || 0)))}%`;
      barWrap.appendChild(barFill);
      progTd.appendChild(barWrap);
      tr.appendChild(progTd);

      tr.appendChild(el("td", `text-end fw-bold ${pnlClass(p.unrealized_gross)}`, fmtSignedINR(p.unrealized_gross)));
      const netTd = el("td", `text-end fw-bold ${pnlClass(netVal)}`);
      netTd.appendChild(el("span", `paper-pl-pill sm ${pillState}`, pillWord));
      netTd.appendChild(el("span", "paper-row-pnl-big", ` ${fmtSignedINR(netVal)}`));
      tr.appendChild(netTd);

      const actTd = el("td", "text-end");
      const exitBtn = el("button", "paper-btn-exit", "Exit");
      exitBtn.type = "button";
      exitBtn.addEventListener("click", async () => {
        try {
          const next = await apiJson(`/api/paper/position/${p.id}/exit`, { method: "POST" });
          renderAll(next);
        } catch (err) {
          alert(`Exit failed: ${err.message}`);
        }
      });
      actTd.appendChild(exitBtn);
      tr.appendChild(actTd);
      tbody.appendChild(tr);
    });
  }

  function renderTrades(data) {
    const tbody = document.getElementById("paper-trades-body");
    const cntEl = document.getElementById("paper-closed-cnt-badge");
    if (!tbody) return;
    const accMap = accountShortMap(data);
    const rows = (data.trades || []).filter((t) => _filterAcc === "all" || t.account_id === _filterAcc);
    if (cntEl) {
      const total = data.summary ? Number(data.summary.closed_trades || 0) : rows.length;
      cntEl.textContent = (_filterAcc === "all" && total > rows.length)
        ? `${rows.length}/${total}`
        : String(rows.length);
    }

    document.querySelectorAll(".paper-filter-pill").forEach((b) => {
      b.classList.toggle("active", b.dataset.acc === _filterAcc);
    });

    tbody.innerHTML = "";
    if (rows.length === 0) {
      const tr = el("tr");
      const td = el("td", "paper-empty", "હજી સુધી કોઈ closed paper trade નથી.");
      td.colSpan = 10;
      tr.appendChild(td);
      tbody.appendChild(tr);
      return;
    }

    rows.forEach((t) => {
      const tNet = Number(t.net_pnl || 0);
      const tTone = tNet > 0.005 ? "row-profit" : (tNet < -0.005 ? "row-loss" : "");
      const tState = tNet > 0.005 ? "profit" : (tNet < -0.005 ? "loss" : "flat");
      const tWord = tNet > 0.005 ? "PROFIT" : (tNet < -0.005 ? "LOSS" : "FLAT");
      const tr = el("tr", tTone);
      tr.appendChild(el("td", "paper-sub-line", `${(t.entry_time || "").slice(11, 16)} → ${(t.exit_time || "").slice(11, 16)}`));
      tr.appendChild(el("td", "fw-bold", accMap[t.account_id] || t.account_id));
      const instTd = el("td");
      instTd.appendChild(el("div", "fw-bold", t.instrument));
      instTd.appendChild(el("div", "paper-sub-line", t.signal_reason || ""));
      tr.appendChild(instTd);
      tr.appendChild(el("td", t.direction === "SELL" ? "neg fw-bold" : "pos fw-bold", `${t.direction} (${t.instrument_type === "OPTION" ? "OPT" : "EQ"})`));
      tr.appendChild(el("td", "text-end", String(t.qty)));
      tr.appendChild(el("td", "text-end", `₹${fmtINR(t.entry_price)} → ₹${fmtINR(t.exit_price)}`));
      tr.appendChild(el("td", "text-end", `₹${fmtINR(t.total_charges)}`));
      const tNetTd = el("td", `text-end fw-bold ${pnlClass(tNet)}`);
      tNetTd.appendChild(el("span", `paper-pl-pill sm ${tState}`, tWord));
      tNetTd.appendChild(el("span", "paper-row-pnl-big", ` ${fmtSignedINR(tNet)}`));
      tNetTd.appendChild(el("div", "paper-sub-line", `(${Number(t.return_pct || 0).toFixed(2)}%)`));
      tr.appendChild(tNetTd);
      const reasonCls = /target/i.test(t.exit_reason) ? "win" : (/stop/i.test(t.exit_reason) ? "loss" : "neutral");
      const rTd = el("td");
      rTd.appendChild(el("span", `paper-reason-pill ${reasonCls}`, t.exit_reason));
      tr.appendChild(rTd);
      tr.appendChild(el("td", "paper-sub-line", (t.mode || "").toUpperCase()));
      tbody.appendChild(tr);
    });
  }

  function renderEvents(data) {
    const list = document.getElementById("paper-events-list");
    if (!list) return;
    const accMap = accountShortMap(data);
    list.innerHTML = "";
    const evs = data.events || [];
    if (evs.length === 0) {
      list.appendChild(el("div", "paper-empty-sm", "No Auto-Bot activity logged yet."));
      return;
    }
    evs.forEach((ev) => {
      const item = el("div", `paper-event-row ev-${(ev.event_type || "").toLowerCase()}`);
      item.appendChild(el("span", "ev-time", (ev.ts || "").slice(11, 19)));
      item.appendChild(el("span", "ev-acc", accMap[ev.account_id] || ev.account_id));
      item.appendChild(el("span", "ev-type", ev.event_type));
      item.appendChild(el("span", "ev-msg", ev.message));
      list.appendChild(item);
    });
  }

  function renderAll(data) {
    _lastState = data;
    renderSummary(data);
    renderAccounts(data);
    renderPositions(data);
    renderTrades(data);
    renderEvents(data);
  }

  async function refresh() {
    if (!_active || _inFlight) return;
    _inFlight = true;
    try {
      const data = await apiJson("/api/paper/state");
      renderAll(data);
    } catch (err) {
      const badge = document.getElementById("paper-market-status");
      if (badge) {
        badge.textContent = `Paper API Error: ${err.message}`;
        badge.className = "paper-status-pill closed";
      }
    } finally {
      _inFlight = false;
    }
  }

  function openSettingsModal(acc) {
    _editingAccId = acc.account_id;
    const modal = document.getElementById("paper-settings-modal");
    if (!modal) return;
    document.getElementById("ps-title").textContent = `${acc.label} — Settings`;
    document.getElementById("ps-enabled").checked = Boolean(acc.enabled);
    document.getElementById("ps-mode").value = acc.trade_mode || "spot";
    document.getElementById("ps-capital").value = acc.per_trade_capital;
    document.getElementById("ps-lots").value = acc.option_lots;
    document.getElementById("ps-spot-sl").value = acc.spot_sl_pct;
    document.getElementById("ps-spot-tgt").value = acc.spot_target_pct;
    document.getElementById("ps-opt-sl").value = acc.sl_pct;
    document.getElementById("ps-opt-tgt").value = acc.target_pct;
    document.getElementById("ps-max-open").value = acc.max_open_trades;
    document.getElementById("ps-daily-loss").value = acc.daily_loss_limit;
    const cutEl = document.getElementById("ps-entry-cutoff");
    if (cutEl) cutEl.value = acc.entry_cutoff_time || (acc.account_id === "nifty_signal" ? "14:45" : "13:30");
    document.getElementById("ps-sq-time").value = acc.auto_square_off_time || "15:15";
    document.getElementById("ps-charges").checked = Boolean(acc.include_charges);
    const tslEl = document.getElementById("ps-tsl");
    if (tslEl) tslEl.checked = Boolean(acc.trailing_sl);
    document.getElementById("ps-slippage").value = acc.slippage_pct;
    modal.classList.remove("hidden");
  }

  function closeSettingsModal() {
    const modal = document.getElementById("paper-settings-modal");
    if (modal) modal.classList.add("hidden");
    _editingAccId = null;
  }

  function wireStaticControls() {
    const sqAllBtn = document.getElementById("btn-paper-sq-all");
    if (sqAllBtn) {
      sqAllBtn.addEventListener("click", async () => {
        if (!window.confirm("બધા strategies ના open paper positions અત્યારે close (Square-Off) કરવા છે?")) return;
        try {
          const next = await apiJson("/api/paper/square-off-all", { method: "POST", body: JSON.stringify({}) });
          renderAll(next);
        } catch (err) {
          alert(`Square-Off failed: ${err.message}`);
        }
      });
    }

    const csvBtn = document.getElementById("btn-paper-csv");
    if (csvBtn) {
      csvBtn.addEventListener("click", () => {
        window.location.href = `/api/paper/account/${encodeURIComponent(_filterAcc)}/csv`;
      });
    }

    document.querySelectorAll(".paper-filter-pill").forEach((btn) => {
      btn.addEventListener("click", () => {
        _filterAcc = btn.dataset.acc || "all";
        if (_lastState) renderAll(_lastState);
      });
    });

    const closeBtn = document.getElementById("btn-close-paper-settings");
    const cancelBtn = document.getElementById("btn-cancel-paper-settings");
    const modal = document.getElementById("paper-settings-modal");
    if (closeBtn) closeBtn.addEventListener("click", closeSettingsModal);
    if (cancelBtn) cancelBtn.addEventListener("click", closeSettingsModal);
    if (modal) {
      modal.addEventListener("click", (e) => {
        if (e.target === modal) closeSettingsModal();
      });
    }

    const form = document.getElementById("paper-settings-form");
    if (form) {
      form.addEventListener("submit", async (e) => {
        e.preventDefault();
        if (!_editingAccId) return;
        const payload = {
          enabled: document.getElementById("ps-enabled").checked,
          trade_mode: document.getElementById("ps-mode").value,
          per_trade_capital: Number(document.getElementById("ps-capital").value),
          option_lots: Number(document.getElementById("ps-lots").value),
          spot_sl_pct: Number(document.getElementById("ps-spot-sl").value),
          spot_target_pct: Number(document.getElementById("ps-spot-tgt").value),
          sl_pct: Number(document.getElementById("ps-opt-sl").value),
          target_pct: Number(document.getElementById("ps-opt-tgt").value),
          max_open_trades: Number(document.getElementById("ps-max-open").value),
          daily_loss_limit: Number(document.getElementById("ps-daily-loss").value),
          entry_cutoff_time: document.getElementById("ps-entry-cutoff")?.value || undefined,
          auto_square_off_time: document.getElementById("ps-sq-time").value,
          include_charges: document.getElementById("ps-charges").checked,
          trailing_sl: Boolean(document.getElementById("ps-tsl")?.checked),
          slippage_pct: Number(document.getElementById("ps-slippage").value),
        };
        try {
          const next = await apiJson(`/api/paper/account/${_editingAccId}/settings`, {
            method: "POST",
            body: JSON.stringify(payload),
          });
          closeSettingsModal();
          renderAll(next);
        } catch (err) {
          alert(`Save failed: ${err.message}`);
        }
      });
    }
  }

  function renderBacktestTrades(trades) {
    const wrap = document.getElementById("bt-table-wrap");
    const tbody = document.getElementById("bt-trades-body");
    if (!wrap || !tbody) return;
    tbody.innerHTML = "";
    if (!trades || trades.length === 0) {
      wrap.classList.add("hidden");
      return;
    }
    wrap.classList.remove("hidden");
    trades.forEach((t) => {
      const n = Number(t.net_pnl || 0);
      const st = n > 0.005 ? "profit" : (n < -0.005 ? "loss" : "flat");
      const wd = n > 0.005 ? "PROFIT" : (n < -0.005 ? "LOSS" : "FLAT");
      const tr = el("tr", st === "profit" ? "row-profit" : (st === "loss" ? "row-loss" : ""));
      tr.appendChild(el("td", "paper-sub-line", `${t.entry_time || t.date || ""} → ${t.exit_time || ""}`));
      tr.appendChild(el("td", "fw-bold", t.symbol || ""));
      tr.appendChild(el("td", (t.side === "SELL" || t.side === "SHORT") ? "neg fw-bold" : "pos fw-bold", t.side || ""));
      tr.appendChild(el("td", "text-end", `₹${fmtINR(t.entry)} → ₹${fmtINR(t.exit)}`));
      tr.appendChild(el("td", `text-end fw-bold ${pnlClass(t.gross_pnl)}`, fmtSignedINR(t.gross_pnl)));
      tr.appendChild(el("td", "text-end", `₹${fmtINR(t.charges)}`));
      const netTd = el("td", `text-end fw-bold ${pnlClass(n)}`);
      netTd.appendChild(el("span", `paper-pl-pill sm ${st}`, wd));
      netTd.appendChild(el("span", "paper-row-pnl-big", ` ${fmtSignedINR(n)}`));
      tr.appendChild(netTd);
      const rCls = /target/i.test(t.exit_reason) ? "win" : (/stop/i.test(t.exit_reason) ? "loss" : "neutral");
      const rTd = el("td");
      rTd.appendChild(el("span", `paper-reason-pill ${rCls}`, t.exit_reason || ""));
      tr.appendChild(rTd);
      tbody.appendChild(tr);
    });
  }

  async function runBacktestUi(mode) {
    const statusEl = document.getElementById("bt-status");
    const gridEl = document.getElementById("bt-summary-grid");
    const btnN = document.getElementById("btn-bt-nifty");
    const btnS = document.getElementById("btn-bt-stocks");
    if (btnN) btnN.disabled = true;
    if (btnS) btnS.disabled = true;
    if (statusEl) statusEl.textContent = mode === "nifty"
      ? "Running Nifty 1m / 3m / 5m backtest on historical candles..."
      : "Running Stock ★ (10 liquid F&O) multi-day backtest...";
    try {
      const payload = {
        mode,
        capital: Number(document.getElementById("bt-capital")?.value || 50000),
        sl_pct: Number(document.getElementById("bt-sl")?.value || 0.75),
        target_pct: Number(document.getElementById("bt-tgt")?.value || 1.5),
        slippage_pct: Number(document.getElementById("bt-slip")?.value || 0.05),
        trailing_sl: Boolean(document.getElementById("bt-tsl")?.checked),
        include_charges: Boolean(document.getElementById("bt-chg")?.checked),
        use_oi_filter: Boolean(document.getElementById("bt-oi")?.checked),
      };
      const res = await apiJson("/api/paper/backtest", {
        method: "POST",
        body: JSON.stringify(payload),
      });
      if (statusEl) statusEl.textContent = `[${String(res.data_source || "").toUpperCase()}] ${res.note || ""}`;
      if (gridEl) {
        gridEl.innerHTML = "";
        gridEl.classList.remove("hidden");
        if (mode === "nifty") {
          const allTrades = [];
          (res.timeframes || []).forEach((tfRes) => {
            const s = tfRes.summary || {};
            const isBest = res.best_timeframe && res.best_timeframe === tfRes.timeframe;
            const n = Number(s.net_pnl || 0);
            const cls = n > 0.005 ? "profit" : (n < -0.005 ? "loss" : "flat");
            const card = el("div", `bt-res-card ${cls}${isBest ? " best" : ""}`);
            const hdr = el("div", "bt-res-hdr");
            hdr.appendChild(el("span", "bt-res-title", `NIFTY ${tfRes.timeframe}`));
            if (isBest) hdr.appendChild(el("span", "bt-best-badge", "BEST"));
            card.appendChild(hdr);
            card.appendChild(el("div", `bt-res-pnl ${pnlClass(n)}`, fmtSignedINR(n)));
            card.appendChild(el("div", "bt-res-line", `Pts: ${s.net_pts >= 0 ? "+" : ""}${s.net_pts} • Gross: ${fmtSignedINR(s.gross_pnl)} • Chg: ₹${fmtINR(s.total_charges)}`));
            card.appendChild(el("div", "bt-res-line", `Trades: ${s.total_trades} • Win Rate: ${s.win_rate}% (${s.wins}W/${s.losses}L) • BE: ${s.breakevens}`));
            card.appendChild(el("div", "bt-res-line", `PF: ${s.profit_factor} • Max DD: ₹${fmtINR(Math.abs(s.max_drawdown))} • OI Cov: ${tfRes.oi_coverage_pct}%`));
            gridEl.appendChild(card);
            (tfRes.trades || []).slice(0, 15).forEach((t) => allTrades.push(t));
          });
          renderBacktestTrades(allTrades);
        } else {
          const s = res.summary || {};
          const n = Number(s.net_pnl || 0);
          const cls = n > 0.005 ? "profit" : (n < -0.005 ? "loss" : "flat");
          const card = el("div", `bt-res-card ${cls} wide`);
          const hdr = el("div", "bt-res-hdr");
          hdr.appendChild(el("span", "bt-res-title", `Stock ★ (${res.stocks_tested} F&O Stocks • ${res.days_covered} Trading Days)`));
          hdr.appendChild(el("span", `paper-pl-pill ${cls}`, n > 0 ? "PROFIT" : (n < 0 ? "LOSS" : "FLAT")));
          card.appendChild(hdr);
          card.appendChild(el("div", `bt-res-pnl ${pnlClass(n)}`, fmtSignedINR(n)));
          card.appendChild(el("div", "bt-res-line", `Gross: ${fmtSignedINR(s.gross_pnl)} • Charges: ₹${fmtINR(s.total_charges)} • Avg/Trade: ${fmtSignedINR(s.avg_pnl)}`));
          card.appendChild(el("div", "bt-res-line", `Trades: ${s.total_trades} • Win Rate: ${s.win_rate}% (${s.wins}W/${s.losses}L) • BE: ${s.breakevens} • PF: ${s.profit_factor} • Max DD: ₹${fmtINR(Math.abs(s.max_drawdown))}`));
          gridEl.appendChild(card);
          renderBacktestTrades(res.trades || []);
        }
      }
    } catch (err) {
      if (statusEl) statusEl.textContent = `Backtest error: ${err.message}`;
    } finally {
      if (btnN) btnN.disabled = false;
      if (btnS) btnS.disabled = false;
    }
  }

  const btNiftyBtn = document.getElementById("btn-bt-nifty");
  const btStocksBtn = document.getElementById("btn-bt-stocks");
  if (btNiftyBtn) btNiftyBtn.addEventListener("click", () => runBacktestUi("nifty"));
  if (btStocksBtn) btStocksBtn.addEventListener("click", () => runBacktestUi("stocks"));

  wireStaticControls();

  window.TWRPaper = {
    setActive(isActive) {
      _active = Boolean(isActive);
      if (_timer) {
        clearInterval(_timer);
        _timer = null;
      }
      if (_active) {
        refresh();
        _timer = setInterval(refresh, 1000);
      }
    },
    refresh,
  };
})();
