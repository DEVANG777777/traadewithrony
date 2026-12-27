/* ============================================================================
   Interactive Chart Drawing Tools Engine (Lightweight Charts v4 Overlay)
   Supports: Long Position, Short Position, Price Range
   Anchored to (logical bar index, price) so drawings pan, zoom, and resize
   seamlessly across 2-up, Only Charts, and Full HD views.
   ============================================================================ */
(function () {
  "use strict";

  const TOOL_META = {
    long: { label: "Long Position", hint: "Click on chart to place Entry" },
    short: { label: "Short Position", hint: "Click on chart to place Entry" },
    range: { label: "Price Range", hint: "Click & drag (or click 2 points)" },
  };

  function clamp(val, min, max) {
    return Math.max(min, Math.min(max, val));
  }

  function distToSegment(px, py, x1, y1, x2, y2) {
    const dx = x2 - x1;
    const dy = y2 - y1;
    const lenSq = dx * dx + dy * dy;
    if (lenSq === 0) return Math.hypot(px - x1, py - y1);
    const t = clamp(((px - x1) * dx + (py - y1) * dy) / lenSq, 0, 1);
    return Math.hypot(px - (x1 + t * dx), py - (y1 + t * dy));
  }

  function formatSigned(val, decimals) {
    const sign = val >= 0 ? "+" : "-";
    return `${sign}${Math.abs(val).toFixed(decimals)}`;
  }

  function formatSignedPct(pct) {
    const sign = pct >= 0 ? "+" : "-";
    return `${sign}${Math.abs(pct).toFixed(2)}%`;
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

  function drawPill(ctx, text, centerX, centerY, bgColor, textColor, borderColor, plotW, plotH, fontSize) {
    ctx.save();
    ctx.font = `700 ${fontSize}px Inter, -apple-system, BlinkMacSystemFont, sans-serif`;
    const metrics = ctx.measureText(text);
    const padX = 8;
    const pillW = Math.ceil(metrics.width) + padX * 2;
    const pillH = Math.ceil(fontSize * 1.55) + 4;
    const px = clamp(Math.round(centerX - pillW / 2), 4, Math.max(4, plotW - pillW - 4));
    const py = clamp(Math.round(centerY - pillH / 2), 4, Math.max(4, plotH - pillH - 4));

    drawRoundedRect(ctx, px, py, pillW, pillH, 5);
    ctx.fillStyle = bgColor;
    ctx.fill();
    if (borderColor) {
      ctx.strokeStyle = borderColor;
      ctx.lineWidth = 1;
      ctx.stroke();
    }
    ctx.fillStyle = textColor;
    ctx.textAlign = "center";
    ctx.textBaseline = "middle";
    ctx.fillText(text, px + pillW / 2, py + pillH / 2 + 0.5);
    ctx.restore();
  }

  function drawArrowHead(ctx, x, y, dirY, color) {
    // dirY: -1 points up, +1 points down
    ctx.save();
    ctx.beginPath();
    ctx.moveTo(x, y);
    ctx.lineTo(x - 5, y - dirY * 7);
    ctx.lineTo(x + 5, y - dirY * 7);
    ctx.closePath();
    ctx.fillStyle = color;
    ctx.fill();
    ctx.restore();
  }

  class ChartDrawingManager {
    constructor(cfg) {
      this.containerEl = cfg.containerEl;
      this.chart = cfg.chart;
      this.getSeries = cfg.getSeries;
      this.getDecimals = cfg.getDecimals || (() => 2);
      this.getTotalBars = cfg.getTotalBars || (() => 0);
      this.drawBtn = cfg.drawBtn;
      this.drawMenu = cfg.drawMenu;
      this.modePill = cfg.modePill;
      this.clearBtn = cfg.clearBtn;
      this.onBeforeMenuOpen = cfg.onBeforeMenuOpen || (() => {});
      this.onSelect = cfg.onSelect || (() => {});

      this.store = new Map(); // chartKey -> Array<drawing>
      this.activeKey = "DEFAULT";
      this.mode = null; // null | "long" | "short" | "range"
      this.selectedId = null;
      this.hoveredHandle = null; // { id, handle }
      this.pendingRange = null; // { startLogical, startPrice, endLogical, endPrice, startX, startY }
      this.hoverPreviewPt = null; // { logical, price, x, y }
      this.dragState = null; // { id, handle, startLogical, startPrice, snapshot }
      this.nextId = 1;
      this.rafPending = false;
      this._suppressClick = false;
      this._boundDragMove = null;
      this._boundDragUp = null;

      this._setupCanvas();
      this._setupToolbar();
      this._bindChartEvents();
      this._syncToolbarState();
    }

    _setupCanvas() {
      this.canvas = document.createElement("canvas");
      this.canvas.className = "draw-overlay-canvas";
      this.containerEl.appendChild(this.canvas);
      this.ctx = this.canvas.getContext("2d");

      if (typeof ResizeObserver !== "undefined") {
        this.resizeObserver = new ResizeObserver(() => this.scheduleRedraw());
        this.resizeObserver.observe(this.containerEl);
      }
    }

    _setupToolbar() {
      if (this.drawMenu) {
        this.drawMenu.innerHTML = [
          '<div class="ind-menu-section">Position &amp; Measure Tools</div>',
          '<button class="draw-option" type="button" data-draw-tool="long"><span class="draw-opt-icon draw-long">&#8599;</span><span>Long Position</span></button>',
          '<button class="draw-option" type="button" data-draw-tool="short"><span class="draw-opt-icon draw-short">&#8600;</span><span>Short Position</span></button>',
          '<button class="draw-option" type="button" data-draw-tool="range"><span class="draw-opt-icon draw-range">&#8597;</span><span>Price Range</span></button>',
          '<div class="draw-menu-sep"></div>',
          '<button class="draw-option draw-option-danger" type="button" data-draw-action="delete-selected" disabled><span>&#9003; Delete Selected</span></button>',
          '<button class="draw-option draw-option-danger" type="button" data-draw-action="clear-all"><span>&#128465; Clear Chart Drawings</span></button>',
        ].join("");

        this.drawMenu.addEventListener("click", (e) => {
          e.stopPropagation();
          const toolBtn = e.target.closest("[data-draw-tool]");
          if (toolBtn) {
            const tool = toolBtn.dataset.drawTool;
            this.setMode(this.mode === tool ? null : tool);
            this.closeMenu();
            return;
          }
          const actBtn = e.target.closest("[data-draw-action]");
          if (actBtn) {
            if (actBtn.dataset.drawAction === "delete-selected") {
              this.deleteSelected();
            } else if (actBtn.dataset.drawAction === "clear-all") {
              this.clearAll();
            }
            this.closeMenu();
          }
        });
      }

      if (this.drawBtn) {
        this.drawBtn.addEventListener("click", (e) => {
          e.stopPropagation();
          const willOpen = this.drawMenu ? this.drawMenu.classList.contains("hidden") : false;
          this.onBeforeMenuOpen();
          if (willOpen && this.drawMenu) {
            this._syncToolbarState();
            this.drawMenu.classList.remove("hidden");
            this.drawBtn.classList.add("open");
          }
        });
      }

      if (this.modePill) {
        this.modePill.addEventListener("click", (e) => {
          e.stopPropagation();
          this.setMode(null);
        });
      }

      if (this.clearBtn) {
        this.clearBtn.addEventListener("click", (e) => {
          e.stopPropagation();
          if (this.selectedId) {
            this.deleteSelected();
          } else {
            this.clearAll();
          }
        });
      }
    }

    _bindChartEvents() {
      const timeScale = this.chart.timeScale();
      timeScale.subscribeVisibleLogicalRangeChange(() => this.scheduleRedraw());

      // Dynamic Y-axis drag or wheel rescale can change prices without logicalRangeChange
      this.containerEl.addEventListener("wheel", () => this.scheduleRedraw(), { passive: true });
      this.containerEl.addEventListener(
        "pointermove",
        (e) => {
          if (e.buttons !== 0 && !this.dragState) {
            this.scheduleRedraw();
          }
        },
        true
      );

      this.containerEl.addEventListener("pointerdown", (e) => this._onPointerDown(e), true);
      this.containerEl.addEventListener("pointermove", (e) => this._onPointerMove(e), true);
      this.containerEl.addEventListener("pointerleave", () => {
        if (this.hoverPreviewPt && !this.pendingRange) {
          this.hoverPreviewPt = null;
          this.scheduleRedraw();
        }
        if (!this.dragState && !this.mode) {
          this.containerEl.style.cursor = "";
        }
      });
      this.containerEl.addEventListener(
        "click",
        (e) => {
          if (this._suppressClick) {
            this._suppressClick = false;
            e.preventDefault();
            e.stopPropagation();
          }
        },
        true
      );
    }

    closeMenu() {
      if (this.drawMenu) this.drawMenu.classList.add("hidden");
      if (this.drawBtn) this.drawBtn.classList.remove("open");
    }

    setChartKey(key) {
      const nextKey = String(key || "DEFAULT");
      if (this.activeKey === nextKey) return;
      this.activeKey = nextKey;
      this.selectedId = null;
      this.pendingRange = null;
      this.dragState = null;
      this.hoveredHandle = null;
      this._syncToolbarState();
      this.redraw();
    }

    _getList(create = false) {
      let arr = this.store.get(this.activeKey);
      if (!arr && create) {
        arr = [];
        this.store.set(this.activeKey, arr);
      }
      return arr || [];
    }

    setMode(mode) {
      const valid = mode && TOOL_META[mode] ? mode : null;
      this.mode = valid;
      this.pendingRange = null;
      this.hoverPreviewPt = null;
      if (valid) {
        this.selectedId = null;
        this.containerEl.style.cursor = "crosshair";
      } else {
        this.containerEl.style.cursor = "";
      }
      this._syncToolbarState();
      this.scheduleRedraw();
    }

    clearSelection() {
      if (this.selectedId === null) return;
      this.selectedId = null;
      this._syncToolbarState();
      this.redraw();
    }

    deleteSelected() {
      if (!this.selectedId) return false;
      const list = this._getList(false);
      const idx = list.findIndex((d) => d.id === this.selectedId);
      if (idx === -1) return false;
      list.splice(idx, 1);
      this.selectedId = null;
      this.hoveredHandle = null;
      this._syncToolbarState();
      this.redraw();
      return true;
    }

    clearAll() {
      const list = this._getList(false);
      if (!list.length && !this.pendingRange && !this.mode) return;
      this.store.set(this.activeKey, []);
      this.selectedId = null;
      this.pendingRange = null;
      this.hoveredHandle = null;
      this.setMode(null);
      this._syncToolbarState();
      this.redraw();
    }

    handleKeyDown(e) {
      if (e.key === "Escape") {
        if (this.pendingRange) {
          this.pendingRange = null;
          this.scheduleRedraw();
          return true;
        }
        if (this.mode) {
          this.setMode(null);
          return true;
        }
        if (this.selectedId) {
          this.selectedId = null;
          this._syncToolbarState();
          this.redraw();
          return true;
        }
      } else if (e.key === "Delete" || e.key === "Backspace") {
        const tag = (e.target && e.target.tagName) || "";
        if (tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT") return false;
        if (this.selectedId) {
          e.preventDefault();
          return this.deleteSelected();
        }
      }
      return false;
    }

    _syncToolbarState() {
      const count = this._getList(false).length;
      if (this.drawBtn) {
        this.drawBtn.classList.toggle("active", Boolean(this.mode));
        const countBadge = count > 0 ? ` (${count})` : "";
        const prefix = this.mode ? TOOL_META[this.mode].label : `Draw${countBadge}`;
        this.drawBtn.innerHTML = `&#9998; ${prefix} &#9662;`;
      }
      if (this.drawMenu) {
        this.drawMenu.querySelectorAll("[data-draw-tool]").forEach((btn) => {
          btn.classList.toggle("selected", btn.dataset.drawTool === this.mode);
        });
        const delBtn = this.drawMenu.querySelector('[data-draw-action="delete-selected"]');
        if (delBtn) delBtn.disabled = !this.selectedId;
        const clrBtn = this.drawMenu.querySelector('[data-draw-action="clear-all"]');
        if (clrBtn) clrBtn.disabled = count === 0;
      }
      if (this.modePill) {
        if (this.mode) {
          const meta = TOOL_META[this.mode];
          this.modePill.textContent = `${meta.hint} ✕`;
          this.modePill.classList.remove("hidden");
        } else {
          this.modePill.classList.add("hidden");
        }
      }
      if (this.clearBtn) {
        if (count > 0) {
          this.clearBtn.classList.remove("hidden");
          this.clearBtn.textContent = this.selectedId ? "✕ Del" : "🗑 Clear";
          this.clearBtn.title = this.selectedId
            ? "Delete selected drawing (Del)"
            : "Clear all drawings on this chart";
        } else {
          this.clearBtn.classList.add("hidden");
        }
      }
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

    _eventToPoint(e) {
      const series = this.getSeries();
      if (!series) return null;
      const rect = this.containerEl.getBoundingClientRect();
      const x = e.clientX - rect.left;
      const y = e.clientY - rect.top;
      const { plotW, plotH } = this._getPlotMetrics();
      if (x < 0 || y < 0 || x > plotW || y > plotH) {
        return { insidePlot: false, x, y, logical: null, price: null };
      }
      const ts = this.chart.timeScale();
      const logical = ts.coordinateToLogical(x);
      const price = series.coordinateToPrice(y);
      return {
        insidePlot: logical !== null && price !== null && Number.isFinite(price),
        x,
        y,
        logical,
        price,
      };
    }

    _eventToUnclampedPoint(e) {
      const series = this.getSeries();
      if (!series) return null;
      const rect = this.containerEl.getBoundingClientRect();
      const { plotW, plotH } = this._getPlotMetrics();
      const x = clamp(e.clientX - rect.left, 0, Math.max(1, plotW));
      const y = clamp(e.clientY - rect.top, 0, Math.max(1, plotH));
      const logical = this.chart.timeScale().coordinateToLogical(x);
      const price = series.coordinateToPrice(y);
      if (logical === null || price === null || !Number.isFinite(price)) return null;
      return { x, y, logical, price };
    }

    _computeDefaultRisk(entryPrice, plotH) {
      const series = this.getSeries();
      if (series && plotH > 20) {
        const topP = series.coordinateToPrice(8);
        const botP = series.coordinateToPrice(plotH - 8);
        if (topP !== null && botP !== null && Math.abs(topP - botP) > 0) {
          return Math.max(Math.abs(topP - botP) * 0.14, entryPrice * 0.0015, 0.05);
        }
      }
      return Math.max(entryPrice * 0.005, 0.05);
    }

    _drawingToScreen(d) {
      const series = this.getSeries();
      if (!series) return null;
      const ts = this.chart.timeScale();

      if (d.type === "long" || d.type === "short") {
        const x1 = ts.logicalToCoordinate(d.startLogical);
        const x2 = ts.logicalToCoordinate(d.endLogical);
        const yEntry = series.priceToCoordinate(d.entryPrice);
        const yTarget = series.priceToCoordinate(d.targetPrice);
        const yStop = series.priceToCoordinate(d.stopPrice);
        if (x1 === null || x2 === null || yEntry === null || yTarget === null || yStop === null) {
          return null;
        }
        const left = Math.min(x1, x2);
        const right = Math.max(left + 12, Math.max(x1, x2));
        const topY = Math.min(yTarget, yStop, yEntry);
        const botY = Math.max(yTarget, yStop, yEntry);
        const midX = (left + right) / 2;
        const tpMidY = (yEntry + yTarget) / 2;
        return {
          kind: d.type,
          left,
          right,
          midX,
          x1,
          x2,
          yEntry,
          yTarget,
          yStop,
          topY,
          botY,
          handles: [
            { name: "target", x: midX, y: yTarget, cursor: "ns-resize" },
            { name: "stop", x: midX, y: yStop, cursor: "ns-resize" },
            { name: "left", x: left, y: tpMidY, cursor: "ew-resize" },
            { name: "right", x: right, y: tpMidY, cursor: "ew-resize" },
          ],
        };
      }

      if (d.type === "range") {
        const x1 = ts.logicalToCoordinate(d.startLogical);
        const x2 = ts.logicalToCoordinate(d.endLogical);
        const y1 = series.priceToCoordinate(d.startPrice);
        const y2 = series.priceToCoordinate(d.endPrice);
        if (x1 === null || x2 === null || y1 === null || y2 === null) {
          return null;
        }
        return {
          kind: "range",
          x1,
          x2,
          y1,
          y2,
          left: Math.min(x1, x2),
          right: Math.max(x1, x2),
          topY: Math.min(y1, y2),
          botY: Math.max(y1, y2),
          midX: (x1 + x2) / 2,
          midY: (y1 + y2) / 2,
          handles: [
            { name: "p1", x: x1, y: y1, cursor: "nwse-resize" },
            { name: "p2", x: x2, y: y2, cursor: "nwse-resize" },
            { name: "p1x_p2y", x: x1, y: y2, cursor: "nesw-resize" },
            { name: "p2x_p1y", x: x2, y: y1, cursor: "nesw-resize" },
          ],
        };
      }
      return null;
    }

    _hitTest(px, py) {
      const list = this._getList(false);
      // Iterate in reverse render order so topmost drawing wins
      for (let i = list.length - 1; i >= 0; i--) {
        const d = list[i];
        const scr = this._drawingToScreen(d);
        if (!scr) continue;

        // 1. Check handles first (8px hit radius)
        for (const h of scr.handles) {
          if (Math.hypot(px - h.x, py - h.y) <= 9) {
            return { id: d.id, handle: h.name, cursor: h.cursor };
          }
        }

        // 2. Check key horizontal edges for Position tools
        if (scr.kind === "long" || scr.kind === "short") {
          if (px >= scr.left - 4 && px <= scr.right + 4) {
            if (Math.abs(py - scr.yTarget) <= 6) {
              return { id: d.id, handle: "target", cursor: "ns-resize" };
            }
            if (Math.abs(py - scr.yStop) <= 6) {
              return { id: d.id, handle: "stop", cursor: "ns-resize" };
            }
            if (Math.abs(py - scr.yEntry) <= 6) {
              return { id: d.id, handle: "entry", cursor: "ns-resize" };
            }
            if (py >= scr.topY && py <= scr.botY) {
              if (Math.abs(px - scr.left) <= 6) return { id: d.id, handle: "left", cursor: "ew-resize" };
              if (Math.abs(px - scr.right) <= 6) return { id: d.id, handle: "right", cursor: "ew-resize" };
              return { id: d.id, handle: "body", cursor: "grab" };
            }
          }
        } else if (scr.kind === "range") {
          if (px >= scr.left - 5 && px <= scr.right + 5 && py >= scr.topY - 5 && py <= scr.botY + 5) {
            const onLeft = Math.abs(px - scr.x1) <= 6;
            const onRight = Math.abs(px - scr.x2) <= 6;
            const onTop = Math.abs(py - scr.y1) <= 6;
            const onBot = Math.abs(py - scr.y2) <= 6;
            if (onLeft && onTop) return { id: d.id, handle: "p1", cursor: "nwse-resize" };
            if (onRight && onBot) return { id: d.id, handle: "p2", cursor: "nwse-resize" };
            if (Math.abs(py - scr.y1) <= 6) return { id: d.id, handle: "y1", cursor: "ns-resize" };
            if (Math.abs(py - scr.y2) <= 6) return { id: d.id, handle: "y2", cursor: "ns-resize" };
            if (distToSegment(px, py, scr.midX, scr.y1, scr.midX, scr.y2) <= 8) {
              return { id: d.id, handle: "body", cursor: "grab" };
            }
            return { id: d.id, handle: "body", cursor: "grab" };
          }
        }
      }
      return null;
    }

    _onPointerDown(e) {
      if (e.button !== 0) return;
      const pt = this._eventToPoint(e);
      if (!pt || !pt.insidePlot) return;

      // Active placement mode
      if (this.mode) {
        e.preventDefault();
        e.stopPropagation();
        this._suppressClick = true;

        if (this.mode === "long" || this.mode === "short") {
          const { plotH } = this._getPlotMetrics();
          const risk = this._computeDefaultRisk(pt.price, plotH);
          const isLong = this.mode === "long";
          const drawing = {
            id: `drw_${this.nextId++}`,
            type: this.mode,
            startLogical: pt.logical,
            endLogical: pt.logical + 20,
            entryPrice: pt.price,
            targetPrice: isLong ? pt.price + 2 * risk : Math.max(0.05, pt.price - 2 * risk),
            stopPrice: isLong ? Math.max(0.05, pt.price - risk) : pt.price + risk,
          };
          this._getList(true).push(drawing);
          this.selectedId = drawing.id;
          this.onSelect(this);
          this.setMode(null);
          this.redraw();
          return;
        }

        if (this.mode === "range") {
          if (!this.pendingRange) {
            this.pendingRange = {
              startLogical: pt.logical,
              startPrice: pt.price,
              endLogical: pt.logical,
              endPrice: pt.price,
              startX: pt.x,
              startY: pt.y,
            };
            this._attachDragListeners();
            this.scheduleRedraw();
          } else {
            this.pendingRange.endLogical = pt.logical;
            this.pendingRange.endPrice = pt.price;
            this._commitPendingRange();
          }
          return;
        }
      }

      // Check existing drawings for handle drag / select
      const hit = this._hitTest(pt.x, pt.y);
      if (hit) {
        e.preventDefault();
        e.stopPropagation();
        this._suppressClick = true;
        const d = this._getList(false).find((item) => item.id === hit.id);
        if (!d) return;
        this.selectedId = d.id;
        this.onSelect(this);
        this.dragState = {
          id: d.id,
          handle: hit.handle,
          startLogical: pt.logical,
          startPrice: pt.price,
          snapshot: { ...d },
        };
        this.containerEl.style.cursor = hit.handle === "body" ? "grabbing" : hit.cursor;
        this._attachDragListeners();
        this._syncToolbarState();
        this.redraw();
        return;
      }

      // Clicked empty chart space: deselect cleanly without blocking pan/zoom
      if (this.selectedId !== null) {
        this.selectedId = null;
        this._syncToolbarState();
        this.redraw();
      }
    }

    _attachDragListeners() {
      this._detachDragListeners();
      this._boundDragMove = (ev) => this._onGlobalPointerMove(ev);
      this._boundDragUp = (ev) => this._onGlobalPointerUp(ev);
      window.addEventListener("pointermove", this._boundDragMove, true);
      window.addEventListener("pointerup", this._boundDragUp, true);
    }

    _detachDragListeners() {
      if (this._boundDragMove) {
        window.removeEventListener("pointermove", this._boundDragMove, true);
        this._boundDragMove = null;
      }
      if (this._boundDragUp) {
        window.removeEventListener("pointerup", this._boundDragUp, true);
        this._boundDragUp = null;
      }
    }

    _onGlobalPointerMove(e) {
      if (this.pendingRange) {
        const pt = this._eventToUnclampedPoint(e);
        if (pt) {
          this.pendingRange.endLogical = pt.logical;
          this.pendingRange.endPrice = pt.price;
          this.scheduleRedraw();
        }
        return;
      }
      if (!this.dragState) return;
      e.stopPropagation();
      const pt = this._eventToUnclampedPoint(e);
      if (!pt) return;
      const d = this._getList(false).find((item) => item.id === this.dragState.id);
      if (!d) return;

      const snap = this.dragState.snapshot;
      const dLogical = pt.logical - this.dragState.startLogical;
      const dPrice = pt.price - this.dragState.startPrice;
      const minGap = Math.max(snap.entryPrice ? snap.entryPrice * 0.0005 : 0.05, 0.05);

      if (d.type === "long" || d.type === "short") {
        const isLong = d.type === "long";
        switch (this.dragState.handle) {
          case "body":
            d.startLogical = snap.startLogical + dLogical;
            d.endLogical = snap.endLogical + dLogical;
            d.entryPrice = Math.max(0.05, snap.entryPrice + dPrice);
            d.targetPrice = Math.max(0.05, snap.targetPrice + dPrice);
            d.stopPrice = Math.max(0.05, snap.stopPrice + dPrice);
            break;
          case "target":
            d.targetPrice = isLong
              ? Math.max(d.entryPrice + minGap, pt.price)
              : Math.min(d.entryPrice - minGap, Math.max(0.05, pt.price));
            break;
          case "stop":
            d.stopPrice = isLong
              ? Math.min(d.entryPrice - minGap, Math.max(0.05, pt.price))
              : Math.max(d.entryPrice + minGap, pt.price);
            break;
          case "entry":
            d.entryPrice = isLong
              ? clamp(pt.price, d.stopPrice + minGap, d.targetPrice - minGap)
              : clamp(pt.price, d.targetPrice + minGap, d.stopPrice - minGap);
            break;
          case "left": {
            const rightBound = Math.max(snap.startLogical, snap.endLogical);
            d.startLogical = Math.min(rightBound - 2, pt.logical);
            d.endLogical = rightBound;
            break;
          }
          case "right": {
            const leftBound = Math.min(snap.startLogical, snap.endLogical);
            d.startLogical = leftBound;
            d.endLogical = Math.max(leftBound + 2, pt.logical);
            break;
          }
        }
      } else if (d.type === "range") {
        switch (this.dragState.handle) {
          case "body":
            d.startLogical = snap.startLogical + dLogical;
            d.endLogical = snap.endLogical + dLogical;
            d.startPrice = Math.max(0.05, snap.startPrice + dPrice);
            d.endPrice = Math.max(0.05, snap.endPrice + dPrice);
            break;
          case "p1":
            d.startLogical = pt.logical;
            d.startPrice = Math.max(0.05, pt.price);
            break;
          case "p2":
            d.endLogical = pt.logical;
            d.endPrice = Math.max(0.05, pt.price);
            break;
          case "p1x_p2y":
            d.startLogical = pt.logical;
            d.endPrice = Math.max(0.05, pt.price);
            break;
          case "p2x_p1y":
            d.endLogical = pt.logical;
            d.startPrice = Math.max(0.05, pt.price);
            break;
          case "y1":
            d.startPrice = Math.max(0.05, pt.price);
            break;
          case "y2":
            d.endPrice = Math.max(0.05, pt.price);
            break;
        }
      }

      this.scheduleRedraw();
    }

    _onGlobalPointerUp(e) {
      if (this.pendingRange) {
        const pt = this._eventToUnclampedPoint(e);
        if (pt) {
          const dist = Math.hypot(pt.x - this.pendingRange.startX, pt.y - this.pendingRange.startY);
          if (dist >= 10) {
            this.pendingRange.endLogical = pt.logical;
            this.pendingRange.endPrice = pt.price;
            this._commitPendingRange();
          }
        }
        return;
      }
      if (this.dragState) {
        this.dragState = null;
        this._detachDragListeners();
        this.containerEl.style.cursor = "";
        this.redraw();
      }
    }

    _commitPendingRange() {
      if (!this.pendingRange) return;
      const pr = this.pendingRange;
      this.pendingRange = null;
      this._detachDragListeners();
      // Give stationary double-clicks a small visible default span if zero movement
      const endLogical =
        Math.abs(pr.endLogical - pr.startLogical) < 0.25 ? pr.startLogical + 8 : pr.endLogical;
      const drawing = {
        id: `drw_${this.nextId++}`,
        type: "range",
        startLogical: pr.startLogical,
        endLogical,
        startPrice: pr.startPrice,
        endPrice: pr.endPrice,
      };
      this._getList(true).push(drawing);
      this.selectedId = drawing.id;
      this.onSelect(this);
      this.setMode(null);
      this.redraw();
    }

    _onPointerMove(e) {
      if (this.dragState) return;
      const list = this._getList(false);
      if (!this.mode && list.length === 0) return;

      const pt = this._eventToPoint(e);
      if (!pt || !pt.insidePlot) {
        if (this.hoverPreviewPt) {
          this.hoverPreviewPt = null;
          this.scheduleRedraw();
        }
        return;
      }

      if (this.mode) {
        this.containerEl.style.cursor = "crosshair";
        if (!this.pendingRange) {
          this.hoverPreviewPt = pt;
          this.scheduleRedraw();
        }
        return;
      }

      const hit = this._hitTest(pt.x, pt.y);
      const nextHandle = hit ? { id: hit.id, handle: hit.handle } : null;
      const changed =
        (nextHandle && !this.hoveredHandle) ||
        (!nextHandle && this.hoveredHandle) ||
        (nextHandle &&
          this.hoveredHandle &&
          (nextHandle.id !== this.hoveredHandle.id || nextHandle.handle !== this.hoveredHandle.handle));

      this.hoveredHandle = nextHandle;
      this.containerEl.style.cursor = hit ? hit.cursor : "";
      if (changed) this.scheduleRedraw();
    }

    scheduleRedraw() {
      if (this.rafPending) return;
      this.rafPending = true;
      requestAnimationFrame(() => {
        this.rafPending = false;
        this.redraw();
      });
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

      const list = this._getList(false);
      if (list.length === 0 && !this.pendingRange && !this.hoverPreviewPt) return;

      ctx.save();
      ctx.beginPath();
      ctx.rect(0, 0, plotW, plotH);
      ctx.clip();

      const decimals = this.getDecimals();
      const isHd =
        Boolean(this.containerEl.closest(".panel-card.hd-expanded")) ||
        document.body.classList.contains("charts-only-mode");
      const fontSize = isHd ? 12 : 11;

      for (const d of list) {
        const isSelected = d.id === this.selectedId;
        const isHovered = this.hoveredHandle && this.hoveredHandle.id === d.id;
        if (d.type === "long" || d.type === "short") {
          this._renderPosition(ctx, d, isSelected, isHovered, plotW, plotH, decimals, fontSize);
        } else if (d.type === "range") {
          this._renderRange(ctx, d, isSelected, isHovered, plotW, plotH, decimals, fontSize);
        }
      }

      if (this.pendingRange) {
        this._renderRange(ctx, this.pendingRange, true, false, plotW, plotH, decimals, fontSize, true);
      } else if (this.mode && this.hoverPreviewPt && (this.mode === "long" || this.mode === "short")) {
        const risk = this._computeDefaultRisk(this.hoverPreviewPt.price, plotH);
        const isLong = this.mode === "long";
        const ghost = {
          type: this.mode,
          startLogical: this.hoverPreviewPt.logical,
          endLogical: this.hoverPreviewPt.logical + 20,
          entryPrice: this.hoverPreviewPt.price,
          targetPrice: isLong ? this.hoverPreviewPt.price + 2 * risk : Math.max(0.05, this.hoverPreviewPt.price - 2 * risk),
          stopPrice: isLong ? Math.max(0.05, this.hoverPreviewPt.price - risk) : this.hoverPreviewPt.price + risk,
        };
        ctx.save();
        ctx.globalAlpha = 0.45;
        this._renderPosition(ctx, ghost, false, false, plotW, plotH, decimals, fontSize);
        ctx.restore();
      }

      ctx.restore();
    }

    _renderPosition(ctx, d, isSelected, isHovered, plotW, plotH, decimals, fontSize) {
      const scr = this._drawingToScreen(d);
      if (!scr) return;

      const boxW = scr.right - scr.left;
      const tpTop = Math.min(scr.yEntry, scr.yTarget);
      const tpH = Math.abs(scr.yTarget - scr.yEntry);
      const slTop = Math.min(scr.yEntry, scr.yStop);
      const slH = Math.abs(scr.yStop - scr.yEntry);

      // Profit Zone (Teal/Green)
      ctx.fillStyle = "rgba(8, 153, 129, 0.18)";
      ctx.fillRect(scr.left, tpTop, boxW, tpH);
      ctx.strokeStyle = isSelected ? "#089981" : "rgba(8, 153, 129, 0.72)";
      ctx.lineWidth = isSelected ? 1.6 : 1;
      ctx.strokeRect(scr.left, tpTop, boxW, tpH);

      // Stop Zone (Red)
      ctx.fillStyle = "rgba(242, 54, 69, 0.18)";
      ctx.fillRect(scr.left, slTop, boxW, slH);
      ctx.strokeStyle = isSelected ? "#f23645" : "rgba(242, 54, 69, 0.72)";
      ctx.lineWidth = isSelected ? 1.6 : 1;
      ctx.strokeRect(scr.left, slTop, boxW, slH);

      // Entry Line
      ctx.save();
      ctx.beginPath();
      ctx.moveTo(scr.left, scr.yEntry);
      ctx.lineTo(scr.right, scr.yEntry);
      ctx.strokeStyle = isSelected ? "#1d4ed8" : "#475569";
      ctx.lineWidth = isSelected ? 2 : 1.5;
      ctx.stroke();
      ctx.restore();

      // Metrics calculation
      const reward = Math.abs(d.targetPrice - d.entryPrice);
      const risk = Math.abs(d.entryPrice - d.stopPrice);
      const rr = risk > 0 ? reward / risk : 0;
      const tpPct = d.entryPrice > 0 ? (reward / d.entryPrice) * 100 : 0;
      const slPct = d.entryPrice > 0 ? (risk / d.entryPrice) * 100 : 0;
      const isLong = d.type === "long";

      const tpText = `Target: ${d.targetPrice.toFixed(decimals)} (${formatSigned(isLong ? reward : -reward, decimals)} | +${tpPct.toFixed(2)}%)`;
      const slText = `Stop: ${d.stopPrice.toFixed(decimals)} (${formatSigned(isLong ? -risk : risk, decimals)} | -${slPct.toFixed(2)}%)`;
      const entryLabel = `${isLong ? "LONG" : "SHORT"} \u20B9${d.entryPrice.toFixed(decimals)}  |  R:R 1 : ${rr.toFixed(2)}`;

      const tpBannerY = isLong ? scr.yTarget - 14 : scr.yTarget + 14;
      const slBannerY = isLong ? scr.yStop + 14 : scr.yStop - 14;

      drawPill(ctx, tpText, scr.midX, tpBannerY, "#089981", "#ffffff", "#047857", plotW, plotH, fontSize);
      drawPill(ctx, entryLabel, scr.midX, scr.yEntry, "#1e293b", "#ffffff", "#2962ff", plotW, plotH, fontSize);
      drawPill(ctx, slText, scr.midX, slBannerY, "#f23645", "#ffffff", "#b91c1c", plotW, plotH, fontSize);

      if (isSelected || isHovered) {
        this._drawHandles(ctx, scr.handles);
      }
    }

    _renderRange(ctx, d, isSelected, isHovered, plotW, plotH, decimals, fontSize, isDraft = false) {
      const scr = this._drawingToScreen(d);
      if (!scr) return;

      const diff = d.endPrice - d.startPrice;
      const isUp = diff >= 0;
      const color = isUp ? "#089981" : "#f23645";
      const fill = isUp ? "rgba(8, 153, 129, 0.14)" : "rgba(242, 54, 69, 0.14)";
      const border = isUp ? "rgba(8, 153, 129, 0.78)" : "rgba(242, 54, 69, 0.78)";

      const boxW = Math.max(2, scr.right - scr.left);
      const boxH = Math.max(2, scr.botY - scr.topY);

      ctx.save();
      ctx.fillStyle = fill;
      ctx.fillRect(scr.left, scr.topY, boxW, boxH);

      if (isDraft) ctx.setLineDash([5, 4]);
      ctx.strokeStyle = isSelected ? color : border;
      ctx.lineWidth = isSelected ? 1.6 : 1.1;
      ctx.strokeRect(scr.left, scr.topY, boxW, boxH);
      ctx.setLineDash([]);

      // Vertical price measurement arrow at midX
      ctx.beginPath();
      ctx.moveTo(scr.midX, scr.y1);
      ctx.lineTo(scr.midX, scr.y2);
      ctx.strokeStyle = color;
      ctx.lineWidth = 1.6;
      ctx.stroke();

      if (Math.abs(scr.y2 - scr.y1) > 10) {
        drawArrowHead(ctx, scr.midX, scr.y2, scr.y2 < scr.y1 ? -1 : 1, color);
      }

      // Horizontal span line at midY
      if (boxW > 14) {
        ctx.beginPath();
        ctx.moveTo(scr.left, scr.midY);
        ctx.lineTo(scr.right, scr.midY);
        ctx.strokeStyle = isUp ? "rgba(8, 153, 129, 0.45)" : "rgba(242, 54, 69, 0.45)";
        ctx.lineWidth = 1;
        ctx.setLineDash([3, 3]);
        ctx.stroke();
        ctx.setLineDash([]);
      }
      ctx.restore();

      const pct = d.startPrice > 0 ? (diff / d.startPrice) * 100 : 0;
      const barSpan = Math.max(1, Math.round(Math.abs(d.endLogical - d.startLogical)) + 1);
      const label = `${formatSigned(diff, decimals)} (${formatSignedPct(pct)})  •  ${barSpan} bars`;

      const pillY = scr.y2 <= scr.y1 ? scr.topY - 15 : scr.botY + 15;
      drawPill(ctx, label, scr.midX, pillY, color, "#ffffff", null, plotW, plotH, fontSize);

      if (isSelected || isHovered) {
        this._drawHandles(ctx, scr.handles);
      }
    }

    _drawHandles(ctx, handles) {
      ctx.save();
      for (const h of handles) {
        const isHot = this.hoveredHandle && this.hoveredHandle.handle === h.name;
        const r = isHot ? 6 : 4.5;
        ctx.beginPath();
        ctx.arc(h.x, h.y, r, 0, Math.PI * 2);
        ctx.fillStyle = "#ffffff";
        ctx.fill();
        ctx.strokeStyle = "#2962ff";
        ctx.lineWidth = 2;
        ctx.stroke();
      }
      ctx.restore();
    }
  }

  window.ChartDrawingManager = ChartDrawingManager;
})();
