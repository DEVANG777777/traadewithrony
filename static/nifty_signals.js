/* ============================================================================
   Nifty 50 1m 9-EMA Cross + Volume (> prev 2) + 3-OTM OI Signal Overlay (1:1.5 RR, Today's Chart)
   Renders BUY/SELL arrows, Entry / SL (Prev 2 Low-3 / High+3) / Target (1.5x Risk) zones,
   live status pill, and interactive Signal dropdown with clickable trade log.
   Canvas z-index: 5 (below drawing tools z-index: 6, pointer-events: none).
   ============================================================================ */
(function () {
  "use strict";

  function clamp(val, min, max) {
    return Math.max(min, Math.min(max, val));
  }

  function fmtPrice(v) {
    const n = Number(v || 0);
    return n.toLocaleString("en-IN", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  }

  function fmtSigned(v, dec = 1) {
    const n = Number(v || 0);
    return `${n >= 0 ? "+" : "-"}${Math.abs(n).toFixed(dec)}`;
  }

  function fmtLakhs(v) {
    return `${(Number(v || 0) / 100000).toFixed(1)}L`;
  }

  function drawRoundedRect(ctx, x, y, w, h, r) {
    const radius = Math.min(r, Math.abs(w) / 2, Math.abs(h) / 2);
    ctx.beginPath();
    ctx.moveTo(x + radius, y);
    ctx.lineTo(x + w - radius, y);
    ctx.quadraticCurveTo(x + w, y, x + w, y + radius);
    ctx.lineTo(x + w, y + h - radius);
    ctx.quadraticCurveTo(x + w, y + h, x + w - radius, y + h);
    ctx.lineTo(x + radius, y + h);
    ctx.quadraticCurveTo(x, y + h, x, y + h - radius);
    ctx.lineTo(x, y + radius);
    ctx.quadraticCurveTo(x, y, x + radius, y);
    ctx.closePath();
  }

  function drawPill(ctx, text, cx, cy, bg, fg, border, plotW, plotH, fontSize, align = "center") {
    ctx.save();
    ctx.font = `700 ${fontSize}px Inter, -apple-system, BlinkMacSystemFont, sans-serif`;
    const m = ctx.measureText(text);
    const padX = 6;
    const w = Math.ceil(m.width) + padX * 2;
    const h = Math.ceil(fontSize * 1.45) + 3;
    let px = cx - w / 2;
    if (align === "right") px = cx - w;
    else if (align === "left") px = cx;
    px = clamp(Math.round(px), 2, Math.max(2, plotW - w - 2));
    const py = clamp(Math.round(cy - h / 2), 2, Math.max(2, plotH - h - 2));

    drawRoundedRect(ctx, px, py, w, h, 4);
    ctx.fillStyle = bg;
    ctx.fill();
    if (border) {
      ctx.strokeStyle = border;
      ctx.lineWidth = 1;
      ctx.stroke();
    }
    ctx.fillStyle = fg;
    ctx.textAlign = "center";
    ctx.textBaseline = "middle";
    ctx.fillText(text, px + w / 2, py + h / 2 + 0.5);
    ctx.restore();
  }

  class NiftySignalOverlay {
    constructor(cfg) {
      this.containerEl = cfg.containerEl;
      this.chart = cfg.chart;
      this.getSeries = cfg.getSeries;
      this.getOrderedTimes = cfg.getOrderedTimes || (() => []);
      this.sigBtn = cfg.sigBtn || null;
      this.sigMenu = cfg.sigMenu || null;
      this.badgeEl = cfg.badgeEl || null;
      this.onBeforeMenuOpen = cfg.onBeforeMenuOpen || (() => {});
      this.onJumpToTime = cfg.onJumpToTime || (() => {});

      this.data = null;
      this.enabled = true;
      this.showHistoryBoxes = true;
      this.timeToIdx = new Map();
      this._lastTimesLen = -1;
      this._lastTimesTail = -1;
      this._lastMarkerSig = "";
      this._lastMenuSig = "";
      this._lastBadgeSig = "";
      this.rafPending = false;

      this._setupCanvas();
      this._setupMenu();
      this._bindEvents();
      this._syncButton();
    }

    _setupCanvas() {
      this.canvas = document.createElement("canvas");
      this.canvas.className = "nifty-sig-canvas";
      this.containerEl.appendChild(this.canvas);
      this.ctx = this.canvas.getContext("2d");

      if (typeof ResizeObserver !== "undefined") {
        this.resizeObserver = new ResizeObserver(() => this.scheduleRedraw());
        this.resizeObserver.observe(this.containerEl);
      }
    }

    _setupMenu() {
      if (this.sigBtn) {
        this.sigBtn.addEventListener("click", (e) => {
          e.stopPropagation();
          const willOpen = this.sigMenu ? this.sigMenu.classList.contains("hidden") : false;
          this.onBeforeMenuOpen();
          if (willOpen && this.sigMenu) {
            this._renderMenu(true);
            this.sigMenu.classList.remove("hidden");
            this.sigBtn.classList.add("open");
          }
        });
      }
      if (this.sigMenu) {
        this.sigMenu.addEventListener("click", (e) => {
          e.stopPropagation();
          const row = e.target.closest("[data-sig-time]");
          if (row) {
            const t = Number(row.dataset.sigTime);
            if (t) {
              this.onJumpToTime(t);
              this.sigMenu.classList.add("hidden");
              if (this.sigBtn) this.sigBtn.classList.remove("open");
            }
          }
        });
        this.sigMenu.addEventListener("change", (e) => {
          const inp = e.target.closest("input[data-sig-opt]");
          if (!inp) return;
          if (inp.dataset.sigOpt === "enabled") {
            this.enabled = Boolean(inp.checked);
          } else if (inp.dataset.sigOpt === "history") {
            this.showHistoryBoxes = Boolean(inp.checked);
          }
          this._syncButton();
          this._applyMarkers(true);
          this.scheduleRedraw();
        });
      }
      if (this.badgeEl) {
        this.badgeEl.addEventListener("click", () => {
          const t = Number(this.badgeEl.dataset.sigTime || 0);
          if (t) this.onJumpToTime(t);
        });
      }
    }

    _syncButton() {
      if (!this.sigBtn) return;
      this.sigBtn.classList.toggle("active", Boolean(this.enabled));
    }

    _bindEvents() {
      const ts = this.chart.timeScale();
      ts.subscribeVisibleLogicalRangeChange(() => this.scheduleRedraw());
      this.containerEl.addEventListener("wheel", () => this.scheduleRedraw(), { passive: true });
      this.containerEl.addEventListener(
        "pointermove",
        (e) => {
          if (e.buttons !== 0) this.scheduleRedraw();
        },
        true
      );
    }

    setSignals(data) {
      this.data = data || null;
      this._applyMarkers(false);
      this._renderBadge();
      if (this.sigMenu && !this.sigMenu.classList.contains("hidden")) {
        this._renderMenu(false);
      }
      this.scheduleRedraw();
    }

    _applyMarkers(force) {
      const series = this.getSeries();
      if (!series || typeof series.setMarkers !== "function") return;
      if (!this.enabled || !this.data) {
        if (force || this._lastMarkerSig !== "OFF") {
          this._lastMarkerSig = "OFF";
          series.setMarkers([]);
        }
        return;
      }
      const list = Array.isArray(this.data.signals) ? this.data.signals : [];
      const frm = this.data.forming_signal || null;
      const mSig = `${list.length}|${list.length ? list[list.length - 1].entry_time : 0}|${frm ? `${frm.time}:${frm.side}` : ""}`;
      if (!force && this._lastMarkerSig === mSig) return;
      this._lastMarkerSig = mSig;

      const isOpt = Boolean(this.data && this.data.is_option);
      const optType = (this.data && this.data.option_type) || "CE";
      const markers = [];
      for (const s of list) {
        const isLong = s.side === "LONG";
        markers.push({
          time: Number(s.entry_time),
          position: isOpt ? "belowBar" : (isLong ? "belowBar" : "aboveBar"),
          color: isOpt ? (optType === "PE" ? "#7c3aed" : "#089981") : (isLong ? "#089981" : "#f23645"),
          shape: isOpt ? "arrowUp" : (isLong ? "arrowUp" : "arrowDown"),
          text: isOpt ? `BUY ${optType}` : (isLong ? "BUY" : "SELL"),
          size: 2,
        });
      }
      if (frm && !this.data.active_trade) {
        const isLong = frm.side === "LONG";
        markers.push({
          time: Number(frm.time),
          position: isOpt ? "belowBar" : (isLong ? "belowBar" : "aboveBar"),
          color: "#d97706",
          shape: isOpt ? "arrowUp" : (isLong ? "arrowUp" : "arrowDown"),
          text: isOpt ? `BUY ${optType}?` : (isLong ? "BUY?" : "SELL?"),
          size: 2,
        });
      }
      markers.sort((a, b) => a.time - b.time);
      series.setMarkers(markers);
    }

    _renderBadge() {
      if (!this.badgeEl) return;
      if (!this.data) {
        this.badgeEl.classList.add("hidden");
        return;
      }
      const isOpt = Boolean(this.data.is_option);
      const optType = this.data.option_type || "CE";
      const lotSize = Number(this.data.lot_size || 65);
      const act = this.data.active_trade;
      const frm = this.data.forming_signal;
      const last = this.data.latest_signal;
      const st = this.data.stats || {};
      const oi = this.data.oi_status || {};
      const vw = this.data.view || {};
      const vwPrefix = !isOpt && vw.dir === "up"
        ? `VIEW UP${vw.target ? `→${fmtPrice(vw.target)}` : ""} (LONG) • `
        : (!isOpt && vw.dir === "down" ? `VIEW DOWN${vw.target ? `→${fmtPrice(vw.target)}` : ""} (SHORT) • ` : "");

      let cls = "strategy-pill unmatched";
      let txt = "";
      let jumpTime = 0;

      if (act) {
        const isLong = act.side === "LONG";
        const sideLbl = isOpt ? `▲ BUY ${optType}` : (isLong ? "▲ BUY" : "▼ SELL");
        const riskRsPart = isOpt ? ` | Risk:₹${Math.round(Number(act.risk_rs || act.risk * lotSize)).toLocaleString("en-IN")}` : "";
        cls = `strategy-pill ${isLong ? "matched" : "sig-badge-short"}`;
        txt = `${vwPrefix}${sideLbl} ACTIVE • E:${fmtPrice(act.entry)} | SL:${fmtPrice(act.sl)} | T:${fmtPrice(act.target)}${riskRsPart} | Live:${fmtSigned(act.pnl)}`;
        jumpTime = Number(act.entry_time);
      } else if (frm) {
        const isLong = frm.side === "LONG";
        const sideLbl = isOpt ? `BUY ${optType}` : (isLong ? "BUY" : "SELL");
        cls = "strategy-pill sig-badge-forming";
        txt = `${vwPrefix}⏳ FORMING ${sideLbl} (${frm.time_str}) • E:${fmtPrice(frm.entry)} | SL:${fmtPrice(frm.sl)} | T:${fmtPrice(frm.target)}`;
        jumpTime = Number(frm.time);
      } else if (last) {
        const isLong = last.side === "LONG";
        const sideLbl = isOpt ? `▲ BUY ${optType}` : (isLong ? "▲ BUY" : "▼ SELL");
        const icon = last.outcome === "TARGET" ? "✓" : (last.outcome === "SL" ? "✕" : "EOD");
        const todayStr = st.today_trades > 0
          ? ` • Today: ${st.today_wins}W/${st.today_losses}L (${fmtSigned(st.today_pts)} pts${isOpt ? ` / ${Number(st.today_pts) >= 0 ? "+" : "-"}₹${Math.abs(Math.round(Number(st.today_pts) * lotSize)).toLocaleString("en-IN")}` : ""})`
          : "";
        cls = `strategy-pill ${last.pnl >= 0 ? "matched" : "sig-badge-short"}`;
        txt = `${vwPrefix}⚡ ${sideLbl} ${last.entry_time_str} (${fmtSigned(last.pnl)} ${icon})${todayStr}`;
        jumpTime = Number(last.entry_time);
      } else if (!isOpt && oi.total > 0 && !oi.ready) {
        txt = `${vwPrefix}⚡ Loading 3-OTM OI (${oi.loaded}/${oi.total})...`;
      } else if (isOpt) {
        txt = `⚡ ${this.data.contract_name || optType}: No ${optType === "PE" ? "SHORT→PE" : "LONG→CE"} trade today`;
      } else {
        txt = `${vwPrefix}⚡ 9EMA+Vol+3OTM-OI (1:1.5): No signal yet (${this.data.timeframe || "1m"})`;
      }

      const bSig = `${cls}|${txt}|${jumpTime}`;
      if (this._lastBadgeSig === bSig) return;
      this._lastBadgeSig = bSig;
      this.badgeEl.className = cls;
      this.badgeEl.textContent = txt;
      this.badgeEl.dataset.sigTime = jumpTime ? String(jumpTime) : "";
    }

    _renderMenu(force) {
      if (!this.sigMenu) return;
      const d = this.data || {};
      const st = d.stats || {};
      const oi = d.oi_status || {};
      const list = Array.isArray(d.signals) ? d.signals : [];
      const mSig = `${this.enabled}|${this.showHistoryBoxes}|${d.sig || ""}`;
      if (!force && this._lastMenuSig === mSig) return;
      this._lastMenuSig = mSig;

      const isOpt = Boolean(d.is_option);
      const optType = d.option_type || "CE";
      const lotSize = Number(d.lot_size || 65);
      const oiTxt = isOpt
        ? `${d.contract_name || optType} • 1 Lot=${lotSize} • SL Low • 1:1.5 RR`
        : (oi.total > 0
            ? (oi.ready
                ? `3-OTM OI (${oi.expiry || "--"}): Ready (${oi.loaded}/${oi.total}) • Today ${st.today_date || "--"}`
                : `3-OTM OI (${oi.expiry || "--"}): Loading ${oi.loaded}/${oi.total}...`)
            : `3-OTM OI (${oi.expiry || "--"}): Ready • Today ${st.today_date || "--"}`);

      const recent = list.slice(-12).reverse();
      const rowsHtml = recent.length > 0
        ? recent.map((s) => {
            const isLong = s.side === "LONG";
            const outCls = s.outcome === "ACTIVE" ? "sig-active" : (s.pnl >= 0 ? "sig-win" : "sig-loss");
            const outTxt = s.outcome === "TARGET" ? `${fmtSigned(s.pnl)} ✓` : (s.outcome === "SL" ? `${fmtSigned(s.pnl)} ✕` : (s.outcome === "ACTIVE" ? `LIVE ${fmtSigned(s.pnl)}` : `${fmtSigned(s.pnl)} EOD`));
            const sideText = isOpt ? `▲ BUY ${optType}` : (isLong ? "▲ BUY" : "▼ SELL");
            const subMeta = isOpt
              ? `Risk: ₹${Math.round(Number(s.risk_rs || (s.risk * lotSize))).toLocaleString("en-IN")} (${Number(s.risk || 0).toFixed(2)}×${lotSize}) • SL Bar: ${s.sl_time_str || "--"}`
              : `Put OI: ${fmtLakhs(s.put_oi)} vs Call OI: ${fmtLakhs(s.call_oi)} • Risk: ${Number(s.risk || 0).toFixed(1)} pts`;
            return `
              <button type="button" class="sig-row" data-sig-time="${s.entry_time}">
                <div class="sig-row-top">
                  <span class="sig-side ${isLong ? "sig-long" : "sig-short"}">${sideText}</span>
                  <span class="sig-time">${s.date.slice(5)} ${s.entry_time_str}</span>
                  <span class="sig-out ${outCls}">${outTxt}</span>
                </div>
                <div class="sig-row-sub">
                  E:${fmtPrice(s.entry)} • SL:${fmtPrice(s.sl)} • T:${fmtPrice(s.target)}
                </div>
                <div class="sig-row-oi">${subMeta}</div>
              </button>
            `;
          }).join("")
        : `<div class="sig-empty">No matching signals in loaded candles yet.</div>`;

      const lotRs = Math.round(Number(st.net_pts || 0) * lotSize);
      const menuTitle = isOpt
        ? `${d.contract_name || optType} • ITM Option Trades (1:1.5 RR)`
        : "9 EMA + Vol (&gt;2) + 3-OTM OI • SL Prev2 ±3 • 1:1.5 RR";
      this.sigMenu.innerHTML = `
        <div class="ind-menu-title">${menuTitle}</div>
        <label class="ind-option">
          <span class="ind-option-left">
            <input type="checkbox" data-sig-opt="enabled" ${this.enabled ? "checked" : ""} />
            <span class="swatch" style="background:#089981"></span>
            <span><strong>Show Chart Signals</strong></span>
          </span>
        </label>
        <label class="ind-option">
          <span class="ind-option-left">
            <input type="checkbox" data-sig-opt="history" ${this.showHistoryBoxes ? "checked" : ""} />
            <span class="swatch" style="background:#1d4ed8"></span>
            <span>Show Past Trade Boxes</span>
          </span>
        </label>
        <div class="sig-oi-status">${oiTxt}</div>
        <div class="sig-stats-grid">
          <div class="sig-stat"><span>Trades</span><strong>${st.total || 0}</strong></div>
          <div class="sig-stat"><span>Win %</span><strong>${Number(st.win_rate || 0).toFixed(1)}%</strong></div>
          <div class="sig-stat"><span>Net Pts</span><strong class="${Number(st.net_pts || 0) >= 0 ? "pos" : "neg"}">${fmtSigned(st.net_pts || 0)}</strong></div>
          <div class="sig-stat"><span>1 Lot ₹</span><strong class="${lotRs >= 0 ? "pos" : "neg"}">${lotRs >= 0 ? "+" : "-"}₹${Math.abs(lotRs).toLocaleString("en-IN")}</strong></div>
        </div>
        <div class="sig-list-head">Recent Signals (click to jump)</div>
        <div class="sig-list">${rowsHtml}</div>
      `;
    }

    _syncTimeIndex() {
      const times = this.getOrderedTimes() || [];
      const len = times.length;
      const tail = len > 0 ? Number(times[len - 1]) : -1;
      if (len === this._lastTimesLen && tail === this._lastTimesTail) return times;
      this._lastTimesLen = len;
      this._lastTimesTail = tail;
      this.timeToIdx.clear();
      for (let i = 0; i < len; i++) {
        this.timeToIdx.set(Number(times[i]), i);
      }
      return times;
    }

    _timeToLogical(tsVal, times) {
      const key = Number(tsVal);
      if (this.timeToIdx.has(key)) return this.timeToIdx.get(key);
      const len = times.length;
      if (len === 0) return null;
      if (key <= Number(times[0])) return 0;
      if (key >= Number(times[len - 1])) return len - 1;
      let lo = 0;
      let hi = len - 1;
      while (lo <= hi) {
        const mid = (lo + hi) >> 1;
        const mv = Number(times[mid]);
        if (mv === key) return mid;
        if (mv < key) lo = mid + 1;
        else hi = mid - 1;
      }
      if (lo >= len) return len - 1;
      if (hi < 0) return 0;
      return Math.abs(Number(times[lo]) - key) < Math.abs(key - Number(times[hi])) ? lo : hi;
    }

    _timeToX(tsVal, times) {
      const idx = this._timeToLogical(tsVal, times);
      if (idx === null) return null;
      return this.chart.timeScale().logicalToCoordinate(idx);
    }

    _priceToY(price) {
      const series = this.getSeries();
      if (!series || price == null) return null;
      return series.priceToCoordinate(Number(price));
    }

    _getPlotMetrics() {
      const pane = typeof this.chart.paneSize === "function" ? this.chart.paneSize() : null;
      const rect = this.containerEl.getBoundingClientRect();
      const tsWidth = this.chart.timeScale().width();
      const plotW = pane && pane.width > 0 ? pane.width : (tsWidth > 0 ? tsWidth : rect.width);
      const plotH = pane && pane.height > 0 ? pane.height : Math.max(0, rect.height - 24);
      return {
        canvasW: rect.width,
        canvasH: rect.height,
        plotW,
        plotH,
      };
    }

    scheduleRedraw() {
      if (this.rafPending) return;
      this.rafPending = true;
      requestAnimationFrame(() => {
        this.rafPending = false;
        this.redraw();
      });
    }

    _drawTradeBox(ctx, t, times, lastIdx, isFocus, isForming, plotW, plotH, fontSize) {
      const x1 = this._timeToX(isForming ? t.time : t.entry_time, times);
      const x2Raw = (t.outcome === "ACTIVE" || isForming)
        ? this.chart.timeScale().logicalToCoordinate(lastIdx + 6)
        : this._timeToX(t.exit_time, times);
      if (x1 === null || x2Raw === null) return;
      const left = x1;
      const right = Math.max(left + (isFocus ? 28 : 14), x2Raw);
      if (right < -8 || left > plotW + 8) return;

      const yE = this._priceToY(t.entry);
      const yT = this._priceToY(t.target);
      const yS = this._priceToY(t.sl);
      if (yE === null || yT === null || yS === null) return;
      const topAll = Math.min(yE, yT, yS);
      const botAll = Math.max(yE, yT, yS);
      if (botAll < -16 || topAll > plotH + 16) return;

      const boxW = right - left;
      const tpTop = Math.min(yE, yT);
      const tpH = Math.abs(yT - yE);
      const slTop = Math.min(yE, yS);
      const slH = Math.abs(yS - yE);

      ctx.save();
      if (isForming) ctx.setLineDash([4, 3]);
      // Target Zone (Green)
      ctx.fillStyle = isFocus ? "rgba(8, 153, 129, 0.14)" : "rgba(8, 153, 129, 0.08)";
      ctx.fillRect(left, tpTop, boxW, tpH);
      ctx.strokeStyle = isFocus ? "rgba(8, 153, 129, 0.85)" : "rgba(8, 153, 129, 0.48)";
      ctx.lineWidth = isFocus ? 1.2 : 0.8;
      ctx.strokeRect(left, tpTop, boxW, tpH);

      // SL Zone (Red)
      ctx.fillStyle = isFocus ? "rgba(242, 54, 69, 0.14)" : "rgba(242, 54, 69, 0.08)";
      ctx.fillRect(left, slTop, boxW, slH);
      ctx.strokeStyle = isFocus ? "rgba(242, 54, 69, 0.85)" : "rgba(242, 54, 69, 0.48)";
      ctx.strokeRect(left, slTop, boxW, slH);

      // Entry Line
      ctx.beginPath();
      ctx.moveTo(left, Math.round(yE) + 0.5);
      ctx.lineTo(right, Math.round(yE) + 0.5);
      ctx.strokeStyle = isForming ? "#d97706" : (isFocus ? "#1d4ed8" : "#475569");
      ctx.lineWidth = isFocus ? 1.6 : 1.0;
      ctx.stroke();
      ctx.restore();

      const isLong = t.side === "LONG";
      const isOpt = Boolean(this.data && this.data.is_option);
      const optType = (this.data && this.data.option_type) || "CE";
      const lotSize = Number((this.data && this.data.lot_size) || 65);
      if (isFocus || isForming) {
        const tgtPts = Math.abs(t.target - t.entry);
        const slPts = Math.abs(t.entry - t.sl);
        const tgtLbl = isOpt
          ? `TARGET ${fmtPrice(t.target)} (+${tgtPts.toFixed(1)} | +₹${Math.round(tgtPts * lotSize).toLocaleString("en-IN")})`
          : `TARGET ${fmtPrice(t.target)} (+${tgtPts.toFixed(1)})`;
        const eLabel = isForming
          ? `FORMING ${isOpt ? `BUY ${optType}` : (isLong ? "BUY" : "SELL")} ${fmtPrice(t.entry)}`
          : `${isOpt ? `BUY ${optType}` : (isLong ? "BUY" : "SELL")} ${fmtPrice(t.entry)} (1:1.5)`;
        const slLbl = isOpt
          ? `SL ${fmtPrice(t.sl)} (-${slPts.toFixed(1)} | -₹${Math.round(slPts * lotSize).toLocaleString("en-IN")})`
          : `SL ${fmtPrice(t.sl)} (-${slPts.toFixed(1)})`;
        const anchorX = clamp(right - 4, 52, plotW - 4);
        drawPill(
          ctx,
          tgtLbl,
          anchorX,
          isLong ? yT - 10 : yT + 10,
          "#089981",
          "#ffffff",
          "#047857",
          plotW,
          plotH,
          fontSize,
          "right"
        );
        drawPill(
          ctx,
          eLabel,
          anchorX,
          yE,
          isForming ? "#d97706" : "#1e293b",
          "#ffffff",
          isForming ? "#b45309" : "#2962ff",
          plotW,
          plotH,
          fontSize,
          "right"
        );
        drawPill(
          ctx,
          slLbl,
          anchorX,
          isLong ? yS + 10 : yS - 10,
          "#f23645",
          "#ffffff",
          "#b91c1c",
          plotW,
          plotH,
          fontSize,
          "right"
        );
      } else {
        const isWin = t.pnl >= 0;
        const outTxt = t.outcome === "TARGET" ? `${fmtSigned(t.pnl)} ✓` : (t.outcome === "SL" ? `${fmtSigned(t.pnl)} ✕` : `${fmtSigned(t.pnl)}`);
        drawPill(
          ctx,
          outTxt,
          right,
          t.outcome === "TARGET" ? yT : (t.outcome === "SL" ? yS : yE),
          isWin ? "#089981" : "#f23645",
          "#ffffff",
          null,
          plotW,
          plotH,
          Math.max(8.5, fontSize - 1)
        );
      }
    }

    redraw() {
      if (!this.ctx || !this.containerEl) return;
      const { canvasW, canvasH, plotW, plotH } = this._getPlotMetrics();
      if (canvasW <= 0 || canvasH <= 0) return;

      const dpr = Math.max(1, window.devicePixelRatio || 1);
      const targetW = Math.round(canvasW * dpr);
      const targetH = Math.round(canvasH * dpr);
      if (this.canvas.width !== targetW || this.canvas.height !== targetH) {
        this.canvas.width = targetW;
        this.canvas.height = targetH;
      }

      const ctx = this.ctx;
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      ctx.clearRect(0, 0, canvasW, canvasH);

      if (!this.enabled || !this.data || !this.getSeries()) return;
      const times = this._syncTimeIndex();
      if (times.length === 0) return;

      const lastIdx = times.length - 1;
      const isHd = Boolean(this.containerEl.closest(".panel-card.hd-expanded"));
      const fontSize = isHd ? 11 : 9.5;
      const list = Array.isArray(this.data.signals) ? this.data.signals : [];
      const focusTrade = this.data.active_trade || this.data.latest_signal || null;
      const forming = this.data.forming_signal || null;

      ctx.save();
      ctx.beginPath();
      ctx.rect(0, 0, plotW, plotH);
      ctx.clip();

      if (this.showHistoryBoxes) {
        for (const t of list) {
          if (focusTrade && Number(t.entry_time) === Number(focusTrade.entry_time)) continue;
          this._drawTradeBox(ctx, t, times, lastIdx, false, false, plotW, plotH, fontSize);
        }
      }
      if (focusTrade) {
        this._drawTradeBox(ctx, focusTrade, times, lastIdx, true, false, plotW, plotH, fontSize);
      }
      if (forming && !this.data.active_trade) {
        this._drawTradeBox(ctx, forming, times, lastIdx, true, true, plotW, plotH, fontSize);
      }

      // Draw User's Nifty Price View Target horizontal line
      const vw = this.data.view;
      if (vw && (vw.dir === "up" || vw.dir === "down") && vw.target) {
        const yView = this._priceToY(vw.target);
        if (yView !== null && yView >= -12 && yView <= plotH + 12) {
          const isUp = vw.dir === "up";
          const lineCol = isUp ? "#059669" : "#dc2626";
          ctx.save();
          ctx.beginPath();
          ctx.setLineDash([7, 4]);
          ctx.moveTo(0, Math.round(yView) + 0.5);
          ctx.lineTo(plotW - 2, Math.round(yView) + 0.5);
          ctx.strokeStyle = lineCol;
          ctx.lineWidth = 1.6;
          ctx.stroke();
          ctx.restore();

          const reachedTxt = vw.reached ? " ✓ REACHED" : "";
          drawPill(
            ctx,
            `🎯 VIEW ${isUp ? "UP" : "DOWN"} TARGET ${fmtPrice(vw.target)}${reachedTxt}`,
            plotW - 6,
            yView,
            lineCol,
            "#ffffff",
            null,
            plotW,
            plotH,
            fontSize,
            "right"
          );
        }
      }

      ctx.restore();
    }
  }

  window.NiftySignalOverlay = NiftySignalOverlay;
})();
