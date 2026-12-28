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

  function resolveInitialTerminal() {
    const params = new URLSearchParams(window.location.search);
    const qp = (params.get("terminal") || "").trim();
    if (qp === "1" || qp === "2" || qp === "3") return qp;
    const h = (window.location.hash || "").toLowerCase();
    if (h === "#t1" || h === "#terminal-1") return "1";
    if (h === "#t2" || h === "#terminal-2") return "2";
    if (h === "#t3" || h === "#terminal-3" || h === "#paper") return "3";
    try {
      const saved = window.localStorage.getItem("twr_active_terminal");
      if (saved === "1" || saved === "2" || saved === "3") return saved;
    } catch {}
    return "1";
  }

  function loadSavedNiftyView() {
    try {
      const raw = window.localStorage.getItem("twr_nifty_view");
      if (!raw) return { dir: "auto", target: 0 };
      const parsed = JSON.parse(raw);
      const d = parsed && (parsed.dir === "up" || parsed.dir === "down") ? parsed.dir : "auto";
      const t = parsed && Number(parsed.target) > 0 ? Number(parsed.target) : 0;
      return { dir: d, target: t };
    } catch {
      return { dir: "auto", target: 0 };
    }
  }
  const savedView = loadSavedNiftyView();

  function loadHoverPref() {
    try {
      return window.localStorage.getItem("twr_hover_open") !== "0";
    } catch {
      return true;
    }
  }

  const state = {
    terminal: resolveInitialTerminal(),
    index: "NIFTY F&O",
    symbol: "",
    side: "gainer", // gainer -> CE, loser -> PE
    nifty_tf: "1m",
    nifty_candle_type: "candles",
    nifty_indicators: ["ema9", "volume"],
    nifty_opt_tf: "1m",
    nifty_opt_candle_type: "candles",
    nifty_opt_indicators: ["ema9", "volume"],
    nifty_view_dir: savedView.dir,
    nifty_view_target: savedView.target,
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
    starFilter: false,
    hoverOpen: loadHoverPref(),
    stockViewCache: new Map(),
    lastActiveRows: [],
    lastGainerMeta: null,
    lastLoserMeta: null,
    strategyCache: new Map(),
    ws: null,
  };

  // Apply initial terminal visibility BEFORE creating LightweightCharts instances so visible charts mount with non-zero dimensions
  const term1View = document.getElementById("terminal-1-view");
  const term2View = document.getElementById("terminal-2-view");
  const term3View = document.getElementById("terminal-3-view");
  const btnTerm1 = document.getElementById("btn-term-1");
  const btnTerm2 = document.getElementById("btn-term-2");
  const btnTerm3 = document.getElementById("btn-term-3");

  function applyTerminalDom(term) {
    const isT1 = term === "1";
    const isT2 = term === "2";
    const isT3 = term === "3";
    if (term1View) term1View.classList.toggle("hidden", !isT1);
    if (term2View) term2View.classList.toggle("hidden", !isT2);
    if (term3View) term3View.classList.toggle("hidden", !isT3);
    if (btnTerm1) btnTerm1.classList.toggle("active", isT1);
    if (btnTerm2) btnTerm2.classList.toggle("active", isT2);
    if (btnTerm3) btnTerm3.classList.toggle("active", isT3);
    document.body.classList.toggle("paper-terminal-active", isT3);
    document.title = isT3
      ? "Terminal 3: Paper Trade — TradeWithRony"
      : (isT1
          ? "Terminal 1: Nifty Index — TradeWithRony"
          : "Terminal 2: Stocks & Options — TradeWithRony");
    if (window.TWRPaper && typeof window.TWRPaper.setActive === "function") {
      window.TWRPaper.setActive(isT3);
    }
  }
  applyTerminalDom(state.terminal);

  const allChartCtrls = [];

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
    const d = new Date(Number(unixSec) * 1000);
    if (Number.isNaN(d.getTime())) return "";
    const dayMon = d.toLocaleDateString("en-GB", {
      timeZone: "Asia/Kolkata",
      day: "2-digit",
      month: "short",
    });
    if (tf === "1D") {
      const yr = d.toLocaleDateString("en-GB", {
        timeZone: "Asia/Kolkata",
        year: "2-digit",
      });
      return `${dayMon} '${yr}`;
    }
    const hm = d.toLocaleTimeString("en-GB", {
      timeZone: "Asia/Kolkata",
      hour: "2-digit",
      minute: "2-digit",
      hour12: false,
    });
    return `${dayMon} ${hm}`;
  };

  /** Reusable HD Angel One Chart Panel Controller for Spot & ATM Option charts. */
  class ChartPanelController {
    constructor(cfg) {
      this.cfg = cfg;
      this.panelEl = document.getElementById(cfg.panelId);
      this.priceEl = document.getElementById(cfg.priceContainerId);
      this.rsiWrapEl = cfg.rsiWrapId ? document.getElementById(cfg.rsiWrapId) : null;
      this.rsiEl = cfg.rsiContainerId ? document.getElementById(cfg.rsiContainerId) : null;
      this.rsiBadgeEl = cfg.rsiBadgeId ? document.getElementById(cfg.rsiBadgeId) : null;
      this.disableRsi = Boolean(cfg.disableRsi) || !this.rsiEl;
      this.signalOverlay = null;
      this.peerCtrl = null;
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
      this.noDataEl = cfg.noDataId ? document.getElementById(cfg.noDataId) : null;
      this._noDataActive = false;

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
      allChartCtrls.push(this);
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
              allChartCtrls.forEach((c) => {
                if (c.drawMgr && c.drawMgr !== mgr) c.drawMgr.clearSelection();
              });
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

    _findNearestCandle(unixSec) {
      const target = Number(unixSec);
      if (!Number.isFinite(target) || this.orderedTimes.length === 0) return null;
      if (this.candleMap.has(target)) return this.candleMap.get(target);
      const times = this.orderedTimes;
      let lo = 0;
      let hi = times.length - 1;
      if (target < times[0] || target > times[hi] + 300) return null;
      while (lo <= hi) {
        const mid = (lo + hi) >> 1;
        if (times[mid] <= target) lo = mid + 1;
        else hi = mid - 1;
      }
      const idx = Math.max(0, hi);
      const matchedTime = times[idx];
      if (this.currentTf !== "1D" && Math.abs(target - matchedTime) > 3600) return null;
      return this.candleMap.get(matchedTime) || null;
    }

    syncCrosshairFromPeer(unixSec) {
      if (this.syncingCrosshair) return;
      if (this._noDataActive || !this.mainSeries || this.orderedTimes.length === 0) return;
      this.syncingCrosshair = true;
      try {
        if (unixSec !== null && unixSec !== undefined) {
          const bar = this._findNearestCandle(unixSec);
          if (bar) {
            this.hoveredTime = Number(bar.time);
            this.priceChart.setCrosshairPosition(Number(bar.close), bar.time, this.mainSeries);
            if (!this.disableRsi && this.rsiChart && this.rsiSeries && this._hasInd("rsi14")) {
              const rsiVal = this.indMaps.rsi14.get(Number(bar.time));
              this.rsiChart.setCrosshairPosition(rsiVal ?? 50, bar.time, this.rsiSeries);
            }
          } else {
            this.hoveredTime = null;
            this.priceChart.clearCrosshairPosition();
            if (!this.disableRsi && this.rsiChart && this._hasInd("rsi14")) {
              this.rsiChart.clearCrosshairPosition();
            }
          }
        } else {
          this.hoveredTime = null;
          this.priceChart.clearCrosshairPosition();
          if (!this.disableRsi && this.rsiChart && this._hasInd("rsi14")) {
            this.rsiChart.clearCrosshairPosition();
          }
        }
        this._renderOhlcAndLegend();
      } finally {
        this.syncingCrosshair = false;
      }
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
          if (p.source === "price" && !this.disableRsi && this.rsiChart && this._hasInd("rsi14")) {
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
          if (this.peerCtrl) {
            this.peerCtrl.syncCrosshairFromPeer(p.time);
          }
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
          borderVisible: true,
          visible: showTimeScale,
          timeVisible: this.currentTf !== "1D",
          secondsVisible: false,
          ticksVisible: true,
          minimumHeight: 28,
          tickMarkMaxCharacterLength: this.currentTf === "1D" ? 11 : 13,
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
            visible: true,
            color: "#334155",
            width: 1,
            style: LightweightCharts.LineStyle.Dashed,
            labelBackgroundColor: "#0f172a",
            labelVisible: true,
          },
          horzLine: {
            visible: true,
            color: "#334155",
            width: 1,
            style: LightweightCharts.LineStyle.Dashed,
            labelBackgroundColor: "#0f172a",
            labelVisible: true,
          },
        },
      };
    }

    _initCharts() {
      const hasRsi = !this.disableRsi && this._hasInd("rsi14");
      this.priceChart = LightweightCharts.createChart(this.priceEl, this._baseOpts(this.priceEl, this.disableRsi ? true : !hasRsi));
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

      if (!this.disableRsi && this.rsiEl) {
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
      } else {
        this.rsiChart = null;
        this.rsiSeries = null;
      }

      // Sync visible range & track whether user scrolled back into past history
      this.priceChart.timeScale().subscribeVisibleLogicalRangeChange((range) => {
        if (!range) return;
        const scrolledBack = this.totalBars > 0 && range.to < this.totalBars - 6;
        this.latestBtn.classList.toggle("hidden", !scrolledBack);
        if (this.syncingRange || this.disableRsi || !this.rsiChart || !this._hasInd("rsi14")) return;
        this.syncingRange = true;
        this.rsiChart.timeScale().setVisibleLogicalRange(range);
        this.syncingRange = false;
      });
      if (this.rsiChart) {
        this.rsiChart.timeScale().subscribeVisibleLogicalRangeChange((range) => {
          if (this.syncingRange || !range || !this._hasInd("rsi14")) return;
          this.syncingRange = true;
          this.priceChart.timeScale().setVisibleLogicalRange(range);
          this.syncingRange = false;
        });
      }

      // Coalesced RAF crosshair inspection across Spot & RSI (zero lag on per-pixel mouse moves)
      this.priceChart.subscribeCrosshairMove((param) => this._scheduleCrosshair("price", param));
      if (this.rsiChart) {
        this.rsiChart.subscribeCrosshairMove((param) => this._scheduleCrosshair("rsi", param));
      }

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
        if (this.signalOverlay) this.signalOverlay.redraw();
        if (this.drawMgr) this.drawMgr.redraw();
      }, 70);
    }

    _jumpToLatest() {
      if (this.totalBars <= 0) return;
      const onlyCharts = document.body.classList.contains("charts-only-mode");
      const baseBars = this.cfg.defaultVisibleBars || 38;
      const visibleBars = this.expanded ? 68 : (onlyCharts ? 56 : baseBars);
      const from = Math.max(0, this.totalBars - visibleBars);
      const to = this.totalBars + 3;
      const range = { from, to };
      this.priceChart.timeScale().setVisibleLogicalRange(range);
      if (this.rsiChart && this._hasInd("rsi14")) {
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
      if (this.disableRsi && id === "rsi14") return false;
      return state[this.cfg.indKey].includes(id);
    }

    _syncRsiPaneVisibility() {
      const showRsi = !this.disableRsi && this._hasInd("rsi14");
      if (this.rsiWrapEl) this.rsiWrapEl.classList.toggle("hidden", !showRsi);
      const isDaily = this.currentTf === "1D";
      const tsOpts = {
        borderVisible: true,
        timeVisible: !isDaily,
        ticksVisible: true,
        minimumHeight: 28,
        tickMarkMaxCharacterLength: isDaily ? 11 : 13,
      };
      this.priceChart.applyOptions({
        timeScale: { ...tsOpts, visible: !showRsi },
      });
      if (this.rsiChart) {
        this.rsiChart.applyOptions({
          timeScale: { ...tsOpts, visible: showRsi },
        });
      }
      requestAnimationFrame(() => {
        this.resize();
        if (showRsi && this.rsiChart && this.priceChart) {
          const rng = this.priceChart.timeScale().getVisibleLogicalRange();
          if (rng) this.rsiChart.timeScale().setVisibleLogicalRange(rng);
        }
      });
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
        if (this.disableRsi && ind.id === "rsi14") return;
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
            allChartCtrls.forEach((c) => {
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
        const tagText = isCursor ? fmtDateYearTime(bar.time, this.currentTf) : `LIVE ${fmtTickMark(bar.time, 3, this.currentTf)}`;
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
        if (this.rsiBadgeEl && this.rsiBadgeEl.textContent !== `RSI(14): ${rsiTxt}`) {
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
      if (this.rsiChart && this._hasInd("rsi14")) {
        this.rsiChart.timeScale().setVisibleLogicalRange(range);
      }
    }

    _applyStrategyMarker(strategy) {
      if (this.signalOverlay) return;
      if (!this.mainSeries || typeof this.mainSeries.setMarkers !== "function") return;
      const stars = Number(strategy && strategy.stars !== undefined ? strategy.stars : (strategy && strategy.matched ? 1 : 0));
      const sig = strategy && strategy.matched && strategy.first_time
        ? `1|${strategy.first_time}|${strategy.side}|${stars}`
        : "0";
      if (this.lastMarkerSig === sig) return;
      this.lastMarkerSig = sig;
      if (strategy && strategy.matched && strategy.first_time) {
        this.mainSeries.setMarkers([
          {
            time: Number(strategy.first_time),
            position: strategy.side === "loser" ? "aboveBar" : "belowBar",
            color: stars >= 2 ? "#ea580c" : "#d97706",
            shape: strategy.side === "loser" ? "arrowDown" : "arrowUp",
            text: stars >= 2 ? "★★ 9:15" : "★ 9:15",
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

    showNoData() {
      if (this._noDataActive) return;
      this._noDataActive = true;
      if (this.mainSeries) {
        try {
          if (typeof this.mainSeries.setMarkers === "function") this.mainSeries.setMarkers([]);
          this.mainSeries.setData([]);
        } catch {}
      }
      if (this.volumeSeries) {
        try {
          this.volumeSeries.setData([]);
        } catch {}
      }
      Object.values(this.overlays || {}).forEach((s) => {
        try {
          s.applyOptions({ visible: false });
          s.setData([]);
        } catch {}
      });
      if (this.rsiSeries) {
        try {
          this.rsiSeries.setData([]);
        } catch {}
      }
      if (this.latestBtn) this.latestBtn.classList.add("hidden");
      this.candleMap.clear();
      this.orderedTimes = [];
      Object.values(this.indMaps).forEach((m) => m.clear());
      this.latestCandle = null;
      this.latestInd = {};
      this.hoveredTime = null;
      this.totalBars = 0;
      this.lastKey = "";
      this.lastBarSig = "";
      this.lastCommittedTime = 0;
      this.lastMarkerSig = "";
      this.lastOhlcSig = "";
      this.lastLegSig = "";
      if (this._ohlcSlots) {
        this._ohlcSlots.tag.textContent = "No Data";
        this._ohlcSlots.tag.className = "ohlc-tag";
        this._ohlcSlots.o.textContent = "--";
        this._ohlcSlots.h.textContent = "--";
        this._ohlcSlots.l.textContent = "--";
        this._ohlcSlots.c.textContent = "--";
        this._ohlcSlots.chg.textContent = "--";
        this._ohlcSlots.chg.className = "";
      }
      if (this.legendEl) this.legendEl.innerHTML = "";
      if (this.rsiBadgeEl) this.rsiBadgeEl.textContent = "RSI(14): --";
      if (this.drawMgr) {
        this.drawMgr.setChartKey("");
        this.drawMgr.redraw();
      }
      if (this.noDataEl) this.noDataEl.classList.remove("hidden");
    }

    hideNoData() {
      if (!this._noDataActive && (!this.noDataEl || this.noDataEl.classList.contains("hidden"))) return;
      this._noDataActive = false;
      if (this.noDataEl) this.noDataEl.classList.add("hidden");
    }

    render(symbolTag, tf, ct, chartPayload, strategy = null) {
      if (!chartPayload || !chartPayload.candles || chartPayload.candles.length === 0) return;
      this.hideNoData();
      const prevTf = this.currentTf;
      this.currentTf = tf;
      if (prevTf !== tf) {
        this._syncRsiPaneVisibility();
      }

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

        if (showRsi && this.rsiSeries && chartPayload.rsi14) {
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
        if (showRsi && this.rsiSeries && chartPayload.rsi14?.length) {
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
      if (this.signalOverlay) {
        this.signalOverlay.redraw();
      }
      if (this.drawMgr) {
        this.drawMgr.setChartKey(`${symbolTag}|${tf}`);
        this.drawMgr.redraw();
      }
    }

    resize() {
      // Lightweight Charts autoSize handles DPR-sharp canvas resizing automatically.
    }
  }

  const niftyCtrl = new ChartPanelController({
    panelId: "nifty-panel",
    priceContainerId: "nifty-chart",
    rsiWrapId: "nifty-rsi-wrap",
    rsiContainerId: "nifty-rsi-chart",
    rsiBadgeId: "nifty-rsi-badge",
    ohlcId: "nifty-ohlc",
    legendId: "nifty-legend",
    latestBtnId: "nifty-latest-btn",
    expandBtnId: "nifty-expand-btn",
    tfSelectId: "nifty-tf",
    ctSelectId: "nifty-ct",
    indBtnId: "nifty-ind-btn",
    indMenuId: "nifty-ind-menu",
    drawBtnId: "nifty-draw-btn",
    drawMenuId: "nifty-draw-menu",
    drawModeId: "nifty-draw-mode",
    drawClearId: "nifty-draw-clear",
    tfKey: "nifty_tf",
    ctKey: "nifty_candle_type",
    indKey: "nifty_indicators",
    defaultVisibleBars: 75,
  });

  const niftySignalOverlay = window.NiftySignalOverlay
    ? new window.NiftySignalOverlay({
        containerEl: niftyCtrl.priceEl,
        chart: niftyCtrl.priceChart,
        getSeries: () => niftyCtrl.mainSeries,
        getOrderedTimes: () => niftyCtrl.orderedTimes,
        sigBtn: document.getElementById("nifty-sig-btn"),
        sigMenu: document.getElementById("nifty-sig-menu"),
        badgeEl: document.getElementById("nifty-signal-badge"),
        onBeforeMenuOpen: () => closeAllIndMenus(),
        onJumpToTime: (t) => niftyCtrl._jumpToTime(t),
      })
    : null;
  niftyCtrl.signalOverlay = niftySignalOverlay;

  // My Nifty Price View bar controller (UP -> Long Only + CE, DOWN -> Short Only + PE)
  const viewBarEl = document.getElementById("nifty-view-bar");
  const viewDirEl = document.getElementById("nifty-view-dir");
  const viewTgtEl = document.getElementById("nifty-view-target");
  const viewApplyBtn = document.getElementById("btn-nifty-view-apply");
  const viewClearBtn = document.getElementById("btn-nifty-view-clear");
  const viewStatusEl = document.getElementById("nifty-view-status");

  function saveNiftyView() {
    try {
      window.localStorage.setItem("twr_nifty_view", JSON.stringify({
        dir: state.nifty_view_dir,
        target: state.nifty_view_target,
      }));
    } catch {}
  }

  function syncNiftyViewUi(ltp = 0, viewObj = null) {
    const dir = state.nifty_view_dir;
    const tgt = Number(state.nifty_view_target || 0);
    if (viewDirEl && viewDirEl.value !== dir) viewDirEl.value = dir;
    if (viewTgtEl && document.activeElement !== viewTgtEl) {
      viewTgtEl.value = tgt > 0 ? String(tgt) : "";
    }
    if (viewBarEl) {
      viewBarEl.classList.toggle("view-up", dir === "up");
      viewBarEl.classList.toggle("view-down", dir === "down");
    }
    if (viewClearBtn) {
      viewClearBtn.classList.toggle("hidden", dir === "auto" && tgt <= 0);
    }
    if (viewStatusEl) {
      if (dir === "up") {
        const reached = Boolean(viewObj && viewObj.reached) || (tgt > 0 && ltp > 0 && ltp >= tgt);
        viewStatusEl.textContent = tgt > 0
          ? (reached ? `LONG ONLY • Target ₹${fmtStrike(tgt)} Reached ✓` : `LONG ONLY • Target ₹${fmtStrike(tgt)} (ATM Call)`)
          : "LONG ONLY (ATM Call)";
      } else if (dir === "down") {
        const reached = Boolean(viewObj && viewObj.reached) || (tgt > 0 && ltp > 0 && ltp <= tgt);
        viewStatusEl.textContent = tgt > 0
          ? (reached ? `SHORT ONLY • Target ₹${fmtStrike(tgt)} Reached ✓` : `SHORT ONLY • Target ₹${fmtStrike(tgt)} (ATM Put)`)
          : "SHORT ONLY (ATM Put)";
      } else {
        viewStatusEl.textContent = "All Signals (Long & Short)";
      }
    }
  }

  function applyNiftyView(fromDropdown = false) {
    const rawDir = viewDirEl ? viewDirEl.value : "auto";
    const rawTgt = viewTgtEl ? Number(viewTgtEl.value || 0) : 0;
    const curLtp = Number(state.lastSnapshot?.nifty_index?.ltp || 0);
    let finalDir = rawDir === "up" || rawDir === "down" ? rawDir : "auto";
    const finalTgt = Number.isFinite(rawTgt) && rawTgt > 0 ? rawTgt : 0;

    // Smart auto-detect direction from target price vs current Nifty LTP
    if (!fromDropdown && finalDir === "auto" && finalTgt > 0 && curLtp > 0) {
      finalDir = finalTgt >= curLtp ? "up" : "down";
    }
    state.nifty_view_dir = finalDir;
    state.nifty_view_target = finalTgt;
    saveNiftyView();
    syncNiftyViewUi(curLtp, null);
    pushSelection(true);
  }

  if (viewApplyBtn) viewApplyBtn.addEventListener("click", () => applyNiftyView(false));
  if (viewTgtEl) {
    viewTgtEl.addEventListener("keydown", (e) => {
      if (e.key === "Enter") {
        e.preventDefault();
        applyNiftyView(false);
      }
    });
  }
  if (viewDirEl) {
    viewDirEl.addEventListener("change", () => applyNiftyView(true));
  }
  if (viewClearBtn) {
    viewClearBtn.addEventListener("click", () => {
      state.nifty_view_dir = "auto";
      state.nifty_view_target = 0;
      if (viewTgtEl) viewTgtEl.value = "";
      saveNiftyView();
      syncNiftyViewUi(Number(state.lastSnapshot?.nifty_index?.ltp || 0), null);
      pushSelection(true);
    });
  }
  syncNiftyViewUi(0, null);

  const niftyOptCtrl = new ChartPanelController({
    panelId: "nifty-opt-panel",
    priceContainerId: "nifty-opt-chart",
    rsiWrapId: "nifty-opt-rsi-wrap",
    rsiContainerId: "nifty-opt-rsi-chart",
    rsiBadgeId: "nifty-opt-rsi-badge",
    ohlcId: "nifty-opt-ohlc",
    legendId: "nifty-opt-legend",
    latestBtnId: "nifty-opt-latest-btn",
    expandBtnId: "nifty-opt-expand-btn",
    tfSelectId: "nifty-opt-tf",
    ctSelectId: "nifty-opt-ct",
    indBtnId: "nifty-opt-ind-btn",
    indMenuId: "nifty-opt-ind-menu",
    drawBtnId: "nifty-opt-draw-btn",
    drawMenuId: "nifty-opt-draw-menu",
    drawModeId: "nifty-opt-draw-mode",
    drawClearId: "nifty-opt-draw-clear",
    noDataId: "nifty-opt-no-data",
    tfKey: "nifty_opt_tf",
    ctKey: "nifty_opt_candle_type",
    indKey: "nifty_opt_indicators",
    defaultVisibleBars: 50,
  });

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
    noDataId: "opt-no-data",
    tfKey: "opt_tf",
    ctKey: "opt_candle_type",
    indKey: "opt_indicators",
  });

  // Bidirectional Crosshair Sync across paired charts (Terminal 1 & Terminal 2)
  niftyCtrl.peerCtrl = niftyOptCtrl;
  niftyOptCtrl.peerCtrl = niftyCtrl;
  spotCtrl.peerCtrl = optCtrl;
  optCtrl.peerCtrl = spotCtrl;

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

  function switchTerminal(term) {
    const nextTerm = term === "3" ? "3" : (term === "2" ? "2" : "1");
    state.terminal = nextTerm;
    try {
      window.localStorage.setItem("twr_active_terminal", nextTerm);
    } catch {}
    try {
      window.history.replaceState(null, "", `/?terminal=${nextTerm}`);
    } catch {}

    if (document.body.classList.contains("charts-only-mode")) setChartsOnlyMode(false);
    allChartCtrls.forEach((c) => {
      if (c.expanded) c.setExpanded(false);
    });
    closeAllIndMenus();
    if (typeof idxDropdown !== "undefined" && idxDropdown) idxDropdown.classList.add("hidden");

    applyTerminalDom(nextTerm);
    if (nextTerm === "3") return;

    const visibleCtrls = nextTerm === "1" ? [niftyCtrl, niftyOptCtrl] : [spotCtrl, optCtrl];
    visibleCtrls.forEach((c) => {
      c.lastKey = "";
    });
    pushSelection(true);

    setTimeout(() => {
      visibleCtrls.forEach((c) => {
        c._syncChartFontSize();
        c._jumpToLatest();
        if (c.signalOverlay) c.signalOverlay.redraw();
        if (c.drawMgr) c.drawMgr.redraw();
      });
    }, 90);
  }

  const btnAppRefresh = document.getElementById("btn-app-refresh");
  if (btnAppRefresh) {
    btnAppRefresh.addEventListener("click", () => {
      const target = `${window.location.origin}/?terminal=${state.terminal}&_r=${Date.now()}`;
      window.location.replace(target);
    });
  }

  [btnTerm1, btnTerm2, btnTerm3].forEach((el) => {
    if (!el) return;
    el.addEventListener("click", (e) => {
      // Allow Ctrl/Meta/Shift/Alt/middle-click to open Terminal 1, 2 & 3 side-by-side in separate tabs
      if (e.ctrlKey || e.metaKey || e.shiftKey || e.altKey || e.button !== 0) return;
      e.preventDefault();
      switchTerminal(el.dataset.terminal);
    });
  });

  function closeAllIndMenus() {
    document.querySelectorAll(".ind-menu").forEach((m) => m.classList.add("hidden"));
    document.querySelectorAll(".tv-btn:not(.tv-btn-hd)").forEach((b) => b.classList.remove("open"));
  }
  document.addEventListener("click", closeAllIndMenus);
  document.addEventListener("keydown", (e) => {
    let handled = false;
    for (const c of allChartCtrls) {
      if (c.drawMgr && c.drawMgr.handleKeyDown(e)) handled = true;
    }
    if (handled) return;
    if (e.key === "Escape") {
      allChartCtrls.forEach((c) => {
        if (c.expanded) c.setExpanded(false);
      });
      if (document.body.classList.contains("charts-only-mode")) setChartsOnlyMode(false);
    }
  });

  function pushSelection(forceFull = false) {
    if (state.ws && state.ws.readyState === WebSocket.OPEN) {
      const seq = ++state.reqSeq;
      try {
        state.ws.send(
          JSON.stringify({
            terminal: state.terminal,
            index: state.index,
            symbol: state.symbol,
            side: state.side,
            nifty_tf: state.nifty_tf,
            nifty_candle_type: state.nifty_candle_type,
            nifty_indicators: state.nifty_indicators,
            nifty_opt_tf: state.nifty_opt_tf,
            nifty_opt_candle_type: state.nifty_opt_candle_type,
            nifty_opt_indicators: state.nifty_opt_indicators,
            nifty_view_dir: state.nifty_view_dir,
            nifty_view_target: state.nifty_view_target,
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

  // Persistent row slots for flicker-free Smart Hover & Click-to-Open
  const listEl = document.getElementById("stock-list");
  const STOCK_VIEW_CACHE_MAX = 35;
  let _hoverTimer = null;
  let _hoverTargetSym = "";
  let _keyNavTimer = null;

  function buildViewCacheKey(sym, sideOverride) {
    const s = sideOverride || state.side;
    return [
      s,
      sym,
      state.spot_tf,
      state.opt_tf,
      state.spot_candle_type,
      state.opt_candle_type,
      state.spot_indicators.join(","),
      state.opt_indicators.join(","),
    ].join("|");
  }

  function touchStockViewCache(key, entry) {
    if (state.stockViewCache.has(key)) {
      state.stockViewCache.delete(key);
    }
    state.stockViewCache.set(key, entry);
    while (state.stockViewCache.size > STOCK_VIEW_CACHE_MAX) {
      const oldestKey = state.stockViewCache.keys().next().value;
      state.stockViewCache.delete(oldestKey);
    }
  }

  function highlightSelectedRow(sym) {
    const selCls = state.side === "loser" ? "selected-loser" : "selected-gainer";
    Array.from(listEl.children).forEach((el) => {
      const match = el.dataset.symbol === sym;
      el.classList.toggle("selected-gainer", match && state.side !== "loser");
      el.classList.toggle("selected-loser", match && state.side === "loser");
      if (match) el.classList.add(selCls);
      if (el.dataset.rowSig) {
        el.dataset.rowSig = "";
      }
    });
  }

  function applySpotView(mode, sp) {
    if (!sp || !sp.chart) return;
    const sign = sp.pct >= 0 ? "+" : "";
    const cls = sp.pct >= 0 ? "pos" : "neg";
    document.getElementById("spot-subtitle").innerHTML =
      `${sp.symbol} Spot &#8377;${fmtINR(sp.ltp)} <span class="${cls}">${sign}${Number(sp.pct).toFixed(2)}%</span> (${sp.timeframe})`;
    spotCtrl.render(`${mode}|${sp.symbol}`, sp.timeframe, sp.candle_type, sp.chart, sp.strategy || null);

    const sBadge = document.getElementById("spot-strategy-badge");
    const st = sp.strategy;
    if (sBadge && st && st.first_date) {
      sBadge.classList.remove("hidden");
      const matched = Boolean(st.matched);
      const stars = Number(st.stars !== undefined ? st.stars : (matched ? 1 : 0));
      const isDouble = matched && stars >= 2;
      sBadge.className = isDouble ? "strategy-pill matched double-matched" : `strategy-pill ${matched ? "matched" : "unmatched"}`;
      const priceMetric = st.side === "loser"
        ? `H:${fmtINR(st.first_high)}/EMA:${fmtINR(st.first_ema9)}`
        : `L:${fmtINR(st.first_low)}/EMA:${fmtINR(st.first_ema9)}`;
      const colTag = st.candle_color === "green" ? "Green" : (st.candle_color === "red" ? "Red" : "Flat");
      const oiRule = st.side === "loser" ? "Call OI > Put OI" : "Put OI > Call OI";
      sBadge.textContent = isDouble
        ? `★★ 9:15 + OI MATCH (${colTag}) • ${priceMetric} • Vol ${fmtVol(st.first_volume)} > ${fmtVol(st.prev_day_max_volume)} • ${oiRule}`
        : (matched
            ? `★ 9:15 MATCH (${colTag}) • ${priceMetric} • Vol ${fmtVol(st.first_volume)} > ${fmtVol(st.prev_day_max_volume)}`
            : `9:15 EMA+Vol: No (${colTag}) • ${priceMetric} • Vol ${fmtVol(st.first_volume)}/${fmtVol(st.prev_day_max_volume)}`);
      sBadge.dataset.firstTime = matched && st.first_time ? String(st.first_time) : "";
      sBadge.title = matched ? "Click to jump to the 09:15 entry candle on chart" : `${st.first_date} check against ${st.prev_day_date} Max Vol`;
    } else if (sBadge && st && st.waiting_919) {
      sBadge.classList.remove("hidden");
      sBadge.className = "strategy-pill unmatched";
      sBadge.textContent = "9:15 ★ Strategy: Auto-runs at 09:19 IST";
      sBadge.dataset.firstTime = "";
      sBadge.title = "Armed: 09:15 candle will be scanned automatically at 09:19:00 IST";
    } else if (sBadge) {
      sBadge.classList.add("hidden");
    }
  }

  function applyOptView(mode, opt) {
    if (!opt) return;
    const isPut = opt.option_type === "PE";
    document.getElementById("atm-opt-title").textContent = isPut
      ? `Stock ATM Put (PE)`
      : `Stock ATM Call (CE)`;
    document.getElementById("pill-rule-ce").className = `rule-pill ${!isPut ? "active-ce" : ""}`;
    document.getElementById("pill-rule-pe").className = `rule-pill ${isPut ? "active-pe" : ""}`;

    if (opt.has_data === false) {
      document.getElementById("atm-opt-subtitle").textContent = `${opt.symbol} — No Data`;
      optCtrl.showNoData();
    } else {
      optCtrl.hideNoData();
      const sign = opt.pct >= 0 ? "+" : "";
      const cls = opt.pct >= 0 ? "pos" : "neg";
      document.getElementById("atm-opt-subtitle").innerHTML =
        `${opt.contract_name} &#8377;${fmtINR(opt.ltp)} <span class="${cls}">(${sign}${Number(opt.pct).toFixed(2)}%)</span> (${opt.timeframe})`;
      if (opt.chart && opt.chart.candles && opt.chart.candles.length > 0) {
        optCtrl.render(`${mode}|${opt.symbol}_${opt.option_type}`, opt.timeframe, opt.candle_type, opt.chart);
      }
    }
  }

  function renderCachedStockView(sym) {
    const key = buildViewCacheKey(sym);
    const cached = state.stockViewCache.get(key);
    if (!cached) return false;
    touchStockViewCache(key, cached);
    if (cached.spot) applySpotView(cached.mode || "LIVE", cached.spot);
    if (cached.opt) applyOptView(cached.mode || "LIVE", cached.opt);
    if (cached.oc) {
      renderSimpleOptionChain(cached.oc, "--", "stock-oc-subtitle", "stock-oc-body", "stock-oc-sum");
    }
    return true;
  }

  function selectStock(sym, pushNow = true) {
    clearTimeout(_hoverTimer);
    _hoverTimer = null;
    _hoverTargetSym = "";
    if (!sym || sym === state.symbol) return;
    state.symbol = sym;
    highlightSelectedRow(sym);
    const hit = renderCachedStockView(sym);
    if (!hit) {
      const subEl = document.getElementById("spot-subtitle");
      if (subEl) subEl.textContent = `${sym} Spot — Loading...`;
    }
    if (pushNow) pushSelection(true);
  }

  function cancelHoverTimer() {
    clearTimeout(_hoverTimer);
    _hoverTimer = null;
    _hoverTargetSym = "";
  }

  listEl.addEventListener("pointerleave", cancelHoverTimer);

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
      rowEl.addEventListener("pointerenter", (e) => {
        if (!state.hoverOpen || e.pointerType === "touch") return;
        const sym = rowEl.dataset.symbol;
        if (!sym || sym === state.symbol) return;
        clearTimeout(_hoverTimer);
        _hoverTargetSym = sym;
        _hoverTimer = setTimeout(() => {
          _hoverTimer = null;
          if (state.hoverOpen && _hoverTargetSym === sym && sym !== state.symbol) {
            selectStock(sym, true);
          }
        }, 95);
      });
      rowEl.addEventListener("pointerleave", () => {
        if (_hoverTargetSym === rowEl.dataset.symbol) cancelHoverTimer();
      });
      rowEl.addEventListener("click", () => {
        const sym = rowEl.dataset.symbol;
        if (!sym) return;
        cancelHoverTimer();
        if (sym === state.symbol) return;
        selectStock(sym, true);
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
    cancelHoverTimer();
    const items = Array.from(listEl.children);
    const curIdx = items.findIndex((el) => el.dataset.symbol === state.symbol);
    const nextIdx = e.key === "ArrowDown"
      ? Math.min(items.length - 1, curIdx + 1)
      : Math.max(0, curIdx - 1);
    const nextSym = items[nextIdx]?.dataset.symbol;
    if (nextSym && nextSym !== state.symbol) {
      selectStock(nextSym, false);
      clearTimeout(_keyNavTimer);
      _keyNavTimer = setTimeout(() => pushSelection(true), 80);
    }
  });

  function renderT2StockList(selectedSymbol) {
    const tabG = document.getElementById("tab-gainer");
    const tabL = document.getElementById("tab-loser");
    if (tabG) tabG.classList.toggle("active", state.side === "gainer");
    if (tabL) tabL.classList.toggle("active", state.side === "loser");

    const fmtTabMeta = (base, meta) => {
      if (!meta) return base;
      const parts = [];
      if (meta.double_stars > 0) parts.push(`★★${meta.double_stars}`);
      if (meta.single_stars > 0) parts.push(`★${meta.single_stars}`);
      return parts.length > 0 ? `${base} (${meta.total} • ${parts.join(" ")})` : `${base} (${meta.total})`;
    };
    if (tabG && state.lastGainerMeta) {
      const gTxt = fmtTabMeta("ALL GAINER", state.lastGainerMeta);
      if (tabG.textContent !== gTxt) tabG.textContent = gTxt;
    }
    if (tabL && state.lastLoserMeta) {
      const lTxt = fmtTabMeta("ALL LOSER", state.lastLoserMeta);
      if (tabL.textContent !== lTxt) tabL.textContent = lTxt;
    }
    const colPctEl = document.getElementById("col-pct-label");
    if (colPctEl) colPctEl.textContent = state.side === "loser" ? "% loss" : "% gain";

    const allRows = state.lastActiveRows || [];
    const rows = state.starFilter
      ? allRows.filter((r) => Number(r.stars !== undefined ? r.stars : (r.star ? 1 : 0)) >= 1)
      : allRows;

    ensureStockSlots(rows.length);
    rows.forEach((r, idx) => {
      const rowEl = listEl.children[idx];
      const isSelected = r.symbol === selectedSymbol;
      const stars = Number(r.stars !== undefined ? r.stars : (r.star ? 1 : 0));
      const isDouble = stars >= 2;
      const isStar = stars >= 1;
      const stratKey = `${state.side}|${r.symbol}`;
      if (r.strategy) state.strategyCache.set(stratKey, r.strategy);
      const st = r.strategy || state.strategyCache.get(stratKey) || null;
      const stSig = st ? `${st.first_date || ""}|${st.oi_confirmed ? 1 : 0}|${st.waiting_919 ? 1 : 0}` : "";
      const rowSig = `${r.rank}|${r.symbol}|${r.ltp}|${r.change}|${r.pct}|${isSelected}|${state.side}|${stars}|${stSig}`;
      if (rowEl.dataset.rowSig === rowSig) return;
      rowEl.dataset.rowSig = rowSig;
      rowEl.dataset.symbol = r.symbol;
      rowEl.className = "stock-row";
      if (isDouble) rowEl.classList.add("double-star-matched");
      else if (isStar) rowEl.classList.add("star-matched");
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
      if (starEl) {
        starEl.classList.toggle("hidden", !isStar);
        starEl.classList.toggle("stock-star-double", isDouble);
        starEl.textContent = isDouble ? "★★" : "★";
        starEl.title = isDouble
          ? "★★ 9:15 Strategy + Option Chain 3-OTM OI Confirmed"
          : "★ 9:15 EMA+Vol Strategy Match";
      }
      if (st && st.first_date) {
        const colTag = st.candle_color === "green" ? "Green" : (st.candle_color === "red" ? "Red" : "Flat");
        const prefix = isDouble ? "★★ 9:15 + OPT OI MATCH" : (isStar ? "★ 9:15 MATCH" : "No match");
        const oiNote = isStar && st.has_fno && (st.call_otm3_oi_sum > 0 || st.put_otm3_oi_sum > 0)
          ? ` | Opt 3-OTM OI: Put ${(Number(st.put_otm3_oi_sum) / 100000).toFixed(2)}L vs Call ${(Number(st.call_otm3_oi_sum) / 100000).toFixed(2)}L`
          : "";
        rowEl.title = `${prefix} • ${st.first_date} (${colTag}): Low ₹${fmtINR(st.first_low)} / High ₹${fmtINR(st.first_high)} vs 9EMA ₹${fmtINR(st.first_ema9)} | Vol ${fmtVol(st.first_volume)} vs PrevMax ${fmtVol(st.prev_day_max_volume)}${oiNote}`;
      } else if (st && st.waiting_919) {
        rowEl.title = "9:15 ★ Strategy auto-runs at 09:19 IST";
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
  }

  const hoverToggleBtn = document.getElementById("btn-hover-toggle");
  function syncHoverToggleUi() {
    if (!hoverToggleBtn) return;
    hoverToggleBtn.classList.toggle("active", state.hoverOpen);
    hoverToggleBtn.title = state.hoverOpen
      ? "Hover-to-Open ON: Move arrow over stock to open (click to lock)"
      : "Hover-to-Open OFF: Click stock to open (click to enable hover)";
  }
  if (hoverToggleBtn) {
    syncHoverToggleUi();
    hoverToggleBtn.addEventListener("click", () => {
      state.hoverOpen = !state.hoverOpen;
      if (!state.hoverOpen) cancelHoverTimer();
      try {
        window.localStorage.setItem("twr_hover_open", state.hoverOpen ? "1" : "0");
      } catch {}
      syncHoverToggleUi();
    });
  }

  const starFilterBtn = document.getElementById("btn-star-filter");
  if (starFilterBtn) {
    starFilterBtn.addEventListener("click", () => {
      state.starFilter = !state.starFilter;
      starFilterBtn.classList.toggle("active", state.starFilter);
      renderT2StockList(state.lastSnapshot?.selected_symbol || state.symbol);
    });
  }

  /** Render 4-column Option Chain (Type, Strike, LTP, OI) in-place with diff check for zero lag. */
  function renderSimpleOptionChain(oc, defaultSymbol, subtitleId, tbodyId, sumId) {
    if (!oc) return;
    const ocRows = oc.rows || [];
    const hasNoData = oc.has_data === false || ocRows.length === 0;
    const tbody = document.getElementById(tbodyId);
    const subEl = document.getElementById(subtitleId);
    const sumEl = document.getElementById(sumId);

    if (hasNoData) {
      const subtitleTxt = `${oc.symbol || defaultSymbol} • No Data`;
      const sumTxt = "No Data";
      const ocSig = `NODATA|${subtitleTxt}`;
      if (tbody.dataset.ocSig === ocSig) return;
      tbody.dataset.ocSig = ocSig;
      if (subEl.textContent !== subtitleTxt) subEl.textContent = subtitleTxt;
      tbody.innerHTML = `<tr class="row-no-data"><td colspan="4" class="oc-no-data">No Data</td></tr>`;
      if (sumEl.textContent !== sumTxt) sumEl.textContent = sumTxt;
      return;
    }

    const lotSize = Number(oc.lot_size || 1);
    const expStr = oc.expiry && oc.expiry !== "--" ? ` • Exp ${oc.expiry}` : "";
    const lotStr = lotSize > 1 ? ` • Lot ${lotSize.toLocaleString("en-IN")}` : "";
    const subtitleTxt = `${oc.symbol || defaultSymbol}${expStr} • ATM ₹${fmtStrike(oc.atm_strike)}${lotStr}`;
    const callP = fmtINR(oc.call_otm3_price_sum || 0);
    const putP = fmtINR(oc.put_otm3_price_sum || 0);
    const sumTxt = `3 OTM Price Sum: Call ₹${callP} | Put ₹${putP}  •  OI Sum: Call ${fmtOI(oc.call_otm3_oi_sum, lotSize)} | Put ${fmtOI(oc.put_otm3_oi_sum, lotSize)}`;
    const ocSig = `${subtitleTxt}|${sumTxt}|${ocRows.map((r) => `${r.type}:${r.strike}:${r.ltp}:${r.oi}`).join(",")}`;

    if (tbody.dataset.ocSig === ocSig) return;
    tbody.dataset.ocSig = ocSig;

    if (subEl.textContent !== subtitleTxt) subEl.textContent = subtitleTxt;

    if (tbody.children.length !== ocRows.length || tbody.querySelector(".row-no-data")) {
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

    // Terminal 1: Nifty 50 Index Chart & Nifty Option Chain
    const nf = snap.nifty_index;
    if (nf && nf.chart) {
      const sign = nf.pct >= 0 ? "+" : "";
      const cls = nf.pct >= 0 ? "pos" : "neg";
      const subEl = document.getElementById("nifty-subtitle");
      if (subEl) {
        subEl.innerHTML =
          `NIFTY 50 &#8377;${fmtINR(nf.ltp)} <span class="${cls}">${sign}${fmtINR(nf.change)} (${sign}${Number(nf.pct).toFixed(2)}%)</span> (${nf.timeframe})`;
      }
      niftyCtrl.render(`${snap.mode}|NIFTY50`, nf.timeframe, nf.candle_type, nf.chart);
      if (nf.signals && niftySignalOverlay) {
        niftySignalOverlay.setSignals(nf.signals);
      } else if (nf.signals_unchanged && niftySignalOverlay) {
        niftySignalOverlay.scheduleRedraw();
      }
      syncNiftyViewUi(Number(nf.ltp || 0), nf.signals ? nf.signals.view : null);
    }
    if (snap.nifty_option_chain) {
      renderSimpleOptionChain(snap.nifty_option_chain, "NIFTY", "nifty-oc-subtitle", "nifty-oc-body", "nifty-oc-sum");
    }

    const nOpt = snap.nifty_atm_option;
    if (nOpt) {
      const isPut = nOpt.option_type === "PE";
      const tEl = document.getElementById("nifty-opt-title");
      const pCe = document.getElementById("pill-nifty-ce");
      const pPe = document.getElementById("pill-nifty-pe");
      const subEl = document.getElementById("nifty-opt-subtitle");
      if (tEl) tEl.textContent = isPut ? "Nifty ATM Put (PE)" : "Nifty ATM Call (CE)";
      if (pCe) pCe.className = `rule-pill ${!isPut ? "active-ce" : ""}`;
      if (pPe) pPe.className = `rule-pill ${isPut ? "active-pe" : ""}`;
      if (nOpt.has_data === false) {
        if (subEl) subEl.textContent = "NIFTY ATM Option — No Data";
        niftyOptCtrl.showNoData();
      } else {
        niftyOptCtrl.hideNoData();
        const sign = Number(nOpt.pct || 0) >= 0 ? "+" : "";
        const cls = Number(nOpt.pct || 0) >= 0 ? "pos" : "neg";
        const srcTag = nOpt.signal_source === "active"
          ? "ACTIVE"
          : (nOpt.signal_source === "forming"
              ? "FORMING"
              : (nOpt.signal_source === "view_up"
                  ? "VIEW UP"
                  : (nOpt.signal_source === "view_down"
                      ? "VIEW DOWN"
                      : (nOpt.signal_source === "latest" ? "LAST SIG" : "OI BIAS"))));
        const expPart = nOpt.expiry && nOpt.expiry !== "--" ? ` (${nOpt.expiry})` : "";
        if (subEl) {
          subEl.innerHTML =
            `${nOpt.contract_name}${expPart} &#8377;${fmtINR(nOpt.ltp)} <span class="${cls}">(${sign}${Number(nOpt.pct || 0).toFixed(2)}%)</span> (${nOpt.timeframe}) &bull; ${isPut ? "SHORT→PE" : "LONG→CE"} [${srcTag}]`;
        }
        if (nOpt.chart && nOpt.chart.candles && nOpt.chart.candles.length > 0) {
          niftyOptCtrl.render(`${snap.mode}|NIFTY_${nOpt.strike}_${nOpt.option_type}`, nOpt.timeframe, nOpt.candle_type, nOpt.chart);
        }
      }
    }

    // Terminal 2: 2. Searchable All-Indices Bar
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

    const scanPill = document.getElementById("scan-progress-pill");
    if (scanPill && snap.scan_progress) {
      const sc = Number(snap.scan_progress.scanned || 0);
      const tot = Number(snap.scan_progress.total || 0);
      if (tot > 0 && sc < tot) {
        const txt = `Scan ${sc}/${tot}`;
        if (scanPill.textContent !== txt) scanPill.textContent = txt;
        scanPill.classList.remove("hidden");
      } else {
        scanPill.classList.add("hidden");
      }
    }

    // 3. Left Sidebar All Gainer & Loser (supports ultra-slim active_side_rows + HTTP full format)
    const countStars = (list) => {
      let d = 0, s = 0;
      list.forEach((x) => {
        const st = Number(x.stars !== undefined ? x.stars : (x.star ? 1 : 0));
        if (st >= 2) d++;
        else if (st === 1) s++;
      });
      return { total: list.length, double_stars: d, single_stars: s };
    };
    if (snap.gainers_meta) state.lastGainerMeta = snap.gainers_meta;
    if (snap.losers_meta) state.lastLoserMeta = snap.losers_meta;

    if (Array.isArray(snap.active_side_rows)) {
      state.lastActiveRows = snap.active_side_rows;
      renderT2StockList(snap.selected_symbol);
    } else if (Array.isArray(snap.gainers) && Array.isArray(snap.losers)) {
      state.lastGainerMeta = countStars(snap.gainers);
      state.lastLoserMeta = countStars(snap.losers);
      state.lastActiveRows = state.side === "loser" ? snap.losers : snap.gainers;
      renderT2StockList(snap.selected_symbol);
    }

    // 4. Left Big Chart: Stock Spot Price (+ 9:15 EMA+Vol Strategy Badge & Marker)
    const sp = snap.stock_spot;
    const viewSym = (sp && sp.symbol) || snap.selected_symbol || "";
    const viewKey = viewSym ? buildViewCacheKey(viewSym, snap.side || state.side) : "";
    let cachedEntry = viewKey ? (state.stockViewCache.get(viewKey) || { mode: snap.mode }) : null;
    if (sp && sp.chart) {
      applySpotView(snap.mode, sp);
      if (cachedEntry && Array.isArray(sp.chart.candles) && sp.chart.candles.length > 5 && !sp.chart.is_delta) {
        cachedEntry.mode = snap.mode;
        cachedEntry.spot = sp;
      }
    }

    // 5. Right Big Chart: Dynamic ATM Call / Put
    const opt = snap.stock_atm_option;
    if (opt) {
      applyOptView(snap.mode, opt);
      if (cachedEntry && (!opt.symbol || opt.symbol === viewSym)) {
        if (opt.has_data === false || (opt.chart && Array.isArray(opt.chart.candles) && opt.chart.candles.length > 5 && !opt.chart.is_delta)) {
          cachedEntry.mode = snap.mode;
          cachedEntry.opt = opt;
        }
      }
    }

    // 6. Terminal 2 Bottom: Stock Option Chain
    if (snap.stock_option_chain) {
      renderSimpleOptionChain(snap.stock_option_chain, "--", "stock-oc-subtitle", "stock-oc-body", "stock-oc-sum");
      if (cachedEntry && (!snap.stock_option_chain.symbol || snap.stock_option_chain.symbol === viewSym)) {
        cachedEntry.oc = snap.stock_option_chain;
      }
    }

    if (viewKey && cachedEntry && (cachedEntry.spot || cachedEntry.opt || cachedEntry.oc)) {
      touchStockViewCache(viewKey, cachedEntry);
    }
  }

  // Sync OI Unit Toggle (Lakhs vs Lots) across both Option Chain cards
  document.querySelectorAll(".oi-unit-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.oi_unit = btn.dataset.unit === "lots" ? "lots" : "lakhs";
      document.querySelectorAll(".oi-unit-btn").forEach((b) => {
        b.classList.toggle("active", b.dataset.unit === state.oi_unit);
      });
      if (state.lastSnapshot?.stock_option_chain) {
        renderSimpleOptionChain(state.lastSnapshot.stock_option_chain, "--", "stock-oc-subtitle", "stock-oc-body", "stock-oc-sum");
      }
      if (state.lastSnapshot?.nifty_option_chain) {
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
      const emptyEl = document.createElement("div");
      emptyEl.className = "index-empty";
      emptyEl.textContent = `No matching index found for "${queryText}"`;
      idxDropdown.appendChild(emptyEl);
      return;
    }
    idxHighlight = Math.max(0, Math.min(idxHighlight, matches.length - 1));
    matches.forEach((item, i) => {
      const opt = document.createElement("div");
      opt.className = "index-option";
      if (item.name === state.index) opt.classList.add("selected");
      if (i === idxHighlight && item.name !== state.index) opt.classList.add("highlighted");
      opt.dataset.index = item.name;
      const nameSpan = document.createElement("span");
      nameSpan.textContent = item.name || "";
      const metaSpan = document.createElement("span");
      metaSpan.className = "index-option-meta";
      const badgeSpan = document.createElement("span");
      badgeSpan.className = "index-cat-badge";
      badgeSpan.textContent = item.category || "Index";
      const countSpan = document.createElement("span");
      countSpan.textContent = item.count ? `${item.count} stocks` : "";
      metaSpan.appendChild(badgeSpan);
      metaSpan.appendChild(countSpan);
      opt.appendChild(nameSpan);
      opt.appendChild(metaSpan);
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
    cancelHoverTimer();
    clearTimeout(_keyNavTimer);
    state.side = "gainer";
    state.symbol = "";
    pushSelection(true);
  });
  document.getElementById("tab-loser").addEventListener("click", () => {
    cancelHoverTimer();
    clearTimeout(_keyNavTimer);
    state.side = "loser";
    state.symbol = "";
    pushSelection(true);
  });

  function buildQueryParams() {
    return new URLSearchParams({
      terminal: state.terminal === "3" ? "1" : state.terminal,
      index: state.index,
      symbol: state.symbol,
      side: state.side,
      nifty_tf: state.nifty_tf,
      nifty_ct: state.nifty_candle_type,
      nifty_ind: state.nifty_indicators.join(","),
      nifty_opt_tf: state.nifty_opt_tf,
      nifty_opt_ct: state.nifty_opt_candle_type,
      nifty_opt_ind: state.nifty_opt_indicators.join(","),
      nifty_view_dir: state.nifty_view_dir,
      nifty_view_target: String(state.nifty_view_target || 0),
      spot_tf: state.spot_tf,
      opt_tf: state.opt_tf,
      spot_ct: state.spot_candle_type,
      opt_ct: state.opt_candle_type,
      spot_ind: state.spot_indicators.join(","),
      opt_ind: state.opt_indicators.join(","),
    });
  }

  let _gotFirstSnap = false;
  let _renderRaf = null;
  let _pendingSnap = null;
  let _httpFallbackDone = false;

  function scheduleRenderSnapshot(snap) {
    // Render full history frames immediately so delta frames can never overwrite them in same tick
    const hasFullChart =
      (snap.nifty_index?.chart && !snap.nifty_index.chart.is_delta) ||
      (snap.stock_spot?.chart && !snap.stock_spot.chart.is_delta) ||
      (snap.nifty_atm_option?.chart && !snap.nifty_atm_option.chart.is_delta) ||
      (snap.stock_atm_option?.chart && !snap.stock_atm_option.chart.is_delta);
    if (hasFullChart) {
      if (_renderRaf !== null) {
        cancelAnimationFrame(_renderRaf);
        _renderRaf = null;
        _pendingSnap = null;
      }
      renderSnapshot(snap);
      return;
    }
    _pendingSnap = snap;
    if (_renderRaf !== null) return;
    _renderRaf = requestAnimationFrame(() => {
      _renderRaf = null;
      const s = _pendingSnap;
      _pendingSnap = null;
      if (s) renderSnapshot(s);
    });
  }

  function triggerHttpFallback() {
    if (_gotFirstSnap || _httpFallbackDone) return;
    _httpFallbackDone = true;
    fetch(`/api/snapshot?${buildQueryParams().toString()}`)
      .then((r) => r.json())
      .then((snap) => {
        if (!_gotFirstSnap) {
          _gotFirstSnap = true;
          if (snap.selected_symbol) state.symbol = snap.selected_symbol;
          renderSnapshot(snap);
        }
      })
      .catch(() => {});
  }

  function connectWS() {
    const proto = window.location.protocol === "https:" ? "wss:" : "ws:";
    const ws = new WebSocket(`${proto}//${window.location.host}/ws/live?${buildQueryParams().toString()}`);
    state.ws = ws;
    ws.onmessage = (ev) => {
      try {
        const snap = JSON.parse(ev.data);
        if (snap.seq !== undefined && Number(snap.seq) < state.reqSeq) {
          return;
        }
        _gotFirstSnap = true;
        if (snap.selected_symbol) state.symbol = snap.selected_symbol;
        scheduleRenderSnapshot(snap);
      } catch (err) {
        console.error("WS parse error", err);
      }
    };
    ws.onerror = () => triggerHttpFallback();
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

  // Direct single-shot WebSocket startup (no redundant double fetch!)
  connectWS();
  setTimeout(triggerHttpFallback, 2500);
})();
