/* TradeWithRony Angel One Terminal — Lightweight 7-Day HD Charts, Running + Cursor OHLC, Date+Time Axis, Searchable All Indices */

(() => {
  const INDICATOR_CATALOG = [
    { id: "ema9",       label: "9 EMA",                color: "#f37021" },
    { id: "ema20",      label: "20 EMA",               color: "#0ea5e9" },
    { id: "ema50",      label: "50 EMA",               color: "#0f766e" },
    { id: "vwap",       label: "VWAP",                 color: "#d946ef" },
    { id: "supertrend", label: "Supertrend (10, 3)",   color: "#089981" },
    { id: "bb",         label: "Bollinger Bands (20)", color: "#64748b" },
    { id: "volume",     label: "Volume",               color: "#94a3b8" },
    { id: "rsi14",      label: "RSI (14)",             color: "#6366f1" },
  ];

  const BULL_COLOR = "#089981";
  const BEAR_COLOR = "#f23645";

  const state = {
    index: "Nifty 50",
    symbol: "",
    side: "gainer", // gainer -> CE, loser -> PE
    spot_tf: "5m",
    opt_tf: "5m",
    spot_candle_type: "candles",
    opt_candle_type: "candles",
    spot_indicators: ["ema9", "volume", "rsi14"],
    opt_indicators: ["volume"],
    oi_unit: "lakhs", // "lakhs" (Angel One Qty in L) or "lots" (OI / LotSize)
    reqSeq: 0,
    lastSnapshot: null,
    indicesMeta: [],
    ws: null,
  };

  // Formatters
  const fmtINR = (val) =>
    Number(val || 0).toLocaleString("en-IN", {
      minimumFractionDigits: 2,
      maximumFractionDigits: 2,
    });

  const fmtStrike = (val) => {
    const n = Number(val || 0);
    return Number.isInteger(n)
      ? n.toLocaleString("en-IN")
      : n.toLocaleString("en-IN", { minimumFractionDigits: 1, maximumFractionDigits: 2 });
  };

  const fmtOI = (val, lotSize = 1) => {
    const raw = Number(val || 0);
    if (state.oi_unit === "lots" && lotSize > 1) {
      const lots = Math.round(raw / lotSize);
      if (lots >= 100000) return `${(lots / 100000).toFixed(2)}L lots`;
      return `${lots.toLocaleString("en-IN")} L`;
    }
    return `${(raw / 100000).toFixed(2)}L`;
  };

  const fmtVol = (val) => {
    const n = Number(val || 0);
    if (n >= 100000) return `${(n / 100000).toFixed(2)}L`;
    if (n >= 1000) return `${(n / 1000).toFixed(2)}K`;
    return n.toLocaleString("en-IN");
  };

  const fmtDateShort = (unixSec) => {
    const d = new Date(unixSec * 1000);
    return d.toLocaleDateString("en-GB", {
      timeZone: "Asia/Kolkata",
      day: "2-digit",
      month: "short",
    });
  };

  const fmtDateYearTime = (unixSec, tf) => {
    const d = new Date(unixSec * 1000);
    const dayMon = d.toLocaleDateString("en-GB", {
      timeZone: "Asia/Kolkata",
      day: "2-digit",
      month: "short",
    });
    const yr = d.toLocaleDateString("en-GB", {
      timeZone: "Asia/Kolkata",
      year: "2-digit",
    });
    if (tf === "1D") return `${dayMon} '${yr}`;
    const hm = d.toLocaleTimeString("en-IN", {
      timeZone: "Asia/Kolkata",
      hour: "2-digit",
      minute: "2-digit",
      hour12: false,
    });
    return `${dayMon} '${yr} ${hm}`;
  };

  const fmtTickMark = (unixSec, tickMarkType, tf) => {
    const d = new Date(unixSec * 1000);
    if (tf === "1D") {
      return d.toLocaleDateString("en-GB", {
        timeZone: "Asia/Kolkata",
        day: "2-digit",
        month: "short",
      });
    }
    // TickMarkType: 0=Year, 1=Month, 2=DayOfMonth (show Date at every new day boundary!)
    if (tickMarkType <= 2) {
      return fmtDateShort(unixSec);
    }
    return d.toLocaleTimeString("en-IN", {
      timeZone: "Asia/Kolkata",
      hour: "2-digit",
      minute: "2-digit",
      hour12: false,
    });
  };

  /** Reusable HD Angel One Chart Panel Controller for Spot & ATM Option charts. */
  class ChartPanelController {
    constructor(cfg) {
      this.cfg = cfg;
      this.panelEl = document.getElementById(cfg.panelId);
      this.priceEl = document.getElementById(cfg.priceContainerId);
      this.rsiWrapEl = document.getElementById(cfg.rsiWrapId);
      this.rsiEl = document.getElementById(cfg.rsiContainerId);
      this.rsiBadgeEl = document.getElementById(cfg.rsiBadgeId);
      this.ohlcEl = document.getElementById(cfg.ohlcId);
      this.legendEl = document.getElementById(cfg.legendId);
      this.latestBtn = document.getElementById(cfg.latestBtnId);
      this.expandBtn = document.getElementById(cfg.expandBtnId);
      this.tfSelect = document.getElementById(cfg.tfSelectId);
      this.ctSelect = document.getElementById(cfg.ctSelectId);
      this.indBtn = document.getElementById(cfg.indBtnId);
      this.indMenu = document.getElementById(cfg.indMenuId);
      this.drawBtn = document.getElementById(cfg.drawBtnId);
      this.drawMenu = document.getElementById(cfg.drawMenuId);
      this.drawModePill = document.getElementById(cfg.drawModeId);
      this.drawClearBtn = document.getElementById(cfg.drawClearId);

      this.currentTf = state[cfg.tfKey];
      this.currentCt = state[cfg.ctKey];
      this.expanded = false;
      this.lastKey = "";
      this.mainSeries = null;
      this.syncingRange = false;
      this.syncingCrosshair = false;
      this.lastCommittedTime = 0;
      this.lastBarSig = "";
      this.lastOhlcSig = "";
      this.lastLegSig = "";
      this.lastMarkerSig = "";
      this.orderedTimes = [];

      // Maps for instant running & cursor-hovered OHLC + indicator inspection
      this.candleMap = new Map();
      this.indMaps = {
        ema9: new Map(), ema20: new Map(), ema50: new Map(),
        vwap: new Map(), supertrend: new Map(), rsi14: new Map(),
      };
      this.latestCandle = null;
      this.latestInd = {};
      this.hoveredTime = null;
      this.totalBars = 0;
      this._crosshairRaf = null;
      this._pendingCrosshair = null;
      this._ohlcSlots = null;

      this._initCharts();
      this._initToolbar();
      this._initOhlcSlots();
      this.drawMgr = window.ChartDrawingManager
        ? new window.ChartDrawingManager({
            containerEl: this.priceEl,
            chart: this.priceChart,
            getSeries: () => this.mainSeries,
            getDecimals: () => 2,
            getTotalBars: () => this.totalBars,
            drawBtn: this.drawBtn,
            drawMenu: this.drawMenu,
            modePill: this.drawModePill,
            clearBtn: this.drawClearBtn,
            onBeforeMenuOpen: () => closeAllIndMenus(),
            onSelect: (mgr) => {
              if (spotCtrl?.drawMgr && spotCtrl.drawMgr !== mgr) spotCtrl.drawMgr.clearSelection();
              if (optCtrl?.drawMgr && optCtrl.drawMgr !== mgr) optCtrl.drawMgr.clearSelection();
            },
          })
        : null;
    }

    _initOhlcSlots() {
      this.ohlcEl.innerHTML = `
        <span class="ohlc-tag">--</span>
        <span><span class="ohlc-lbl">O</span><span data-k="o">--</span></span>
        <span><span class="ohlc-lbl">H</span><span data-k="h">--</span></span>
        <span><span class="ohlc-lbl">L</span><span data-k="l">--</span></span>
        <span><span class="ohlc-lbl">C</span><span data-k="c">--</span></span>
        <span data-k="chg">--</span>
      `;
      this._ohlcSlots = {
        tag: this.ohlcEl.querySelector(".ohlc-tag"),
        o: this.ohlcEl.querySelector('[data-k="o"]'),
        h: this.ohlcEl.querySelector('[data-k="h"]'),
        l: this.ohlcEl.querySelector('[data-k="l"]'),
        c: this.ohlcEl.querySelector('[data-k="c"]'),
        chg: this.ohlcEl.querySelector('[data-k="chg"]'),
      };
    }

    _scheduleCrosshair(source, param) {
      if (this.syncingCrosshair) return;
      const hasBar = Boolean(param && param.time && this.candleMap.has(Number(param.time)));
      const nextTime = hasBar ? Number(param.time) : null;
      if (nextTime === this.hoveredTime && this._pendingCrosshair === null) return;
      this._pendingCrosshair = { source, time: nextTime, rawTime: hasBar ? param.time : null };
      if (this._crosshairRaf !== null) return;
      this._crosshairRaf = requestAnimationFrame(() => {
        this._crosshairRaf = null;
        const p = this._pendingCrosshair;
        this._pendingCrosshair = null;
        if (!p || p.time === this.hoveredTime) return;
        this.hoveredTime = p.time;
        this.syncingCrosshair = true;
        try {
          if (p.source === "price" && this._hasInd("rsi14")) {
            if (p.time !== null) {
              const rsiVal = this.indMaps.rsi14.get(p.time);
              this.rsiChart.setCrosshairPosition(rsiVal ?? 50, p.rawTime, this.rsiSeries);
            } else {
              this.rsiChart.clearCrosshairPosition();
            }
          } else if (p.source === "rsi") {
            if (p.time !== null) {
              const bar = this.candleMap.get(p.time);
              if (bar) this.priceChart.setCrosshairPosition(bar.close, p.rawTime, this.mainSeries);
            } else {
              this.priceChart.clearCrosshairPosition();
            }
          }
          this._renderOhlcAndLegend();
        } finally {
          this.syncingCrosshair = false;
        }
      });
    }

    _baseOpts(el, showTimeScale) {
      return {
        autoSize: true,
        layout: {
          background: { color: "#ffffff" },
          textColor: "#1e293b",
          fontSize: 12,
          fontFamily: '"Inter", "Segoe UI", sans-serif',
          attributionLogo: false,
        },
        grid: {
          vertLines: { color: "#eef2f6" },
          horzLines: { color: "#eef2f6" },
        },
        rightPriceScale: {
          borderColor: "#cbd5e1",
          minimumWidth: 66,
        },
        timeScale: {
          borderColor: "#cbd5e1",
          visible: showTimeScale,
          timeVisible: true,
          secondsVisible: false,
          ticksVisible: true,
          barSpacing: 11,
          minBarSpacing: 3.5,
          maxBarSpacing: 32,
          rightOffset: 3,
          tickMarkFormatter: (t, tickMarkType) => fmtTickMark(t, tickMarkType, this.currentTf),
        },
        localization: {
          timeFormatter: (t) => fmtDateYearTime(t, this.currentTf),
        },
        crosshair: {
          mode: LightweightCharts.CrosshairMode.Normal,
          vertLine: {
            color: "#64748b",
            width: 1,
            style: LightweightCharts.LineStyle.Dashed,
            labelBackgroundColor: "#0f172a",
          },
          horzLine: {
            color: "#64748b",
            width: 1,
            style: LightweightCharts.LineStyle.Dashed,
            labelBackgroundColor: "#0f172a",
          },
        },
      };
    }

    _initCharts() {
      const hasRsi = this._hasInd("rsi14");
      this.priceChart = LightweightCharts.createChart(this.priceEl, this._baseOpts(this.priceEl, !hasRsi));
      this._createMainSeries(this.currentCt);

      this.volumeSeries = this.priceChart.addHistogramSeries({
        priceFormat: { type: "volume" },
        priceScaleId: "",
        lastValueVisible: false,
        priceLineVisible: false,
      });
      this.priceChart.priceScale("").applyOptions({ scaleMargins: { top: 0.86, bottom: 0 } });

      this.overlays = {
        ema9:       this.priceChart.addLineSeries({ color: "#f37021", lineWidth: 2, priceLineVisible: false, lastValueVisible: true }),
        ema20:      this.priceChart.addLineSeries({ color: "#0ea5e9", lineWidth: 1.8, priceLineVisible: false, lastValueVisible: true }),
        ema50:      this.priceChart.addLineSeries({ color: "#0f766e", lineWidth: 1.8, priceLineVisible: false, lastValueVisible: true }),
        vwap:       this.priceChart.addLineSeries({ color: "#d946ef", lineWidth: 2, priceLineVisible: false, lastValueVisible: true }),
        supertrend: this.priceChart.addLineSeries({ lineWidth: 2, priceLineVisible: false, lastValueVisible: true }),
        bb_upper:   this.priceChart.addLineSeries({ color: "#64748b", lineWidth: 1, lineStyle: LightweightCharts.LineStyle.Dashed, priceLineVisible: false, lastValueVisible: false }),
        bb_mid:     this.priceChart.addLineSeries({ color: "#94a3b8", lineWidth: 1, priceLineVisible: false, lastValueVisible: false }),
        bb_lower:   this.priceChart.addLineSeries({ color: "#64748b", lineWidth: 1, lineStyle: LightweightCharts.LineStyle.Dashed, priceLineVisible: false, lastValueVisible: false }),
      };

      this.rsiChart = LightweightCharts.createChart(this.rsiEl, {
        ...this._baseOpts(this.rsiEl, true),
        rightPriceScale: {
          borderColor: "#cbd5e1",
          minimumWidth: 68,
          autoScale: true,
          scaleMargins: { top: 0.12, bottom: 0.12 },
        },
      });
      this.rsiSeries = this.rsiChart.addLineSeries({
        color: "#6366f1",
        lineWidth: 2,
        priceLineVisible: false,
        lastValueVisible: true,
        autoscaleInfoProvider: () => ({ priceRange: { minValue: 15, maxValue: 85 } }),
      });
      this.rsiSeries.createPriceLine({ price: 70, color: "#94a3b8", lineWidth: 1, lineStyle: LightweightCharts.LineStyle.Dashed, axisLabelVisible: true });
      this.rsiSeries.createPriceLine({ price: 30, color: "#94a3b8", lineWidth: 1, lineStyle: LightweightCharts.LineStyle.Dashed, axisLabelVisible: true });

      // Sync visible range & track whether user scrolled back into 7-day past history
      this.priceChart.timeScale().subscribeVisibleLogicalRangeChange((range) => {
        if (!range) return;
        const scrolledBack = this.totalBars > 0 && range.to < this.totalBars - 6;
        this.latestBtn.classList.toggle("hidden", !scrolledBack);
        if (this.syncingRange || !this._hasInd("rsi14")) return;
        this.syncingRange = true;
        this.rsiChart.timeScale().setVisibleLogicalRange(range);
        this.syncingRange = false;
      });
      this.rsiChart.timeScale().subscribeVisibleLogicalRangeChange((range) => {
        if (this.syncingRange || !range || !this._hasInd("rsi14")) return;
        this.syncingRange = true;
        this.priceChart.timeScale().setVisibleLogicalRange(range);
        this.syncingRange = false;
      });

      // Coalesced RAF crosshair inspection across Spot & RSI (zero lag on per-pixel mouse moves)
      this.priceChart.subscribeCrosshairMove((param) => this._scheduleCrosshair("price", param));
      this.rsiChart.subscribeCrosshairMove((param) => this._scheduleCrosshair("rsi", param));

      this.latestBtn.addEventListener("click", () => {
        this._jumpToLatest();
      });

      this._syncRsiPaneVisibility();
    }

    _syncChartFontSize() {
      const onlyCharts = document.body.classList.contains("charts-only-mode");
      const fontSize = this.expanded ? 14 : (onlyCharts ? 13 : 12);
      if (this.priceChart) this.priceChart.applyOptions({ layout: { fontSize } });
      if (this.rsiChart) this.rsiChart.applyOptions({ layout: { fontSize } });
    }

    setExpanded(flag) {
      this.expanded = Boolean(flag);
      if (this.panelEl) {
        this.panelEl.classList.toggle("hd-expanded", this.expanded);
      }
      if (this.expandBtn) {
        this.expandBtn.classList.toggle("active", this.expanded);
        this.expandBtn.innerHTML = this.expanded ? "&#x2715; Exit HD" : "&#x26F6; HD";
      }
      this._syncChartFontSize();
      setTimeout(() => {
        this._jumpToLatest();
        if (this.drawMgr) this.drawMgr.redraw();
      }, 70);
    }

    _jumpToLatest() {
      if (this.totalBars <= 0) return;
      const onlyCharts = document.body.classList.contains("charts-only-mode");
      const visibleBars = this.expanded ? 68 : (onlyCharts ? 56 : 38);
      const from = Math.max(0, this.totalBars - visibleBars);
      const to = this.totalBars + 3;
      const range = { from, to };
      this.priceChart.timeScale().setVisibleLogicalRange(range);
      if (this._hasInd("rsi14")) {
        this.rsiChart.timeScale().setVisibleLogicalRange(range);
      }
      this.latestBtn.classList.add("hidden");
    }

    _createMainSeries(ct) {
      if (this.mainSeries) {
        this.priceChart.removeSeries(this.mainSeries);
      }
      if (ct === "hollow") {
        this.mainSeries = this.priceChart.addCandlestickSeries({
          upColor: "transparent",
          downColor: BEAR_COLOR,
          borderVisible: true,
          borderUpColor: "#067d69",
          borderDownColor: "#d32030",
          wickVisible: true,
          wickUpColor: "#067d69",
          wickDownColor: "#d32030",
          priceLineVisible: true,
          priceLineWidth: 1,
          priceLineStyle: LightweightCharts.LineStyle.Dotted,
        });
      } else if (ct === "bars") {
        this.mainSeries = this.priceChart.addBarSeries({
          upColor: BULL_COLOR,
          downColor: BEAR_COLOR,
          thinBars: false,
        });
      } else if (ct === "line") {
        this.mainSeries = this.priceChart.addLineSeries({
          color: "#1d6ce0",
          lineWidth: 2,
        });
      } else if (ct === "area") {
        this.mainSeries = this.priceChart.addAreaSeries({
          lineColor: "#1d6ce0",
          topColor: "rgba(29, 108, 224, 0.24)",
          bottomColor: "rgba(29, 108, 224, 0.02)",
          lineWidth: 2,
        });
      } else {
        this.mainSeries = this.priceChart.addCandlestickSeries({
          upColor: BULL_COLOR,
          downColor: BEAR_COLOR,
          borderVisible: true,
          borderUpColor: "#067d69",
          borderDownColor: "#d32030",
          wickVisible: true,
          wickUpColor: "#067d69",
          wickDownColor: "#d32030",
          priceLineVisible: true,
          priceLineWidth: 1,
          priceLineStyle: LightweightCharts.LineStyle.Dotted,
        });
      }
      this.currentCt = ct;
      this.lastMarkerSig = "";
      this._applyPriceScaleMargins();
    }

    _applyPriceScaleMargins() {
      const hasVol = this._hasInd("volume");
      this.priceChart.priceScale("right").applyOptions({
        minimumWidth: 66,
        scaleMargins: { top: 0.05, bottom: hasVol ? 0.16 : 0.05 },
      });
    }

    _hasInd(id) {
      return state[this.cfg.indKey].includes(id);
    }

    _syncRsiPaneVisibility() {
      const showRsi = this._hasInd("rsi14");
      this.rsiWrapEl.classList.toggle("hidden", !showRsi);
      this.priceChart.applyOptions({
        timeScale: { visible: !showRsi },
      });
      requestAnimationFrame(() => this.resize());
    }

    _initToolbar() {
      this.tfSelect.value = state[this.cfg.tfKey];
      this.ctSelect.value = state[this.cfg.ctKey];

      this.tfSelect.addEventListener("change", () => {
        state[this.cfg.tfKey] = this.tfSelect.value;
        this.currentTf = this.tfSelect.value;
        this.lastKey = "";
        pushSelection(true);
      });

      this.ctSelect.addEventListener("change", () => {
        state[this.cfg.ctKey] = this.ctSelect.value;
        this.lastKey = "";
        pushSelection(true);
      });

      this.indMenu.innerHTML = `<div class="ind-menu-title">Angel One Indicators</div>`;
      INDICATOR_CATALOG.forEach((ind) => {
        const lbl = document.createElement("label");
        lbl.className = "ind-option";
        const checked = this._hasInd(ind.id) ? "checked" : "";
        lbl.innerHTML = `
          <span class="ind-option-left">
            <input type="checkbox" value="${ind.id}" ${checked} />
            <span class="swatch" style="background:${ind.color}"></span>
            <span>${ind.label}</span>
          </span>
        `;
        lbl.querySelector("input").addEventListener("change", (ev) => {
          const list = state[this.cfg.indKey];
          if (ev.target.checked) {
            if (!list.includes(ind.id)) list.push(ind.id);
          } else {
            state[this.cfg.indKey] = list.filter((x) => x !== ind.id);
          }
          this._syncRsiPaneVisibility();
          this._applyPriceScaleMargins();
          this.lastKey = "";
          pushSelection(true);
        });
        this.indMenu.appendChild(lbl);
      });

      this.indBtn.addEventListener("click", (e) => {
        e.stopPropagation();
        const isHidden = this.indMenu.classList.contains("hidden");
        closeAllIndMenus();
        if (isHidden) {
          this.indMenu.classList.remove("hidden");
          this.indBtn.classList.add("open");
        }
      });
      this.indMenu.addEventListener("click", (e) => e.stopPropagation());

      if (this.expandBtn) {
        this.expandBtn.addEventListener("click", () => {
          const nextState = !this.expanded;
          if (nextState) {
            [spotCtrl, optCtrl].forEach((c) => {
              if (c !== this && c.expanded) c.setExpanded(false);
            });
          }
          this.setExpanded(nextState);
        });
      }
    }

    _formatPrimaryData(candles) {
      if (this.currentCt === "line" || this.currentCt === "area") {
        return candles.map((c) => ({ time: c.time, value: c.close }));
      }
      return candles;
    }

    _renderOhlcAndLegend() {
      const isCursor = this.hoveredTime !== null && this.candleMap.has(this.hoveredTime);
      const bar = isCursor ? this.candleMap.get(this.hoveredTime) : this.latestCandle;

      if (bar && this._ohlcSlots) {
        const tagText = isCursor ? fmtDateYearTime(bar.time, this.currentTf) : "RUNNING";
        const ohlcSig = `${tagText}|${bar.open}|${bar.high}|${bar.low}|${bar.close}`;
        if (this.lastOhlcSig !== ohlcSig) {
          this.lastOhlcSig = ohlcSig;
          const diff = Number(bar.close) - Number(bar.open);
          const pct = bar.open ? (diff / Number(bar.open)) * 100 : 0;
          const up = diff >= 0;
          const valCls = up ? "ohlc-val-up" : "ohlc-val-dn";
          const sign = up ? "+" : "";
          const s = this._ohlcSlots;
          s.tag.className = isCursor ? "ohlc-tag cursor-tag" : "ohlc-tag";
          s.tag.textContent = tagText;
          s.o.className = valCls;
          s.o.textContent = fmtINR(bar.open);
          s.h.className = valCls;
          s.h.textContent = fmtINR(bar.high);
          s.l.className = valCls;
          s.l.textContent = fmtINR(bar.low);
          s.c.className = valCls;
          s.c.textContent = fmtINR(bar.close);
          s.chg.className = valCls;
          s.chg.textContent = `${sign}${fmtINR(diff)} (${sign}${pct.toFixed(2)}%)`;
        }
      }

      const t = isCursor ? this.hoveredTime : (this.latestCandle ? this.latestCandle.time : null);
      const getIndVal = (id) => {
        if (isCursor && t != null && this.indMaps[id]?.has(t)) {
          return this.indMaps[id].get(t);
        }
        return this.latestInd[id];
      };

      const items = [];
      if (this._hasInd("ema9")) {
        const v = getIndVal("ema9");
        if (v != null) items.push(`<span class="leg-item"><span class="swatch" style="background:#f37021"></span>9 EMA: <strong>${fmtINR(v)}</strong></span>`);
      }
      if (this._hasInd("ema20")) {
        const v = getIndVal("ema20");
        if (v != null) items.push(`<span class="leg-item"><span class="swatch" style="background:#0ea5e9"></span>20 EMA: <strong>${fmtINR(v)}</strong></span>`);
      }
      if (this._hasInd("ema50")) {
        const v = getIndVal("ema50");
        if (v != null) items.push(`<span class="leg-item"><span class="swatch" style="background:#0f766e"></span>50 EMA: <strong>${fmtINR(v)}</strong></span>`);
      }
      if (this._hasInd("vwap")) {
        const v = getIndVal("vwap");
        if (v != null) items.push(`<span class="leg-item"><span class="swatch" style="background:#d946ef"></span>VWAP: <strong>${fmtINR(v)}</strong></span>`);
      }
      if (this._hasInd("supertrend")) {
        const v = getIndVal("supertrend");
        if (v != null) {
          const stVal = typeof v === "object" ? v.value : v;
          const stCol = typeof v === "object" ? v.color : (this.latestInd.supertrend_dir === 1 ? BULL_COLOR : BEAR_COLOR);
          items.push(`<span class="leg-item"><span class="swatch" style="background:${stCol}"></span>ST(10,3): <strong>${fmtINR(stVal)}</strong></span>`);
        }
      }
      if (this._hasInd("bb")) {
        items.push(`<span class="leg-item"><span class="swatch" style="background:#64748b"></span>BB(20,2)</span>`);
      }
      if (this._hasInd("volume")) {
        const v = bar ? bar.volume : this.latestInd.volume;
        items.push(`<span class="leg-item">Vol: <strong>${fmtVol(v || 0)}</strong></span>`);
      }
      if (this._hasInd("rsi14")) {
        const v = getIndVal("rsi14");
        const rsiTxt = v != null ? Number(v).toFixed(1) : "--";
        items.push(`<span class="leg-item"><span class="swatch" style="background:#6366f1"></span>RSI(14): <strong>${rsiTxt}</strong></span>`);
        if (this.rsiBadgeEl.textContent !== `RSI(14): ${rsiTxt}`) {
          this.rsiBadgeEl.textContent = `RSI(14): ${rsiTxt}`;
        }
      }
      const legHtml = items.join(`<span class="leg-sep">&bull;</span>`);
      if (this.lastLegSig !== legHtml) {
        this.lastLegSig = legHtml;
        this.legendEl.innerHTML = legHtml;
      }
    }

    _jumpToTime(targetUnixSec) {
      if (!targetUnixSec || this.orderedTimes.length === 0) return;
      const idx = this.orderedTimes.findIndex((t) => Number(t) === Number(targetUnixSec));
      if (idx < 0) return;
      const from = Math.max(0, idx - 12);
      const to = Math.min(this.totalBars + 3, from + (this.expanded ? 68 : 38));
      const range = { from, to };
      this.priceChart.timeScale().setVisibleLogicalRange(range);
      if (this._hasInd("rsi14")) {
        this.rsiChart.timeScale().setVisibleLogicalRange(range);
      }
    }

    _applyStrategyMarker(strategy) {
      if (!this.mainSeries || typeof this.mainSeries.setMarkers !== "function") return;
      const sig = strategy && strategy.matched && strategy.first_time
        ? `1|${strategy.first_time}|${strategy.side}`
        : "0";
      if (this.lastMarkerSig === sig) return;
      this.lastMarkerSig = sig;
      if (strategy && strategy.matched && strategy.first_time) {
        this.mainSeries.setMarkers([
          {
            time: Number(strategy.first_time),
            position: strategy.side === "loser" ? "aboveBar" : "belowBar",
            color: "#d97706",
            shape: strategy.side === "loser" ? "arrowDown" : "arrowUp",
            text: "★ 9:15",
            size: 2,
          },
        ]);
      } else {
        this.mainSeries.setMarkers([]);
      }
    }

    _indexSeriesData(candles, chartPayload, reset) {
      if (reset) {
        this.candleMap.clear();
        this.orderedTimes = [];
        Object.values(this.indMaps).forEach((m) => m.clear());
      }
      candles.forEach((c) => {
        const t = Number(c.time);
        if (!this.candleMap.has(t)) this.orderedTimes.push(t);
        this.candleMap.set(t, c);
      });
      if (candles.length > 0) {
        this.latestCandle = candles[candles.length - 1];
      }
      ["ema9", "ema20", "ema50", "vwap", "rsi14"].forEach((k) => {
        (chartPayload[k] || []).forEach((pt) => {
          if (pt && pt.value !== undefined) this.indMaps[k].set(Number(pt.time), pt.value);
        });
      });
      (chartPayload.supertrend || []).forEach((pt) => {
        if (pt && pt.value !== undefined) this.indMaps.supertrend.set(Number(pt.time), pt);
      });
      this.latestInd = chartPayload.latest || {};
    }

    render(symbolTag, tf, ct, chartPayload, strategy = null) {
      if (!chartPayload || !chartPayload.candles || chartPayload.candles.length === 0) return;
      this.currentTf = tf;

      const key = `${symbolTag}|${tf}|${ct}|${state[this.cfg.indKey].join(",")}`;
      const candles = chartPayload.candles;
      const lastC = candles[candles.length - 1];
      const barSig = `${candles.length}|${lastC.time}|${lastC.open}|${lastC.high}|${lastC.low}|${lastC.close}|${lastC.volume}`;

      // Safety fallback: if server sent a delta before full history was set on this chart, keep old series and fetch full payload
      if (chartPayload.is_delta && this.lastKey !== key) {
        pushSelection(true);
        return;
      }

      if (!chartPayload.is_delta || this.lastKey !== key) {
        if (this.currentCt !== ct || !this.mainSeries) {
          this._createMainSeries(ct);
        }
        const primary = this._formatPrimaryData(candles);
        const showVol = this._hasInd("volume");
        const showRsi = this._hasInd("rsi14");
        this._indexSeriesData(candles, chartPayload, true);
        this.totalBars = primary.length;
        this.lastCommittedTime = Number(lastC.time);
        this.lastBarSig = barSig;
        this.lastOhlcSig = "";
        this.lastLegSig = "";

        this.mainSeries.setData(primary);
        this.volumeSeries.applyOptions({ visible: showVol });
        this.volumeSeries.setData(showVol ? (chartPayload.volume || []) : []);

        const overlayMap = {
          ema9: ["ema9", chartPayload.ema9],
          ema20: ["ema20", chartPayload.ema20],
          ema50: ["ema50", chartPayload.ema50],
          vwap: ["vwap", chartPayload.vwap],
          supertrend: ["supertrend", chartPayload.supertrend],
          bb_upper: ["bb", chartPayload.bb_upper],
          bb_mid: ["bb", chartPayload.bb_mid],
          bb_lower: ["bb", chartPayload.bb_lower],
        };
        Object.entries(overlayMap).forEach(([seriesKey, [indId, data]]) => {
          const active = this._hasInd(indId) && data && data.length > 0;
          this.overlays[seriesKey].applyOptions({ visible: active });
          this.overlays[seriesKey].setData(active ? data : []);
        });

        if (showRsi && chartPayload.rsi14) {
          this.rsiSeries.setData(chartPayload.rsi14);
        }
        // Show crisp ~38 latest bars (HD view) while allowing 7-day scroll left
        this._jumpToLatest();
        this.lastKey = key;
        this.lastMarkerSig = "";
      } else if (this.lastBarSig !== barSig) {
        const primary = this._formatPrimaryData(candles);
        const showVol = this._hasInd("volume");
        const showRsi = this._hasInd("rsi14");
        const minUpdateTime = this.lastCommittedTime;
        this._indexSeriesData(candles, chartPayload, false);
        this.totalBars = this.candleMap.size;
        this.lastBarSig = barSig;

        primary
          .filter((p) => Number(p.time) >= minUpdateTime)
          .forEach((p) => this.mainSeries.update(p));

        if (showVol && chartPayload.volume?.length) {
          chartPayload.volume
            .filter((v) => Number(v.time) >= minUpdateTime)
            .forEach((v) => this.volumeSeries.update(v));
        }
        const updateLine = (seriesKey, data) => {
          if (!data || data.length === 0) return;
          data.forEach((pt) => {
            if (pt && pt.value !== undefined && Number(pt.time) >= minUpdateTime) {
              this.overlays[seriesKey].update(pt);
            }
          });
        };
        if (this._hasInd("ema9")) updateLine("ema9", chartPayload.ema9);
        if (this._hasInd("ema20")) updateLine("ema20", chartPayload.ema20);
        if (this._hasInd("ema50")) updateLine("ema50", chartPayload.ema50);
        if (this._hasInd("vwap")) updateLine("vwap", chartPayload.vwap);
        if (this._hasInd("supertrend")) updateLine("supertrend", chartPayload.supertrend);
        if (this._hasInd("bb")) {
          updateLine("bb_upper", chartPayload.bb_upper);
          updateLine("bb_mid", chartPayload.bb_mid);
          updateLine("bb_lower", chartPayload.bb_lower);
        }
        if (showRsi && chartPayload.rsi14?.length) {
          chartPayload.rsi14.forEach((r) => {
            if (r && r.value !== undefined && Number(r.time) >= minUpdateTime) {
              this.rsiSeries.update(r);
            }
          });
        }
        this.lastCommittedTime = Number(candles[candles.length - 1].time);
      }

      this._applyStrategyMarker(strategy);
      this._renderOhlcAndLegend();
      if (this.drawMgr) {
        this.drawMgr.setChartKey(`${symbolTag}|${tf}`);
        this.drawMgr.redraw();
      }
    }

    resize() {
      // Lightweight Charts autoSize handles DPR-sharp canvas resizing automatically.
    }
  }

  const spotCtrl = new ChartPanelController({
    panelId: "spot-panel",
    priceContainerId: "spot-chart",
    rsiWrapId: "spot-rsi-wrap",
    rsiContainerId: "spot-rsi-chart",
    rsiBadgeId: "spot-rsi-badge",
    ohlcId: "spot-ohlc",
    legendId: "spot-legend",
    latestBtnId: "spot-latest-btn",
    expandBtnId: "spot-expand-btn",
    tfSelectId: "spot-tf",
    ctSelectId: "spot-ct",
    indBtnId: "spot-ind-btn",
    indMenuId: "spot-ind-menu",
    drawBtnId: "spot-draw-btn",
    drawMenuId: "spot-draw-menu",
    drawModeId: "spot-draw-mode",
    drawClearId: "spot-draw-clear",
    tfKey: "spot_tf",
    ctKey: "spot_candle_type",
    indKey: "spot_indicators",
  });

  const spotStratBadgeEl = document.getElementById("spot-strategy-badge");
  if (spotStratBadgeEl) {
    spotStratBadgeEl.addEventListener("click", () => {
      const t = spotStratBadgeEl.dataset.firstTime;
      if (t) spotCtrl._jumpToTime(Number(t));
    });
  }

  const optCtrl = new ChartPanelController({
    panelId: "opt-panel",
    priceContainerId: "atm-option-chart",
    rsiWrapId: "opt-rsi-wrap",
    rsiContainerId: "opt-rsi-chart",
    rsiBadgeId: "opt-rsi-badge",
    ohlcId: "opt-ohlc",
    legendId: "opt-legend",
    latestBtnId: "opt-latest-btn",
    expandBtnId: "opt-expand-btn",
    tfSelectId: "opt-tf",
    ctSelectId: "opt-ct",
    indBtnId: "opt-ind-btn",
    indMenuId: "opt-ind-menu",
    drawBtnId: "opt-draw-btn",
    drawMenuId: "opt-draw-menu",
    drawModeId: "opt-draw-mode",
    drawClearId: "opt-draw-clear",
    tfKey: "opt_tf",
    ctKey: "opt_candle_type",
    indKey: "opt_indicators",
  });

  const onlyChartsChk = document.getElementById("chk-only-charts");
  const onlyChartsPill = document.getElementById("only-charts-pill");
  function setChartsOnlyMode(enabled) {
    const flag = Boolean(enabled);
    if (flag) {
      if (spotCtrl.expanded) spotCtrl.setExpanded(false);
      if (optCtrl.expanded) optCtrl.setExpanded(false);
    }
    document.body.classList.toggle("charts-only-mode", flag);
    if (onlyChartsChk) onlyChartsChk.checked = flag;
    if (onlyChartsPill) onlyChartsPill.classList.toggle("checked", flag);
    spotCtrl._syncChartFontSize();
    optCtrl._syncChartFontSize();
    setTimeout(() => {
      spotCtrl._jumpToLatest();
      optCtrl._jumpToLatest();
      if (spotCtrl.drawMgr) spotCtrl.drawMgr.redraw();
      if (optCtrl.drawMgr) optCtrl.drawMgr.redraw();
    }, 80);
  }
  if (onlyChartsChk) {
    onlyChartsChk.addEventListener("change", () => setChartsOnlyMode(onlyChartsChk.checked));
  }

  function closeAllIndMenus() {
    document.querySelectorAll(".ind-menu").forEach((m) => m.classList.add("hidden"));
    document.querySelectorAll(".tv-btn:not(.tv-btn-hd)").forEach((b) => b.classList.remove("open"));
  }
  document.addEventListener("click", closeAllIndMenus);
  document.addEventListener("keydown", (e) => {
    const handledSpot = spotCtrl.drawMgr ? spotCtrl.drawMgr.handleKeyDown(e) : false;
    const handledOpt = optCtrl.drawMgr ? optCtrl.drawMgr.handleKeyDown(e) : false;
    if (handledSpot || handledOpt) return;
    if (e.key === "Escape") {
      if (spotCtrl.expanded) spotCtrl.setExpanded(false);
      if (optCtrl.expanded) optCtrl.setExpanded(false);
      if (document.body.classList.contains("charts-only-mode")) setChartsOnlyMode(false);
    }
  });

  function pushSelection(forceFull = false) {
    if (state.ws && state.ws.readyState === WebSocket.OPEN) {
      const seq = ++state.reqSeq;
      try {
        state.ws.send(
          JSON.stringify({
            index: state.index,
            symbol: state.symbol,
            side: state.side,
            spot_tf: state.spot_tf,
            opt_tf: state.opt_tf,
            spot_candle_type: state.spot_candle_type,
            opt_candle_type: state.opt_candle_type,
            spot_indicators: state.spot_indicators,
            opt_indicators: state.opt_indicators,
            force_full: forceFull,
            req_seq: seq,
          })
        );
      } catch {
        // Ignore transient send during reconnect
      }
    }
  }

  // Persistent Top-10 row slots for flicker-free Hover-to-Open
  const listEl = document.getElementById("stock-list");
  let hoverTimer = null;

  function ensureStockSlots(count) {
    while (listEl.children.length < count) {
      const rowEl = document.createElement("div");
      rowEl.className = "stock-row";
      rowEl.innerHTML = `
        <span class="stock-rank"></span>
        <span class="stock-sym-wrap"><span class="stock-sym"></span><span class="stock-star hidden" title="★ 9:15 EMA+Vol Strategy Match">&#9733;</span></span>
        <span class="stock-ltp"></span>
        <span class="stock-chg"></span>
        <span class="stock-pct"></span>
      `;
      rowEl.addEventListener("mouseenter", () => {
        const sym = rowEl.dataset.symbol;
        if (!sym || sym === state.symbol) return;
        clearTimeout(hoverTimer);
        hoverTimer = setTimeout(() => {
          state.symbol = sym;
          pushSelection();
        }, 130);
      });
      rowEl.addEventListener("mouseleave", () => {
        clearTimeout(hoverTimer);
      });
      rowEl.addEventListener("click", () => {
        const sym = rowEl.dataset.symbol;
        if (!sym) return;
        clearTimeout(hoverTimer);
        state.symbol = sym;
        pushSelection();
      });
      listEl.appendChild(rowEl);
    }
    while (listEl.children.length > count) {
      listEl.removeChild(listEl.lastElementChild);
    }
  }

  listEl.addEventListener("keydown", (e) => {
    if (e.key !== "ArrowDown" && e.key !== "ArrowUp") return;
    e.preventDefault();
    const items = Array.from(listEl.children);
    const curIdx = items.findIndex((el) => el.dataset.symbol === state.symbol);
    const nextIdx = e.key === "ArrowDown"
      ? Math.min(items.length - 1, curIdx + 1)
      : Math.max(0, curIdx - 1);
    const nextSym = items[nextIdx]?.dataset.symbol;
    if (nextSym) {
      state.symbol = nextSym;
      pushSelection();
    }
  });

  /** Render 4-column Option Chain (Type, Strike, LTP, OI) in-place with diff check for zero lag. */
  function renderSimpleOptionChain(oc, defaultSymbol, subtitleId, tbodyId, sumId) {
    if (!oc) return;
    const lotSize = Number(oc.lot_size || 1);
    const expStr = oc.expiry && oc.expiry !== "--" ? ` • Exp ${oc.expiry}` : "";
    const lotStr = lotSize > 1 ? ` • Lot ${lotSize.toLocaleString("en-IN")}` : "";
    const subtitleTxt = `${oc.symbol || defaultSymbol}${expStr} • ATM ₹${fmtStrike(oc.atm_strike)}${lotStr}`;
    const callP = fmtINR(oc.call_otm3_price_sum || 0);
    const putP = fmtINR(oc.put_otm3_price_sum || 0);
    const sumTxt = `3 OTM Price Sum: Call ₹${callP} | Put ₹${putP}  •  OI Sum: Call ${fmtOI(oc.call_otm3_oi_sum, lotSize)} | Put ${fmtOI(oc.put_otm3_oi_sum, lotSize)}`;
    const ocRows = oc.rows || [];
    const ocSig = `${subtitleTxt}|${sumTxt}|${ocRows.map((r) => `${r.type}:${r.strike}:${r.ltp}:${r.oi}`).join(",")}`;

    const tbody = document.getElementById(tbodyId);
    if (tbody.dataset.ocSig === ocSig) return;
    tbody.dataset.ocSig = ocSig;

    const subEl = document.getElementById(subtitleId);
    if (subEl.textContent !== subtitleTxt) subEl.textContent = subtitleTxt;

    if (tbody.children.length !== ocRows.length) {
      tbody.innerHTML = "";
      ocRows.forEach(() => {
        const tr = document.createElement("tr");
        tr.innerHTML = `<td></td><td class="text-right"></td><td class="text-right"></td><td class="text-right"></td>`;
        tbody.appendChild(tr);
      });
    }
    ocRows.forEach((r, idx) => {
      const tr = tbody.children[idx];
      const cls = r.kind === "CE" ? "row-ce-otm" : r.kind === "PE" ? "row-pe-otm" : "row-atm";
      if (tr.className !== cls) tr.className = cls;
      const cells = tr.children;
      cells[0].textContent = r.type;
      cells[1].textContent = fmtStrike(r.strike);
      cells[2].textContent = fmtINR(r.ltp);
      cells[3].textContent = fmtOI(r.oi, lotSize);
    });
    const sumEl = document.getElementById(sumId);
    if (sumEl.textContent !== sumTxt) sumEl.textContent = sumTxt;
  }

  function renderSnapshot(snap) {
    if (!snap) return;
    state.lastSnapshot = snap;

    const badge = document.getElementById("live-badge");
    const modeText = document.getElementById("mode-text");
    const isStale = Boolean(snap.stale_ws);
    badge.classList.toggle("disconnected", isStale);
    const tsSec = snap.timestamp ? new Date(Number(snap.timestamp) * 1000) : new Date();
    const istClock = tsSec.toLocaleTimeString("en-IN", {
      timeZone: "Asia/Kolkata",
      hour12: false,
      hour: "2-digit",
      minute: "2-digit",
      second: "2-digit",
    });
    modeText.textContent = isStale
      ? `${snap.status_message || "RECONNECTING..."} • ${istClock}`
      : `${snap.mode_label || "LIVE 1s"} • ${istClock} IST`;

    // 1. Header Indices
    (snap.indices_header || []).forEach((item, idx) => {
      const el = document.getElementById(`hdr-${idx}`);
      if (!el) return;
      const sign = item.change >= 0 ? "+" : "";
      const cls = item.change >= 0 ? "pos" : "neg";
      el.querySelector(".idx-name").textContent = item.symbol;
      el.querySelector(".idx-ltp").textContent = fmtINR(item.ltp);
      const chgEl = el.querySelector(".idx-chg");
      chgEl.className = `idx-chg ${cls}`;
      chgEl.textContent = `${sign}${fmtINR(item.change)} (${sign}${Number(item.pct).toFixed(2)}%)`;
    });

    // 2. Searchable All-Indices Bar
    if (snap.available_indices_meta && snap.available_indices_meta.length > 0 && state.indicesMeta.length === 0) {
      state.indicesMeta = snap.available_indices_meta;
      renderIndexDropdown(idxSearchInput.value);
    } else if (snap.available_indices && state.indicesMeta.length === 0) {
      state.indicesMeta = snap.available_indices.map((name) => ({ name, category: "Index", count: "" }));
      renderIndexDropdown(idxSearchInput.value);
    }
    const activeMeta = state.indicesMeta.find((x) => x.name === snap.selected_index);
    document.getElementById("active-index-name").textContent = snap.selected_index || state.index;
    document.getElementById("active-index-count").textContent = activeMeta && activeMeta.count ? `(${activeMeta.count} stocks)` : "";

    // 3. Left Sidebar Top 10
    document.getElementById("tab-gainer").classList.toggle("active", state.side === "gainer");
    document.getElementById("tab-loser").classList.toggle("active", state.side === "loser");
    document.getElementById("col-pct-label").textContent = state.side === "loser" ? "% loss" : "% gain";

    const rows = (state.side === "loser" ? snap.losers : snap.gainers) || [];
    ensureStockSlots(rows.length);
    rows.forEach((r, idx) => {
      const rowEl = listEl.children[idx];
      const isSelected = r.symbol === snap.selected_symbol;
      const isStar = Boolean(r.star);
      const rowSig = `${r.rank}|${r.symbol}|${r.ltp}|${r.change}|${r.pct}|${isSelected}|${state.side}|${isStar ? 1 : 0}`;
      if (rowEl.dataset.rowSig === rowSig) return;
      rowEl.dataset.rowSig = rowSig;
      rowEl.dataset.symbol = r.symbol;
      rowEl.className = "stock-row";
      if (isSelected) {
        rowEl.classList.add(state.side === "loser" ? "selected-loser" : "selected-gainer");
      }
      const chgVal = Number(r.change || 0);
      const cls = chgVal >= 0 ? "pos" : "neg";
      const sign = chgVal >= 0 ? "+" : "-";
      const absChg = fmtINR(Math.abs(chgVal));
      rowEl.querySelector(".stock-rank").textContent = r.rank;
      rowEl.querySelector(".stock-sym").textContent = r.symbol;
      const starEl = rowEl.querySelector(".stock-star");
      if (starEl) starEl.classList.toggle("hidden", !isStar);
      if (r.strategy && r.strategy.first_date) {
        const st = r.strategy;
        rowEl.title = `${isStar ? "★ MATCHED" : "No match"} • ${st.first_date}: Low ₹${fmtINR(st.first_low)} / High ₹${fmtINR(st.first_high)} vs 9EMA ₹${fmtINR(st.first_ema9)} | Vol ${fmtVol(st.first_volume)} vs PrevMax ${fmtVol(st.prev_day_max_volume)}`;
      } else {
        rowEl.title = "";
      }
      rowEl.querySelector(".stock-ltp").textContent = fmtINR(r.ltp);
      const chgEl = rowEl.querySelector(".stock-chg");
      chgEl.className = `stock-chg ${cls}`;
      chgEl.textContent = `${sign}₹${absChg}`;
      const pctEl = rowEl.querySelector(".stock-pct");
      pctEl.className = `stock-pct ${cls}`;
      pctEl.textContent = `${r.pct >= 0 ? "+" : ""}${Number(r.pct).toFixed(2)}%`;
    });

    // 4. Left Big Chart: Stock Spot Price (+ 9:15 EMA+Vol Strategy Badge & Marker)
    const sp = snap.stock_spot;
    if (sp && sp.chart) {
      const sign = sp.pct >= 0 ? "+" : "";
      const cls = sp.pct >= 0 ? "pos" : "neg";
      document.getElementById("spot-subtitle").innerHTML =
        `${sp.symbol} Spot &#8377;${fmtINR(sp.ltp)} <span class="${cls}">${sign}${Number(sp.pct).toFixed(2)}%</span> (${sp.timeframe})`;
      spotCtrl.render(`${snap.mode}|${sp.symbol}`, sp.timeframe, sp.candle_type, sp.chart, sp.strategy || null);

      const sBadge = document.getElementById("spot-strategy-badge");
      const st = sp.strategy;
      if (sBadge && st && st.first_date) {
        sBadge.classList.remove("hidden");
        const matched = Boolean(st.matched);
        sBadge.className = `strategy-pill ${matched ? "matched" : "unmatched"}`;
        const priceMetric = st.side === "loser"
          ? `H:${fmtINR(st.first_high)}/EMA:${fmtINR(st.first_ema9)}`
          : `L:${fmtINR(st.first_low)}/EMA:${fmtINR(st.first_ema9)}`;
        sBadge.textContent = matched
          ? `★ 9:15 MATCH • ${priceMetric} • Vol ${fmtVol(st.first_volume)} > ${fmtVol(st.prev_day_max_volume)}`
          : `9:15 EMA+Vol: No • ${priceMetric} • Vol ${fmtVol(st.first_volume)}/${fmtVol(st.prev_day_max_volume)}`;
        sBadge.dataset.firstTime = matched && st.first_time ? String(st.first_time) : "";
        sBadge.title = matched ? "Click to jump to the 09:15 entry candle on chart" : `${st.first_date} check against ${st.prev_day_date} Max Vol`;
      } else if (sBadge) {
        sBadge.classList.add("hidden");
      }
    }

    // 5. Right Big Chart: Dynamic ATM Call / Put
    const opt = snap.stock_atm_option;
    if (opt && opt.chart) {
      const isPut = opt.option_type === "PE";
      document.getElementById("atm-opt-title").textContent = isPut
        ? `Stock ATM Put (PE)`
        : `Stock ATM Call (CE)`;
      document.getElementById("pill-rule-ce").className = `rule-pill ${!isPut ? "active-ce" : ""}`;
      document.getElementById("pill-rule-pe").className = `rule-pill ${isPut ? "active-pe" : ""}`;

      const sign = opt.pct >= 0 ? "+" : "";
      const cls = opt.pct >= 0 ? "pos" : "neg";
      document.getElementById("atm-opt-subtitle").innerHTML =
        `${opt.contract_name} &#8377;${fmtINR(opt.ltp)} <span class="${cls}">(${sign}${Number(opt.pct).toFixed(2)}%)</span> (${opt.timeframe})`;
      optCtrl.render(`${snap.mode}|${opt.symbol}_${opt.option_type}`, opt.timeframe, opt.candle_type, opt.chart);
    }

    // 6. Bottom-Left: Stock Option Chain & Bottom-Right: Nifty Option Chain (identical 4-col format)
    renderSimpleOptionChain(snap.stock_option_chain, "--", "stock-oc-subtitle", "stock-oc-body", "stock-oc-sum");
    renderSimpleOptionChain(snap.nifty_option_chain, "NIFTY", "nifty-oc-subtitle", "nifty-oc-body", "nifty-oc-sum");
  }

  // Sync OI Unit Toggle (Lakhs vs Lots) across both Option Chain cards
  document.querySelectorAll(".oi-unit-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.oi_unit = btn.dataset.unit === "lots" ? "lots" : "lakhs";
      document.querySelectorAll(".oi-unit-btn").forEach((b) => {
        b.classList.toggle("active", b.dataset.unit === state.oi_unit);
      });
      if (state.lastSnapshot) {
        renderSimpleOptionChain(state.lastSnapshot.stock_option_chain, "--", "stock-oc-subtitle", "stock-oc-body", "stock-oc-sum");
        renderSimpleOptionChain(state.lastSnapshot.nifty_option_chain, "NIFTY", "nifty-oc-subtitle", "nifty-oc-body", "nifty-oc-sum");
      }
    });
  });

  // Searchable All-Indices Dropdown Controller
  const idxSearchWrap = document.getElementById("index-search-wrap");
  const idxSearchInput = document.getElementById("index-search-input");
  const idxClearBtn = document.getElementById("index-clear-btn");
  const idxDropBtn = document.getElementById("index-dropdown-btn");
  const idxDropdown = document.getElementById("index-dropdown");
  let idxHighlight = 0;

  function selectIndex(idxName) {
    state.index = idxName;
    state.symbol = "";
    idxSearchInput.value = "";
    idxClearBtn.classList.add("hidden");
    idxDropdown.classList.add("hidden");
    pushSelection(true);
  }

  function renderIndexDropdown(queryText = "") {
    const q = (queryText || "").trim().toLowerCase();
    const matches = state.indicesMeta.filter(
      (item) =>
        !q ||
        item.name.toLowerCase().includes(q) ||
        (item.category || "").toLowerCase().includes(q)
    );
    idxDropdown.innerHTML = "";
    if (matches.length === 0) {
      idxDropdown.innerHTML = `<div class="index-empty">No matching index found for "${queryText}"</div>`;
      return;
    }
    idxHighlight = Math.max(0, Math.min(idxHighlight, matches.length - 1));
    matches.forEach((item, i) => {
      const opt = document.createElement("div");
      opt.className = "index-option";
      if (item.name === state.index) opt.classList.add("selected");
      if (i === idxHighlight && item.name !== state.index) opt.classList.add("highlighted");
      opt.dataset.index = item.name;
      opt.innerHTML = `
        <span>${item.name}</span>
        <span class="index-option-meta">
          <span class="index-cat-badge">${item.category || "Index"}</span>
          <span>${item.count ? item.count + " stocks" : ""}</span>
        </span>
      `;
      opt.addEventListener("mousedown", (e) => {
        e.preventDefault();
        selectIndex(item.name);
      });
      idxDropdown.appendChild(opt);
    });
  }

  function openIndexDropdown() {
    idxHighlight = 0;
    renderIndexDropdown(idxSearchInput.value);
    idxDropdown.classList.remove("hidden");
  }

  idxSearchInput.addEventListener("focus", openIndexDropdown);
  idxSearchInput.addEventListener("click", openIndexDropdown);
  idxSearchInput.addEventListener("input", () => {
    idxClearBtn.classList.toggle("hidden", idxSearchInput.value.length === 0);
    idxHighlight = 0;
    renderIndexDropdown(idxSearchInput.value);
    idxDropdown.classList.remove("hidden");
  });

  idxSearchInput.addEventListener("keydown", (e) => {
    const items = Array.from(idxDropdown.querySelectorAll(".index-option"));
    if (e.key === "ArrowDown") {
      e.preventDefault();
      if (idxDropdown.classList.contains("hidden")) openIndexDropdown();
      else if (items.length > 0) {
        idxHighlight = (idxHighlight + 1) % items.length;
        renderIndexDropdown(idxSearchInput.value);
      }
    } else if (e.key === "ArrowUp") {
      e.preventDefault();
      if (items.length > 0) {
        idxHighlight = (idxHighlight - 1 + items.length) % items.length;
        renderIndexDropdown(idxSearchInput.value);
      }
    } else if (e.key === "Enter") {
      e.preventDefault();
      if (items.length > 0) {
        const chosen = items[idxHighlight] || items[0];
        if (chosen?.dataset.index) selectIndex(chosen.dataset.index);
      }
    } else if (e.key === "Escape") {
      idxDropdown.classList.add("hidden");
    }
  });

  idxClearBtn.addEventListener("click", () => {
    idxSearchInput.value = "";
    idxClearBtn.classList.add("hidden");
    openIndexDropdown();
    idxSearchInput.focus();
  });

  idxDropBtn.addEventListener("click", (e) => {
    e.stopPropagation();
    if (idxDropdown.classList.contains("hidden")) {
      openIndexDropdown();
      idxSearchInput.focus();
    } else {
      idxDropdown.classList.add("hidden");
    }
  });

  document.addEventListener("click", (e) => {
    if (!idxSearchWrap.contains(e.target)) {
      idxDropdown.classList.add("hidden");
    }
  });

  document.getElementById("tab-gainer").addEventListener("click", () => {
    state.side = "gainer";
    state.symbol = "";
    pushSelection(true);
  });
  document.getElementById("tab-loser").addEventListener("click", () => {
    state.side = "loser";
    state.symbol = "";
    pushSelection(true);
  });

  function connectWS() {
    const proto = window.location.protocol === "https:" ? "wss:" : "ws:";
    const ws = new WebSocket(`${proto}//${window.location.host}/ws/live`);
    state.ws = ws;
    ws.onopen = () => pushSelection(false);
    ws.onmessage = (ev) => {
      try {
        const snap = JSON.parse(ev.data);
        if (snap.seq !== undefined && Number(snap.seq) < state.reqSeq) {
          return;
        }
        state.symbol = snap.selected_symbol;
        renderSnapshot(snap);
      } catch (err) {
        console.error("WS parse error", err);
      }
    };
    ws.onclose = () => {
      document.getElementById("live-badge").classList.add("disconnected");
      document.getElementById("mode-text").textContent = "RECONNECTING...";
      setTimeout(connectWS, 1500);
    };
  }

  // Settings Modal logic
  const modal = document.getElementById("settings-modal");
  const statusEl = document.getElementById("settings-status");
  const openSettings = async () => {
    modal.classList.remove("hidden");
    statusEl.textContent = "";
    try {
      const res = await fetch("/api/settings");
      const data = await res.json();
      document.getElementById("inp-mode").value = data.APP_MODE || "auto";
      document.getElementById("inp-api-key").value = data.ANGEL_API_KEY || "";
      document.getElementById("inp-client-code").value = data.ANGEL_CLIENT_CODE || "";
      statusEl.textContent = data.status_message || "";
    } catch {
      statusEl.textContent = "Failed to load current settings.";
    }
  };
  const closeSettings = () => modal.classList.add("hidden");

  document.getElementById("btn-open-settings").addEventListener("click", openSettings);
  document.getElementById("btn-close-settings").addEventListener("click", closeSettings);
  document.getElementById("btn-cancel-settings").addEventListener("click", closeSettings);

  document.getElementById("settings-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    statusEl.textContent = "Saving & connecting...";
    const payload = {
      APP_MODE: document.getElementById("inp-mode").value,
      ANGEL_API_KEY: document.getElementById("inp-api-key").value,
      ANGEL_CLIENT_CODE: document.getElementById("inp-client-code").value,
      ANGEL_PIN: document.getElementById("inp-pin").value,
      ANGEL_TOTP_SECRET: document.getElementById("inp-totp").value,
    };
    try {
      const res = await fetch("/api/settings", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      const data = await res.json();
      const isOk = data.active_mode === "live" || payload.APP_MODE === "simulation";
      statusEl.style.color = isOk ? "#16a34a" : "#dc2626";
      statusEl.textContent = data.status_message || "Updated.";
      if (isOk) {
        setTimeout(closeSettings, 900);
      }
    } catch {
      statusEl.textContent = "Error saving settings.";
    }
  });

  const q = new URLSearchParams({
    index: state.index,
    symbol: state.symbol,
    side: state.side,
    spot_tf: state.spot_tf,
    opt_tf: state.opt_tf,
    spot_ct: state.spot_candle_type,
    opt_ct: state.opt_candle_type,
    spot_ind: state.spot_indicators.join(","),
    opt_ind: state.opt_indicators.join(","),
  });
  fetch(`/api/snapshot?${q.toString()}`)
    .then((r) => r.json())
    .then((snap) => {
      state.symbol = snap.selected_symbol;
      renderSnapshot(snap);
    })
    .finally(connectWS);
})();
