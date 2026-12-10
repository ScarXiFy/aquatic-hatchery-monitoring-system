(function () {
  const metrics = {
    temperature: {
      label: "Temperature",
      shortLabel: "Main Tank Temperature",
      unit: "°C",
      color: "#06b6d4",
      min: 15,
      max: 35,
      decimals: 1,
    },
    ph: {
      label: "pH Level",
      shortLabel: "pH",
      unit: "",
      color: "#8b5cf6",
      min: 0,
      max: 14,
      decimals: 1,
    },
    dissolved_oxygen: {
      label: "Dissolved Oxygen",
      shortLabel: "Dissolved Oxygen",
      unit: "mg/L",
      color: "#10b981",
      min: 0,
      max: 10,
      decimals: 1,
    },
    salinity: {
      label: "Salinity",
      shortLabel: "Salinity",
      unit: "ppt",
      color: "#f59e0b",
      min: 0,
      max: 35,
      decimals: 1,
    },
  };

  window.HATCHERY_METRICS = metrics;

  const charts = {};
  const chartTimestamps = {};
  let currentRange = "day";
  let currentReadings = [];
  let thresholds = {};
  const lastUpdateTime = {
    temperature: null,
    ph: null,
    dissolved_oxygen: null,
    salinity: null
  };

  const thresholdBandPlugin = {
    id: "thresholdBandPlugin",
    beforeDatasetsDraw(chart, args, pluginOptions) {
      const metric = pluginOptions && pluginOptions.metric;
      const limits = thresholds[metric];
      const config = metrics[metric];
      if (!limits || !config) return;

      const { ctx, chartArea, scales } = chart;
      const yScale = scales.y;
      if (!chartArea || !yScale) return;

      const min = Number(limits.min_value);
      const max = Number(limits.max_value);
      if (Number.isNaN(min) || Number.isNaN(max)) return;

      ctx.save();

      if (min === max) {
        // Temperature and DO: setpoint tracking
        const limit = max;
        const warning_limit = metric === "temperature" ? 1.0 : 0.5; // Warning threshold is +-1.0 from setpoint for temperature and +-0.5 for DO
        const critical_limit = metric === "temperature" ? 2.0 : 1.0;

        const optTop = yScale.getPixelForValue(limit + warning_limit);
        const optBottom = yScale.getPixelForValue(limit - warning_limit);
        const limitTop = yScale.getPixelForValue(limit + critical_limit);
        const limitBottom = yScale.getPixelForValue(limit - critical_limit);

        // Green zone: within warning_limit of setpoint
        ctx.fillStyle = "rgba(16, 185, 129, 0.12)";
        ctx.fillRect(chartArea.left, optTop, chartArea.right - chartArea.left, optBottom - optTop);
        
        // Yellow warning zones:
        ctx.fillStyle = "rgba(245, 158, 11, 0.22)";
        ctx.fillRect(chartArea.left, optBottom, chartArea.right - chartArea.left, limitBottom - optBottom);
        ctx.fillRect(chartArea.left, limitTop, chartArea.right - chartArea.left, optTop - limitTop);

        // Red critical zones:
        ctx.fillStyle = "rgba(244, 63, 94, 0.12)";
        ctx.fillRect(chartArea.left, chartArea.top, chartArea.right - chartArea.left, limitTop - chartArea.top);
        ctx.fillRect(chartArea.left, limitBottom, chartArea.right - chartArea.left, chartArea.bottom - limitBottom);
      } else {
        // Salinity and pH: range [min, max]
        const range = max - min;
        const buffer = range * 0.10;

        const isSalinityZeroMin = metric === "salinity" && min <= 0;
        const optTop = yScale.getPixelForValue(max - buffer);
        const optBottom = isSalinityZeroMin
          ? yScale.getPixelForValue(min)
          : yScale.getPixelForValue(min + buffer);
        const limitTop = yScale.getPixelForValue(max);
        const limitBottom = yScale.getPixelForValue(min);

        // Green zone: between optBottom and optTop
        ctx.fillStyle = "rgba(16, 185, 129, 0.12)";
        ctx.fillRect(chartArea.left, optTop, chartArea.right - chartArea.left, optBottom - optTop);

        // Yellow warning zones:
        // Lower warning: between min and min + buffer (omitted if salinity min is 0 / freshwater)
        // Upper warning: between max - buffer and max
        ctx.fillStyle = "rgba(245, 158, 11, 0.22)";
        if (!isSalinityZeroMin) {
          ctx.fillRect(chartArea.left, optBottom, chartArea.right - chartArea.left, limitBottom - optBottom);
        }
        ctx.fillRect(chartArea.left, limitTop, chartArea.right - chartArea.left, optTop - limitTop);

        // Red critical zones:
        // Below min
        // Above max
        ctx.fillStyle = "rgba(244, 63, 94, 0.12)";
        ctx.fillRect(chartArea.left, chartArea.top, chartArea.right - chartArea.left, limitTop - chartArea.top);
        ctx.fillRect(chartArea.left, limitBottom, chartArea.right - chartArea.left, chartArea.bottom - limitBottom);
      }

      ctx.restore();
    },
  };

  if (typeof Chart !== "undefined") {
    Chart.register(thresholdBandPlugin);
  }

  function truncateToOneDecimal(value) {
    if (value === null || value === undefined || Number.isNaN(Number(value))) return "--";
    const num = Number(value);
    const sign = num < 0 ? -1 : 1;
    const absNum = Math.abs(num);
    const truncated = Math.floor(absNum * 10 + 1e-9) / 10;
    return (sign * truncated).toFixed(1);
  }

  function formatValue(metric, value) {
    const config = metrics[metric];
    if (!config || value === null || value === undefined || Number.isNaN(Number(value))) return "--";
    const formatted = truncateToOneDecimal(value);
    return config.unit ? `${formatted} ${config.unit}` : formatted;
  }

  function timeLabel(timestamp) {
    return new Date(timestamp).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
  }

  function dayLabel(timestamp) {
    return new Date(timestamp).toLocaleDateString([], { month: "short", day: "numeric" });
  }

  function sortedReadings(readings) {
    return [...readings].sort((a, b) => new Date(a.timestamp) - new Date(b.timestamp));
  }

  function average(values) {
    if (!values.length) return null;
    return values.reduce((sum, v) => sum + v, 0) / values.length;
  }

  function conditionFor(metric, value) {
    const limits = thresholds[metric];
    if (!limits || value === null || value === undefined || Number.isNaN(Number(value))) return "neutral";
    const v = Number(value);
    const min = Number(limits.min_value);
    const max = Number(limits.max_value);
    if (Number.isNaN(min) || Number.isNaN(max)) return "neutral";

    if (min === max) {
      const limit = max;
      const warning_limit = metric === "temperature" ? 1.0 : 0.5; // Warning threshold is +-1.0 from setpoint for temperature and +-0.5 for DO
      const critical_limit = metric === "temperature" ? 2.0 : 1.0;
      const diff = Math.abs(v - limit);
      if (diff >= critical_limit) {
        return "critical";
      }
      if (diff >= warning_limit) {
        return "warning";
      }
      return "optimal";
    } else {
      const range = max - min;
      const buffer = range * 0.10;
      if (v < min || v > max) {
        return "critical";
      }
      const isSalinityZeroMin = metric === "salinity" && min <= 0;
      const lowerWarning = !isSalinityZeroMin && v <= min + buffer;
      const upperWarning = v >= max - buffer;
      if (lowerWarning || upperWarning) {
        return "warning";
      }
      return "optimal";
    }
  }

  function conditionLabel(condition) {
    return { optimal: "Optimal", warning: "Warning", critical: "Critical", adjusting: "Adjusting", neutral: "—" }[condition] || "—";
  }

  function buildDayPoints(readings) {
    const MAX_POINTS = 120;
    const now = Date.now();
    const cutoff = now - 24 * 60 * 60 * 1000;

    const recent = sortedReadings(readings).filter((r) => {
      const t = new Date(r.timestamp).getTime();
      return !Number.isNaN(t) && t >= cutoff;
    });

    const step = recent.length > MAX_POINTS ? Math.ceil(recent.length / MAX_POINTS) : 1;
    const sampled = step > 1 ? recent.filter((_, i) => i % step === 0) : recent;
    if (step > 1 && recent.length > 0 && sampled[sampled.length - 1] !== recent[recent.length - 1]) {
      sampled.push(recent[recent.length - 1]);
    }

    return sampled.map((r) => {
      const point = { timestamp: r.timestamp, label: timeLabel(r.timestamp) };
      Object.keys(metrics).forEach((m) => {
        const raw = r[m];
        if (raw === null || raw === undefined || raw === "" || raw === "N/A") {
          point[m] = null;
        } else {
          const v = Number(raw);
          point[m] = Number.isNaN(v) ? null : v;
        }
      });
      return point;
    });
  }

  function buildWeekPoints(readings) {
    const sorted = sortedReadings(readings);

    // Group readings by local YYYY-MM-DD
    const dayBuckets = new Map();
    sorted.forEach((reading) => {
      const date = new Date(reading.timestamp);
      if (Number.isNaN(date.getTime())) return;

      const key = `${date.getFullYear()}-${String(date.getMonth() + 1).padStart(2, "0")}-${String(date.getDate()).padStart(2, "0")}`;

      if (!dayBuckets.has(key)) {
        const values = {};
        Object.keys(metrics).forEach((m) => { values[m] = []; });
        dayBuckets.set(key, { timestamp: reading.timestamp, dateObj: date, values });
      }
      const bucket = dayBuckets.get(key);
      bucket.timestamp = reading.timestamp;
      Object.keys(metrics).forEach((m) => {
        const raw = reading[m];
        if (raw !== null && raw !== undefined && raw !== "" && raw !== "N/A") {
          const v = Number(raw);
          if (!Number.isNaN(v)) bucket.values[m].push(v);
        }
      });
    });

    // Generate last 7 days range (past 6 days + today)
    const dates = [];
    const now = new Date();
    for (let i = 6; i >= 0; i--) {
      const d = new Date(now);
      d.setDate(d.getDate() - i);
      const key = `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
      dates.push({ key, dateObj: d });
    }

    const points = [];
    dates.forEach(({ key, dateObj }) => {
      const bucket = dayBuckets.get(key);
      const label = dayLabel(dateObj);
      const point = {
        timestamp: bucket ? bucket.timestamp : dateObj.toISOString(),
        label: label,
      };

      Object.keys(metrics).forEach((m) => {
        if (bucket && bucket.values[m] && bucket.values[m].length > 0) {
          const avg = average(bucket.values[m]);
          const roundedAvg = avg === null ? null : Number(avg.toFixed(metrics[m].decimals + 1));
          point[m] = roundedAvg;
        } else {
          // If there was no reading on that day, show no value (null) for that day
          point[m] = null;
        }
      });

      points.push(point);
    });

    return points;
  }

  function summarizeHistory(readings, range) {
    return range === "week" ? buildWeekPoints(readings) : buildDayPoints(readings);
  }

  function statsFor(metric, points) {
    const values = points
      .map((p) => p[metric])
      .filter((v) => v !== null && v !== undefined && !Number.isNaN(Number(v)))
      .map((v) => Number(v));
    if (!values.length) return { current: null, min: null, max: null };
    return {
      current: values[values.length - 1],
      min: Math.min(...values),
      max: Math.max(...values),
    };
  }

  function updateStats(points) {
    Object.keys(metrics).forEach((metric) => {
      const stats = statsFor(metric, points);
      const container = document.querySelector(`[data-chart-stats="${metric}"]`);
      if (!container) return;
      container.querySelector('[data-stat="current"]').textContent = formatValue(metric, stats.current);
      container.querySelector('[data-stat="min"]').textContent = formatValue(metric, stats.min);
      container.querySelector('[data-stat="max"]').textContent = formatValue(metric, stats.max);

      const validPoints = points.map(p => p[metric]).filter(v => v !== null && !Number.isNaN(v));
      const trendEl = document.querySelector(`[data-chart-trend="${metric}"]`);
      if (trendEl) {
        if (validPoints.length > 1) {
          const currentVal = validPoints[validPoints.length - 1];
          const prevVal = validPoints[validPoints.length - 2];
          if (prevVal !== 0) {
            const pct = ((currentVal - prevVal) / prevVal) * 100;
            const sign = pct > 0 ? "+" : "";
            trendEl.textContent = `(${sign}${pct.toFixed(1)}%)`;
            trendEl.className = "chart-trend";
            if (pct > 0) {
              trendEl.classList.add("trend-up");
            } else if (pct < 0) {
              trendEl.classList.add("trend-down");
            } else {
              trendEl.classList.add("trend-stable");
            }
          } else {
            trendEl.textContent = "(0.0%)";
            trendEl.className = "chart-trend trend-stable";
          }
        } else {
          trendEl.textContent = "";
          trendEl.className = "chart-trend";
        }
      }
    });
  }

  function updateKpiCards(points) {
    const len = points.length;
    Object.keys(metrics).forEach((metric) => {
      const config = metrics[metric];
      const validPoints = points.map(p => p[metric]).filter(v => v !== null && v !== undefined && !Number.isNaN(Number(v)));
      const current = validPoints.length > 0 ? Number(validPoints[validPoints.length - 1]) : null;
      const prev = validPoints.length > 1 ? Number(validPoints[validPoints.length - 2]) : null;
      let condition = conditionFor(metric, current);
      if (window.HatcheryRateOfChange && (metric === "temperature" || metric === "dissolved_oxygen")) {
        const isAdjusting =
          typeof window.HatcheryRateOfChange.isMetricAdjusting === "function"
            ? window.HatcheryRateOfChange.isMetricAdjusting(metric)
            : typeof window.HatcheryRateOfChange.isRateOfChangeAdjusting === "function"
            ? window.HatcheryRateOfChange.isRateOfChangeAdjusting(metric, current, { readOnly: true })
            : false;
        if (isAdjusting) {
          condition = "adjusting";
        }
      }

      const valueEl = document.querySelector(`[data-kpi-value="${metric}"]`);
      if (valueEl) {
        valueEl.textContent =
          current !== null && !Number.isNaN(current)
            ? truncateToOneDecimal(current)
            : "--";
      }

      const badgeEl = document.querySelector(`[data-kpi-status="${metric}"]`);
      if (badgeEl) {
        badgeEl.textContent = conditionLabel(condition);
        badgeEl.dataset.condition = condition;
      }

      const card = document.querySelector(`[data-kpi="${metric}"]`);
      if (card) card.dataset.condition = condition;

      const trendEl = document.querySelector(`[data-kpi-trend="${metric}"]`);
      if (trendEl && current !== null && prev !== null && !Number.isNaN(current) && !Number.isNaN(prev)) {
        const diff = current - prev;
        const epsilon = Math.pow(10, -config.decimals) * 0.5;
        if (Math.abs(diff) < epsilon) {
          trendEl.textContent = "→";
          trendEl.dataset.trend = "stable";
        } else if (diff > 0) {
          trendEl.textContent = "↑";
          trendEl.dataset.trend = "up";
        } else {
          trendEl.textContent = "↓";
          trendEl.dataset.trend = "down";
        }
      }
    });
  }

  function updateChartStatusBadges(points) {
    Object.keys(metrics).forEach((metric) => {
      const validPoints = points.map(p => p[metric]).filter(v => v !== null && v !== undefined && !Number.isNaN(Number(v)));
      const current = validPoints.length > 0 ? Number(validPoints[validPoints.length - 1]) : null;
      let condition = conditionFor(metric, current);
      if (window.HatcheryRateOfChange && (metric === "temperature" || metric === "dissolved_oxygen")) {
        const isAdjusting =
          typeof window.HatcheryRateOfChange.isMetricAdjusting === "function"
            ? window.HatcheryRateOfChange.isMetricAdjusting(metric)
            : typeof window.HatcheryRateOfChange.isRateOfChangeAdjusting === "function"
            ? window.HatcheryRateOfChange.isRateOfChangeAdjusting(metric, current, { readOnly: true })
            : false;
        if (isAdjusting) {
          condition = "adjusting";
        }
      }
      const badge = document.querySelector(`[data-chart-status="${metric}"]`);
      if (badge) {
        badge.textContent = conditionLabel(condition);
        badge.dataset.condition = condition;
      }
    });
  }

  function createChart(canvas) {
    const metric = canvas.dataset.metric;
    const config = metrics[metric];

    return new Chart(canvas, {
      type: "line",
      data: {
        labels: [],
        datasets: [
          {
            label: config.label,
            data: [],
            borderColor: config.color,
            backgroundColor: "transparent",
            fill: false,
            borderWidth: 2.5,
            pointRadius: (context) => {
              if (context.datasetIndex !== 0) return 0;
              const val = context.raw;
              if (val === null || val === undefined) return 0;
              const index = context.dataIndex;
              const count = context.dataset.data.length;
              if (count > 0 && index === count - 1) {
                return 6;
              }
              return currentRange === "week" ? 4 : 0;
            },
            pointHoverRadius: (context) => {
              if (context.datasetIndex !== 0) return 0;
              const val = context.raw;
              if (val === null || val === undefined) return 0;
              const index = context.dataIndex;
              const count = context.dataset.data.length;
              if (count > 0 && index === count - 1) {
                return 8;
              }
              return 6;
            },
            pointHitRadius: 16,
            pointBackgroundColor: (context) => {
              if (context.datasetIndex !== 0) return "#ffffff";
              const index = context.dataIndex;
              const count = context.dataset.data.length;
              if (count > 0 && index === count - 1) {
                return config.color;
              }
              return "#ffffff";
            },
            pointBorderColor: (context) => {
              if (context.datasetIndex !== 0) return config.color;
              const index = context.dataIndex;
              const count = context.dataset.data.length;
              if (count > 0 && index === count - 1) {
                return "#ffffff";
              }
              return config.color;
            },
            pointBorderWidth: (context) => {
              if (context.datasetIndex !== 0) return 0;
              const index = context.dataIndex;
              const count = context.dataset.data.length;
              if (count > 0 && index === count - 1) {
                return 3;
              }
              return 2;
            },
            pointHoverBackgroundColor: config.color,
            pointHoverBorderColor: "#ffffff",
            pointHoverBorderWidth: 2.5,
            tension: 0.35,
          },
          {
            label: "Min Threshold",
            data: [],
            borderColor: "rgba(255, 60, 60, 0.85)",
            borderDash: [6, 3],
            borderWidth: 1.5,
            pointRadius: 0,
            pointHoverRadius: 0,
            pointHitRadius: 0,
            fill: false,
            tension: 0,
          },
          {
            label: "Max Threshold",
            data: [],
            borderColor: "rgba(255, 60, 60, 0.85)",
            borderDash: [6, 3],
            borderWidth: 1.5,
            pointRadius: 0,
            pointHoverRadius: 0,
            pointHitRadius: 0,
            fill: false,
            tension: 0,
          },
        ],
      },
      options: {
        responsive: true,
        maintainAspectRatio: false,
        animation: false,
        interaction: {
          mode: "index",
          intersect: false,
        },
        plugins: {
          legend: { display: false },
          thresholdBandPlugin: { metric },
          tooltip: {
            backgroundColor: "rgba(15, 23, 42, 0.96)",
            borderColor: "rgba(15, 118, 110, 0.6)",
            borderWidth: 1,
            titleColor: "#22d3ee",
            titleFont: { size: 13, weight: "700" },
            bodyColor: "#e2e8f0",
            bodyFont: { size: 12 },
            padding: 12,
            cornerRadius: 10,
            displayColors: false,
            caretSize: 5,
            callbacks: {
              title: (items) => {
                if (!items.length) return config.label;
                const idx = items[0].dataIndex;
                const timestamps = chartTimestamps[canvas.id];
                if (!timestamps || !timestamps[idx]) return config.label;
                const d = new Date(timestamps[idx]);
                const timeStr = d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
                const dateStr = d.toLocaleDateString([], { month: "short", day: "numeric" });
                return currentRange === "week"
                  ? `${config.label}  ·  ${dateStr}`
                  : `${config.label}  ·  ${timeStr}`;
              },
              label: (context) => {
                if (context.datasetIndex !== 0) return null;
                const value = context.parsed.y;
                if (value === null || value === undefined || Number.isNaN(value)) {
                  return null;
                }
                const condition = conditionFor(metric, value);
                const statusText = conditionLabel(condition);
                return [
                  `Value:  ${formatValue(metric, value)}`,
                  `Status: ${statusText}`,
                ];
              },
            },
          },
        },
        scales: {
          x: {
            title: {
              display: true,
              text: "Time",
              color: "#94a3b8",
              font: { size: 12, weight: "bold" },
            },
            ticks: {
              color: "#94a3b8",
              maxTicksLimit: currentRange === "week" ? 8 : 12,
              font: { size: 11 },
              maxRotation: 30,
            },
            grid: { color: "rgba(55, 65, 81, 0.25)", borderDash: [3, 3] },
          },
          y: {
            min: config.min,
            max: config.max,
            title: {
              display: true,
              text: config.unit ? `${config.label} (${config.unit})` : config.label,
              color: "#94a3b8",
              font: { size: 12, weight: "bold" },
            },
            ticks: {
              color: "#94a3b8",
              font: { size: 11 },
            },
            grid: { color: "rgba(55, 65, 81, 0.25)", borderDash: [3, 3] },
          },
        },
      },
    });
  }

  function setChartData(readings) {
    currentReadings = readings;
    const points = summarizeHistory(readings, currentRange);

    Object.entries(charts).forEach(([id, chart]) => {
      const canvas = document.getElementById(id);
      const metric = canvas.dataset.metric;
      const xLabels = points.map((p) => p.label);

      chartTimestamps[id] = points.map((p) => p.timestamp);
      chart.data.labels = xLabels;
      chart.data.datasets[0].data = points.map((p) => p[metric]);

      const limits = thresholds[metric];
      if (limits) {
        chart.data.datasets[1].data = Array(xLabels.length).fill(Number(limits.min_value));
        chart.data.datasets[2].data = Array(xLabels.length).fill(Number(limits.max_value));
      } else {
        chart.data.datasets[1].data = [];
        chart.data.datasets[2].data = [];
      }

      chart.options.scales.x.ticks.maxTicksLimit = currentRange === "week" ? 8 : 12;
      chart.update();

      if (points.length > 0) {
        lastUpdateTime[metric] = Date.now();
      }
    });

    updateStats(points);
    updateKpiCards(points);
    updateChartStatusBadges(points);
    updateElapsedTimes();
  }

  async function loadThresholds() {
    try {
      const response = await fetch("/api/thresholds");
      const payload = await response.json();
      setThresholds(payload.thresholds || []);
      Object.values(charts).forEach((chart) => chart.update());
    } catch {
      thresholds = {};
    }
  }

  function setThresholds(nextThresholds) {
    thresholds = (nextThresholds || []).reduce((acc, t) => {
      acc[t.metric] = t;
      return acc;
    }, {});
  }

  async function loadHistory(range = "day") {
    currentRange = range;
    try {
      const response = await fetch(`/api/readings/history?range=${range}`);
      if (!response.ok) return;
      const payload = await response.json();
      setChartData(payload.readings || []);
    } catch (e) {
      console.warn("[CHARTS] Failed to load history:", e);
    }
  }

  function initializeCharts() {
    document.querySelectorAll("canvas[data-chart='history']").forEach((canvas) => {
      charts[canvas.id] = createChart(canvas);
    });
    if (Object.keys(charts).length) {
      loadThresholds();
      loadHistory(currentRange);
    }
  }

  function bindRangeButtons() {
    document.querySelectorAll("[data-history-range]").forEach((button) => {
      button.addEventListener("click", () => {
        document.querySelectorAll("[data-history-range]").forEach((btn) => btn.classList.remove("active"));
        button.classList.add("active");
        loadHistory(button.dataset.historyRange);
      });
    });
  }

  window.addEventListener("hatchery:reading", (event) => {
    if (!Object.keys(charts).length || !event.detail) return;
    currentReadings.push(event.detail);
    if (currentReadings.length > 500) currentReadings.shift();
    setChartData(currentReadings);
  });

  window.addEventListener("hatchery:thresholds", (event) => {
    setThresholds(event.detail || []);
    Object.values(charts).forEach((chart) => chart.update());
    const points = summarizeHistory(currentReadings, currentRange);
    updateKpiCards(points);
    updateChartStatusBadges(points);
  });

  window.addEventListener("hatchery:adjusting-updated", () => {
    const points = summarizeHistory(currentReadings, currentRange);
    updateKpiCards(points);
    updateChartStatusBadges(points);
  });

  window.addEventListener("hatchery:socket-connected", () => {
    if (Object.keys(charts).length) {
      loadThresholds();
      loadHistory(currentRange);
    }
  });

  function updateElapsedTimes() {
    const now = Date.now();
    Object.keys(metrics).forEach((metric) => {
      const el = document.querySelector(`[data-chart-update="${metric}"]`);
      if (!el) return;
      const t = lastUpdateTime[metric];
      if (!t) {
        el.textContent = "Waiting for data...";
        return;
      }
      const seconds = Math.round((now - t) / 1000);
      if (seconds < 5) {
        el.textContent = "Updated just now";
      } else {
        el.textContent = `Updated ${seconds}s ago`;
      }
    });
  }

  function initializeGraphSlider() {
    const viewport = document.getElementById("graph-viewport");
    if (!viewport) return;

    const slides = viewport.querySelectorAll(".chart-slide");
    const pills = document.querySelectorAll("#graph-screen-nav .graph-nav-pill");
    const prevBtn = document.getElementById("graph-prev-btn");
    const nextBtn = document.getElementById("graph-next-btn");
    const counter = document.getElementById("graph-screen-counter");

    let currentIdx = 0;
    const totalSlides = slides.length;

    function resizeActiveChart(idx) {
      const slide = slides[idx];
      if (!slide) return;
      const canvas = slide.querySelector("canvas");
      if (canvas && charts[canvas.id]) {
        charts[canvas.id].resize();
      }
    }

    function updateNav(idx) {
      currentIdx = idx;
      pills.forEach((pill, i) => {
        if (i === idx) {
          pill.classList.add("active");
          pill.setAttribute("aria-current", "true");
        } else {
          pill.classList.remove("active");
          pill.removeAttribute("aria-current");
        }
      });

      if (counter) {
        counter.textContent = `${idx + 1} / ${totalSlides}`;
      }

      if (prevBtn) {
        prevBtn.style.opacity = idx === 0 ? "0.35" : "1";
        prevBtn.style.pointerEvents = idx === 0 ? "none" : "auto";
      }
      if (nextBtn) {
        nextBtn.style.opacity = idx === totalSlides - 1 ? "0.35" : "1";
        nextBtn.style.pointerEvents = idx === totalSlides - 1 ? "none" : "auto";
      }

      resizeActiveChart(idx);
    }

    function scrollToSlide(idx, smooth = true) {
      if (idx < 0) idx = 0;
      if (idx >= totalSlides) idx = totalSlides - 1;
      currentIdx = idx;
      const targetSlide = slides[idx];
      if (targetSlide) {
        viewport.scrollTo({
          left: targetSlide.offsetLeft,
          behavior: smooth ? "smooth" : "auto"
        });
      }
      updateNav(idx);
    }

    pills.forEach((pill, i) => {
      pill.addEventListener("click", () => scrollToSlide(i, true));
    });

    if (prevBtn) {
      prevBtn.addEventListener("click", () => scrollToSlide(currentIdx - 1, true));
    }
    if (nextBtn) {
      nextBtn.addEventListener("click", () => scrollToSlide(currentIdx + 1, true));
    }

    let scrollRaf = null;
    viewport.addEventListener("scroll", () => {
      if (scrollRaf) cancelAnimationFrame(scrollRaf);
      scrollRaf = requestAnimationFrame(() => {
        const width = viewport.clientWidth;
        if (width > 0) {
          const newIdx = Math.round(viewport.scrollLeft / width);
          if (newIdx !== currentIdx && newIdx >= 0 && newIdx < totalSlides) {
            updateNav(newIdx);
          }
        }
      });
    }, { passive: true });

    // Touch swipe gesture handling
    let touchStartX = 0;
    let touchStartY = 0;
    let isSwiping = false;

    viewport.addEventListener("touchstart", (e) => {
      if (e.target.closest("button")) {
        isSwiping = false;
        return;
      }
      touchStartX = e.touches[0].clientX;
      touchStartY = e.touches[0].clientY;
      isSwiping = true;
    }, { passive: true });

    viewport.addEventListener("touchend", (e) => {
      if (!isSwiping) return;
      isSwiping = false;
      const touchEndX = e.changedTouches[0].clientX;
      const touchEndY = e.changedTouches[0].clientY;
      const diffX = touchEndX - touchStartX;
      const diffY = touchEndY - touchStartY;

      if (Math.abs(diffX) > 40 && Math.abs(diffX) > Math.abs(diffY) * 1.3) {
        if (diffX < 0) {
          // Swipe left -> next graph slide to the right
          scrollToSlide(currentIdx + 1, true);
        } else {
          // Swipe right -> prev graph slide to the left
          scrollToSlide(currentIdx - 1, true);
        }
      }
    }, { passive: true });

    // Initial resize after charts created
    setTimeout(() => {
      resizeActiveChart(0);
    }, 150);

    window.addEventListener("resize", () => {
      resizeActiveChart(currentIdx);
    });

    updateNav(0);
  }

  document.addEventListener("DOMContentLoaded", () => {
    initializeCharts();
    initializeGraphSlider();
    bindRangeButtons();
    setInterval(updateElapsedTimes, 1000);
  });

  if (typeof window !== "undefined") {
    window.HatcheryCharts = {
      buildWeekPoints,
      buildDayPoints,
      summarizeHistory,
    };
  }
})();
