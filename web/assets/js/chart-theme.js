/* ============================================================
   Smart Campus V2G — shared Chart.js plot template
   ------------------------------------------------------------
   ONE place that defines how every plot on the site looks. The
   reference is the /control/ consigne plot: hairline curves, no
   point markers, a soft area fade under the leading series,
   horizontal-only gridlines, a firm baseline at 0 and a compact
   line-style legend at the bottom.

   Loaded (after chart.umd.min.js, before the page script) by:
     index.html      → assets/js/live.js        (24 h landing chart)
     monitoring/     → assets/js/monitoring.js  (timeseries / multiseries / balance)

   Public API
     SC_CHART.colors                      categorical palette (brand order)
     SC_CHART.initDefaults()              global Chart.js defaults (idempotent)
     SC_CHART.alpha(color, a)             hex → rgba
     SC_CHART.areaFill(color, axis?, s?)  scriptable gradient, faded at the baseline
     SC_CHART.line(opts)                  dataset defaults for a curve
                                          (dataset.scUnit / .scName feed the tooltip)
     SC_CHART.scales(opts)                x / y / y2 axis defaults
     SC_CHART.legend(opts)                bottom line-style legend
     SC_CHART.tooltip(opts)               dark compact tooltip (unit-aware)
     SC_CHART.options(opts)               a complete `options` object
     SC_CHART.zeroLine                    plugin: firm rule at y = 0
   ============================================================ */

const SC_CHART = (() => {
  /* Brand palette, in the order the /control/ plot uses it:
     deep blue (measured) → teal (setpoint) → solar (SoC) → slate → brick. */
  const colors = ["#0b3c5d", "#2a9d8f", "#e9a23b", "#5b7c99", "#c0563b"];

  const ink = "#1c2733";
  const inkSoft = "#5b7c99";
  const gridLine = "rgba(16,32,48,.07)";
  const zeroLine = "rgba(16,32,48,.25)";

  const FONT_FALLBACK =
    '"Segoe UI", system-ui, -apple-system, Roboto, Helvetica, Arial, sans-serif';

  function fontFamily() {
    try {
      return getComputedStyle(document.body).fontFamily || FONT_FALLBACK;
    } catch (e) {
      return FONT_FALLBACK;
    }
  }

  /** #rrggbb (or #rrggbbaa — alpha dropped) → rgba(). Non-hex passes through. */
  function alpha(color, a) {
    const m = /^#([0-9a-f]{6})[0-9a-f]{0,2}$/i.exec(String(color).trim());
    if (!m) return color;
    const n = parseInt(m[1], 16);
    return `rgba(${(n >> 16) & 255},${(n >> 8) & 255},${n & 255},${a})`;
  }

  /**
   * Area fill that fades out at the baseline instead of at the bottom of the
   * canvas: intensity grows with |value|, so a signed series (Ambibox
   * − charge / + discharge) reads symmetrically around 0 rather than having
   * its negative half rendered almost invisible.
   */
  function areaFill(color, axis = "y", strength = 0.26) {
    return (context) => {
      const chart = context.chart;
      const area = chart.chartArea;
      const scale = chart.scales && chart.scales[axis];
      const flat = alpha(color, strength * 0.5);
      if (!area || !scale) return flat;
      const h = area.bottom - area.top;
      if (h <= 0) return flat;
      const g = chart.ctx.createLinearGradient(0, area.top, 0, area.bottom);
      const strong = alpha(color, strength);
      const faint = alpha(color, 0.015);
      const zero = (scale.getPixelForValue(0) - area.top) / h;
      if (!(zero > 0.03)) {            // all-negative series: baseline on top
        g.addColorStop(0, faint);
        g.addColorStop(1, strong);
      } else if (zero > 0.97) {        // all-positive series: baseline at bottom
        g.addColorStop(0, strong);
        g.addColorStop(1, faint);
      } else {                         // signed series: fade towards the baseline
        g.addColorStop(0, strong);
        g.addColorStop(Math.max(0, zero - 0.002), faint);
        g.addColorStop(Math.min(1, zero + 0.002), faint);
        g.addColorStop(1, strong);
      }
      return g;
    };
  }

  /** Firm rule at y = 0 — only drawn when the series actually cross it. */
  const zeroLinePlugin = {
    id: "scZeroLine",
    beforeDatasetsDraw(chart, args, opts) {
      const scale = chart.scales[(opts && opts.axis) || "y"];
      if (!scale || scale.min >= 0 || scale.max <= 0) return;
      const y = scale.getPixelForValue(0);
      const c = chart.ctx;
      c.save();
      c.beginPath();
      c.moveTo(chart.chartArea.left, y);
      c.lineTo(chart.chartArea.right, y);
      c.lineWidth = 1;
      c.strokeStyle = zeroLine;
      c.stroke();
      c.restore();
    },
  };

  let _defaultsDone = false;
  function initDefaults() {
    if (_defaultsDone || typeof Chart === "undefined") return;
    _defaultsDone = true;
    Chart.defaults.font.family = fontFamily();
    Chart.defaults.font.size = 11;
    Chart.defaults.color = inkSoft;
    Chart.defaults.elements.line.borderCapStyle = "round";
    Chart.defaults.elements.line.borderJoinStyle = "round";
    Chart.defaults.elements.point.hitRadius = 8;
    Chart.defaults.animation.duration = 350;
    // No fade-in on the gradient fills (they are recomputed on every draw).
    if (Chart.defaults.animations) Chart.defaults.animations.colors = false;
  }

  /**
   * Dataset defaults for one curve.
   *   { color, axis?, fill?, dashed?, stepped?, strong?, unit? }
   * `fill: true` adds the baseline-faded gradient; `strong` thickens the line
   * (overlay series such as the building demand in the balance plot).
   */
  function line(opts = {}) {
    const color = opts.color || colors[0];
    const axis = opts.axis || "y";
    const ds = {
      borderColor: color,
      // Not filled → keep the solid colour: it is what the legend swatch and
      // the tooltip colour box are drawn from.
      backgroundColor: opts.fill ? areaFill(color, axis, opts.strength) : color,
      borderWidth: opts.strong ? 2.4 : opts.dashed ? 1.4 : 1.8,
      pointRadius: 0,
      pointHoverRadius: 3.5,
      pointHoverBorderWidth: 0,
      pointHoverBackgroundColor: color,
      fill: opts.fill ? "origin" : false,
      yAxisID: axis,
      scUnit: opts.unit || "",
    };
    if (opts.stepped) ds.stepped = "after";
    else ds.cubicInterpolationMode = "monotone";   // smooth, never overshoots
    if (opts.dashed) ds.borderDash = Array.isArray(opts.dashed) ? opts.dashed : [5, 4];
    return ds;
  }

  const axisTitle = (text) => ({
    display: !!text,
    text: text,
    color: inkSoft,
    font: { size: 11 },
    padding: { bottom: 4, top: 4 },
  });

  const numTick = (v) =>
    Number(v).toLocaleString("fr-BE", { maximumFractionDigits: 1 });

  /** x / y (+ optional right-hand y2, 0–100 %) axis defaults. */
  function scales(opts = {}) {
    const s = {
      x: {
        grid: { display: false },
        border: { color: gridLine },
        ticks: {
          autoSkip: true, maxRotation: 0, padding: 6,
          maxTicksLimit: opts.xTicks || 8,
        },
      },
      y: {
        type: "linear",
        position: "left",
        stacked: !!opts.stackedY,
        title: axisTitle(opts.yLabel),
        grid: { color: gridLine, drawTicks: false },
        border: { display: false },
        ticks: { padding: 8, maxTicksLimit: 6, callback: numTick },
      },
    };
    if (opts.y2) {
      s.y2 = {
        type: "linear",
        position: "right",
        min: opts.y2Min === undefined ? 0 : opts.y2Min,
        max: opts.y2Max === undefined ? 100 : opts.y2Max,
        title: axisTitle(opts.y2Label || "%"),
        grid: { drawOnChartArea: false },
        border: { display: false },
        ticks: { padding: 6, maxTicksLimit: 5, callback: numTick },
      };
    }
    return s;
  }

  /**
   * Bottom legend. `swatch: "line"` (default) draws a short line segment,
   * dash pattern included — right for curve plots; `swatch: "box"` draws a
   * colour chip, which is far more legible for stacked-area plots.
   */
  function legend(opts = {}) {
    const box = opts.swatch === "box";
    return {
      display: opts.display !== false,
      position: "bottom",
      align: "center",
      labels: {
        usePointStyle: true,
        pointStyle: box ? "rectRounded" : "line",
        boxWidth: box ? 10 : 24,
        boxHeight: 10,
        padding: 14,
        color: ink,
        font: { size: 11 },
      },
    };
  }

  /**
   * Compact dark tooltip. Values are formatted with the per-dataset `scUnit`
   * set by line(); `titleFor(index)` supplies the full local timestamp.
   */
  function tooltip(opts = {}) {
    const digits = opts.digits === undefined ? 1 : opts.digits;
    return {
      backgroundColor: "rgba(16,32,48,.94)",
      titleColor: "#ffffff",
      bodyColor: "#dde5ec",
      borderColor: "rgba(255,255,255,.10)",
      borderWidth: 1,
      padding: 10,
      cornerRadius: 6,
      caretSize: 5,
      usePointStyle: true,
      boxPadding: 5,
      titleFont: { size: 11, weight: "600" },
      bodyFont: { size: 11.5 },
      titleMarginBottom: 6,
      callbacks: {
        title: (items) => {
          if (!items.length) return "";
          const t = opts.titleFor && opts.titleFor(items[0].dataIndex);
          return t || items[0].label || "";
        },
        label: (c) => {
          const v = c.parsed.y;
          if (v === null || v === undefined || isNaN(v)) return null;
          const val = opts.abs ? Math.abs(v) : v;
          const unit = c.dataset.scUnit ? " " + c.dataset.scUnit : "";
          // scName lets a legend entry carry its unit ("SoC (%)") while the
          // tooltip stays clean ("SoC : 67,0 %").
          const name = c.dataset.scName || c.dataset.label || "";
          return " " + name + " : " +
            Number(val).toLocaleString("fr-BE", {
              minimumFractionDigits: digits, maximumFractionDigits: digits,
            }) + unit;
        },
      },
    };
  }

  /** A complete `options` object; `extra` is shallow-merged on top. */
  function options(opts = {}) {
    return Object.assign({
      responsive: true,
      maintainAspectRatio: false,
      interaction: { mode: "index", intersect: false },
      layout: { padding: { top: 4, right: 6, bottom: 0, left: 0 } },
      plugins: {
        legend: legend(opts.legend || {}),
        tooltip: tooltip(opts.tooltip || {}),
        subtitle: opts.subtitle ? {
          display: true,
          text: opts.subtitle,
          color: inkSoft,
          font: { size: 11, weight: "normal" },
          padding: { bottom: 10 },
        } : { display: false },
      },
      scales: scales(opts),
    }, opts.extra || {});
  }

  return {
    colors, ink, inkSoft, gridLine,
    initDefaults, alpha, areaFill, line, scales, legend, tooltip, options,
    zeroLine: zeroLinePlugin,
  };
})();
