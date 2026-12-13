const researchSource = document.currentScript.dataset.source;
const byId = (id) => document.getElementById(id);
const setText = (id, value) => {
  const element = byId(id);
  if (element) element.textContent = value;
};

const basisPoints = (value, signed = false) =>
  Number.isFinite(value) ? `${signed && value > 0 ? "+" : ""}${value} bp` : "—";
const tradingDay = (offset) => offset > 0 ? `+${offset}` : String(offset);
const dateLabel = (date) => new Intl.DateTimeFormat("en-US", {
  timeZone: "UTC", month: "short", day: "numeric",
}).format(new Date(date));
const quarterColor = "#a23b28";
const monthColor = "#336864";

function chart(canvas, getPlot) {
  function draw() {
    const plot = getPlot();
    const width = canvas.clientWidth;
    const height = canvas.clientHeight;
    if (!plot || !width || !height) return;

    const scale = window.devicePixelRatio || 1;
    canvas.width = Math.round(width * scale);
    canvas.height = Math.round(height * scale);
    const ctx = canvas.getContext("2d");
    ctx.scale(scale, scale);
    const margins = { top: 15, right: 20, bottom: 30, left: 38 };
    const innerWidth = width - margins.left - margins.right;
    const innerHeight = height - margins.top - margins.bottom;
    const values = plot.lines.flatMap((line) => line.values).filter(Number.isFinite);
    if (plot.includeZero !== false) values.push(0);
    if (!values.length) return;
    if (plot.band) values.push(...plot.band.low, ...plot.band.high);
    const minimum = Math.min(...values);
    const maximum = Math.max(...values);
    const interval = [0.01, 0.02, 0.05, 0.1, 0.2, 0.5, 1, 2, 5, 10, 20, 50, 100, 200].find((step) => step * 5 >= maximum - minimum) || 500;
    const low = Math.floor(minimum / interval) * interval;
    const high = Math.max(low + interval, Math.ceil(maximum / interval) * interval);
    const x = (index) => margins.left + innerWidth * index / Math.max(1, plot.labels.length - 1);
    const y = (value) => margins.top + innerHeight * (high - value) / (high - low);

    ctx.font = '11px system-ui, sans-serif';
    ctx.fillStyle = "#4d5c58";
    ctx.textAlign = "right";
    ctx.textBaseline = "middle";
    for (let value = low; value <= high; value += interval) {
      ctx.strokeStyle = value === 0 ? "#a5b1a6" : "#d5dbd0";
      ctx.lineWidth = 1;
      ctx.beginPath();
      ctx.moveTo(margins.left, y(value));
      ctx.lineTo(width - margins.right, y(value));
      ctx.stroke();
      ctx.fillText(Number(value.toFixed(2)), margins.left - 8, y(value));
    }

    if (plot.band) {
      ctx.beginPath();
      plot.band.high.forEach((value, index) => ctx.lineTo(x(index), y(value)));
      for (let index = plot.band.low.length - 1; index >= 0; index--) {
        ctx.lineTo(x(index), y(plot.band.low[index]));
      }
      ctx.closePath();
      ctx.fillStyle = "rgba(162, 59, 40, .16)";
      ctx.fill();
    }

    if (plot.eventIndex !== undefined) {
      ctx.strokeStyle = "#88968a";
      ctx.setLineDash([3, 4]);
      ctx.beginPath();
      ctx.moveTo(x(plot.eventIndex), margins.top);
      ctx.lineTo(x(plot.eventIndex), height - margins.bottom);
      ctx.stroke();
      ctx.setLineDash([]);
    }

    for (const line of plot.lines) {
      ctx.strokeStyle = line.color;
      ctx.lineWidth = line.dashed ? 1.7 : 2.2;
      ctx.lineJoin = "round";
      ctx.lineCap = "round";
      ctx.setLineDash(line.dashed ? [5, 4] : line.dotted ? [2, 3] : []);
      ctx.beginPath();
      let connected = false;
      line.values.forEach((value, index) => {
        if (!Number.isFinite(value)) {
          connected = false;
          return;
        }
        if (connected) ctx.lineTo(x(index), y(value));
        else ctx.moveTo(x(index), y(value));
        connected = true;
      });
      ctx.stroke();
      ctx.setLineDash([]);
      if (plot.eventIndex !== undefined) {
        ctx.beginPath();
        ctx.arc(x(plot.eventIndex), y(line.values[plot.eventIndex]), 3.2, 0, 2 * Math.PI);
        ctx.fillStyle = line.color;
        ctx.fill();
      }
    }

    ctx.fillStyle = "#4d5c58";
    ctx.textBaseline = "top";
    const labelCount = Math.min(plot.labels.length, width < 400 ? 3 : 5);
    const indices = plot.eventIndex !== undefined
      ? (width < 400 ? [0, 5, 10] : [0, 2, 5, 8, 10])
      : Array.from({ length: labelCount }, (_, i) =>
        Math.round(i * (plot.labels.length - 1) / Math.max(1, labelCount - 1)));
    for (const index of indices) {
      const last = index === plot.labels.length - 1;
      ctx.textAlign = index === 0 ? "left" : last ? "right" : "center";
      ctx.fillText(plot.labels[index], x(index), height - margins.bottom + 10);
    }
  }

  new ResizeObserver(draw).observe(canvas.parentElement);
  draw();
  return draw;
}

function hasEventStudy(study) {
  return study?.offsets?.length === 11 &&
    [study.quarterEnd, study.monthEnd].every((group) => group?.bands?.length === 11);
}

function eventPlot(study) {
  const quarter = study.quarterEnd.bands;
  const month = study.monthEnd.bands;
  return {
    labels: study.offsets.map(tradingDay),
    lines: [
      { color: monthColor, values: month.map((point) => point.median), dashed: true },
      { color: quarterColor, values: quarter.map((point) => point.median) },
    ],
    band: { low: quarter.map((point) => point.low), high: quarter.map((point) => point.high) },
    eventIndex: 5,
  };
}

function timePlot(rows, definitions, includeZero = false) {
  if (!rows.length) return null;
  return {
    labels: rows.map((row) => dateLabel(row.date)),
    lines: definitions.map(([key, color, style]) => ({
      color,
      values: rows.map((row) => row[key]),
      dashed: style === "dash",
      dotted: style === "dot",
    })),
    includeZero,
  };
}

function renderPreview(data) {
  setText("preview-date", data.meta.latestMarketDate ? `Market date ${data.meta.latestMarketDate}` : "");
  const rows = (data.crossHistory || []).slice(-120);
  const paired = rows.filter((item) => Number.isFinite(item.polyRecessionPct) && Number.isFinite(item.probitPct));
  chart(byId("preview-chart"), () => timePlot(rows, [
    ["probitPct", quarterColor],
    ["polyRecessionPct", monthColor, "dash"],
  ], true));
  const contract = data.polymarket?.recessionMarket;
  const latest = paired.at(-1);
  setText("preview-note", latest
    ? `On ${latest.date}, the 12M curve model was ${percent(latest.probitPct, 2)} and Polymarket was ${percent(latest.polyRecessionPct, 2)}. ${paired.length} matched observations.${contract?.endDate ? ` The contract deadline is ${contract.endDate}.` : ""}`
    : "No matched Polymarket prices are available for the current contract in this window.");
}

function comparison(gap) {
  if (gap === 0) return "the same as";
  return `${basisPoints(Math.abs(gap))} ${gap > 0 ? "above" : "below"}`;
}

function renderEventStudy(data) {
  const canvas = byId("event-chart");
  const study = data.eventStudy;
  if (!hasEventStudy(study)) {
    setText("finding", "The event study will appear once the funding dataset includes complete month-end windows.");
    setText("event-description", "A complete window needs five trading sessions before and after month-end.");
    byId("event-legend").hidden = true;
    canvas.parentElement.hidden = true;
    return;
  }

  const quarter = study.quarterEnd;
  const month = study.monthEnd;
  const eventGap = quarter.bands[5].median - month.bands[5].median;
  const dayFiveGap = quarter.bands[10].median - month.bands[10].median;
  const sensitivity = Number.isFinite(quarter.dayZeroMedianWithoutLargest)
    ? ` Excluding the largest quarter-end reading, the day-zero median is ${basisPoints(quarter.dayZeroMedianWithoutLargest)}.`
    : "";
  setText("event-sample", `${quarter.count} quarter-ends · ${month.count} ordinary month-ends`);
  setText("finding", `At quarter-end, the median funding spread was ${comparison(eventGap)} the ordinary month-end median. Five trading sessions later it was ${comparison(dayFiveGap)} the comparison group.${sensitivity}`);
  const start = [quarter.firstDate, month.firstDate].sort()[0];
  const end = [quarter.lastDate, month.lastDate].sort()[1];
  setText("event-description", `Event dates: ${start} to ${end}. Day 0 is the last trading session of the month. The band covers the middle half of quarter-end observations.`);
  chart(canvas, () => eventPlot(study));

  const table = byId("event-table");
  setRows(table, study.offsets.map((offset, index) => [
    tradingDay(offset), basisPoints(quarter.bands[index].median), basisPoints(month.bands[index].median),
  ]));
  table.hidden = false;

  const groups = [[quarter, "Quarter-end"], [month, "Ordinary month-end"]];
  setRows(byId("period-table"), groups.flatMap(([group, label]) =>
    (group.periods || []).map((period) => [
      `${period.label} · ${label}`,
      `${period.spikeCount} / ${period.eventCount}`,
      period.spikeCount ? `${period.recoveredCount} / ${period.spikeCount}` : "—",
      period.medianRecoveryDays ?? "—", percent(period.medianFadePct, 1),
    ])));
  setRows(byId("fade-table"), groups.flatMap(([group, label]) =>
    (group.events || []).map((event) => [
      `${event.date} · ${label}`, basisPoints(event.baselineBps), basisPoints(event.spikeBps, true),
      percent(event.fadePct, 1), event.fadePct === null ? "Below spike threshold" : event.recoveryDays === null ? ">5 days" : event.recoveryDays,
    ])));
  const q = recoveryText(quarter.recovery, "quarter-end");
  const m = recoveryText(month.recovery, "ordinary month-end");
  const recoveryDays = quarter.recovery?.medianRecoveryDays;
  const sameMedian = Number.isFinite(recoveryDays) && recoveryDays === month.recovery?.medianRecoveryDays;
  const matchedRecovery = sameMedian
    ? `${quarter.recovery.recoveredCount} of ${quarter.recovery.spikeCount} quarter-end spikes and ${month.recovery.recoveredCount} of ${month.recovery.spikeCount} ordinary month-end spikes recovered within five sessions. The median among recovered spikes was ${recoveryDays} trading ${recoveryDays === 1 ? "day" : "days"} in both groups.`
    : `${q} ${m}`;
  setText("fade-insight", q && m ? matchedRecovery : "Individual recovery statistics are unavailable.");
}

function setRows(container, rows) {
  if (!container) return;
  const tbody = container.querySelector("tbody");
  for (const values of rows) {
    const row = tbody.insertRow();
    for (const value of values) row.insertCell().textContent = value;
  }
}

function recoveryText(stats, label) {
  if (!stats) return "";
  if (!stats.spikeCount) return `No ${label} events met the spike threshold.`;
  const median = stats.medianRecoveryDays;
  const count = stats.recoveredCount;
  return count
    ? `${count} of ${stats.spikeCount} ${label} spikes recovered within five sessions. The recovered spikes took a median of ${median} trading ${median === 1 ? "day" : "days"}.`
    : `None of the ${stats.spikeCount} ${label} spikes recovered within five sessions.`;
}

const percent = (value, digits = 2) => Number.isFinite(value) ? `${value.toFixed(digits)}%` : "—";
const currency = new Intl.NumberFormat("en-US", { style: "currency", currency: "USD", maximumFractionDigits: 0 });

function renderRange(selector, history, update) {
  const buttons = [...document.querySelectorAll(selector)];
  for (const button of buttons) {
    button.addEventListener("click", () => select(button));
  }
  function select(button) {
    if (!button) return;
    const days = Number(button.dataset.sofrDays || button.dataset.macroDays);
    const start = Date.parse(history.at(-1)?.date) - (days - 1) * 86400000;
    buttons.forEach((item) => item.setAttribute("aria-pressed", String(item === button)));
    update(history.filter((row) => Date.parse(row.date) >= start));
  }
  select(buttons.find((button) => button.getAttribute("aria-pressed") === "true"));
}

function renderLatest(data) {
  const s = data.snapshot;
  const p90 = s.spreadP90Bps;
  const history = data.history.filter((row) => Number.isFinite(row.sofrMinusIorbBps));
  setText("sofr", percent(s.sofr));
  setText("spread", basisPoints(s.sofrMinusIorbBps, true));
  setText("effr-spread", basisPoints(s.sofrMinusEffrBps, true));
  setText("rank", percent(s.sofrMinusIorbPctile, 1));
  const state = !Number.isFinite(p90) ? "Threshold unavailable"
    : s.sofrMinusIorbBps >= p90 ? "Elevated repo spread" : s.sofrMinusIorbBps <= -2 ? "Repo below IORB" : "Within recent spread range";
  setText("funding-state", `${state}. SOFR is ${basisPoints(s.sofrMinusIorbBps, true)} versus IORB and ${basisPoints(s.sofrMinusEffrBps, true)} versus EFFR. The trailing 1-year 90th percentile is ${basisPoints(p90)}.`);

  let visible = history;
  const drawCorridor = chart(byId("corridor-chart"), () => timePlot(visible, [
    ["sofr", quarterColor], ["effr", monthColor, "dash"], ["iorb", "#695a91"],
  ]));
  const drawSpread = chart(byId("history-chart"), () => timePlot(visible.map((row) => ({ ...row, p90 })), [
    ["sofrMinusIorbBps", quarterColor], ["p90", "#8b6331", "dash"],
  ], true));
  renderRange("[data-sofr-days]", history, (rows) => {
    visible = rows;
    const last = rows.at(-1);
    const values = rows.map((row) => row.sofrMinusIorbBps);
    setText("history-summary", last
      ? `${rows[0].date} to ${last.date} · ${rows.length} observations · range ${basisPoints(Math.min(...values))} to ${basisPoints(Math.max(...values))}`
      : "Historical spreads are unavailable.");
    drawCorridor();
    drawSpread();
  });
}

function bindSliders(fields, update) {
  const inputs = fields.map(([id]) => byId(id));
  function refresh() {
    const values = inputs.map((input, i) => {
      setText(`${input.id}-value`, `${input.value} ${fields[i][1]}`);
      return Number(input.value);
    });
    update(...values);
  }
  inputs.forEach((input) => input.addEventListener("input", refresh));
  refresh();
}

function renderFundingLab(data) {
  const p90 = data.snapshot.spreadP90Bps;
  bindSliders([["fund-size", "$M"], ["fund-shock", "bp"]], (size, spread) => {
    const carry = size * 1e6 * spread / 10000;
    setText("fund-annual", currency.format(carry));
    setText("fund-daily", currency.format(carry / 360));
    setText("fund-alert", !Number.isFinite(p90) ? "Unavailable"
      : spread >= p90 + 10 ? "High" : spread >= p90 ? "Elevated" : "Normal");
    setText("fund-context", `Latest spread: ${basisPoints(data.snapshot.sofrMinusIorbBps)}. One-year 90th percentile: ${basisPoints(p90)}.`);
  });
}

const metalsAssets = [
  ["gldIdx", quarterColor, "", "GLD"], ["spyIdx", monthColor, "dash", "SPY"],
  ["gdxIdx", "#695a91", "", "GDX"], ["slvIdx", "#8b6331", "dot", "SLV"],
];

function renderMetals(data) {
  const s = data.snapshot;
  setText("macro-cpi", percent(s.cpiYoYPct));
  setText("macro-tips", percent(s.tips10));
  setText("macro-be", percent(s.breakeven10));
  const { cpiDate, tipsDate, breakevenDate } = data.meta;
  if (cpiDate && tipsDate && breakevenDate) {
    setText("macro-dates", `CPI observation month ${cpiDate.slice(0, 7)} · TIPS ${tipsDate} · breakeven ${breakevenDate}`);
  }
  const history = data.series || [];
  let indexed = [];
  const draw = chart(byId("metals-chart"), () => timePlot(indexed, metalsAssets));
  renderRange("[data-macro-days]", history, (rows) => {
    if (!rows.length) return;
    const first = rows[0];
    const last = rows.at(-1);
    indexed = rows.map((row) => ({
      date: row.date,
      ...Object.fromEntries(metalsAssets.map(([key]) => [key, row[key] / first[key] * 100])),
    }));
    const total = metalsAssets.map(([key, , , label]) => `${label} ${percent(last[key] / first[key] * 100 - 100, 1)}`).join(" · ");
    setText("macro-returns", `${first.date} to ${last.date} · ${total}. Price returns exclude distributions.`);
    const ratioMove = (key) => `${last[key].toFixed(key === "gdxGldRatio" ? 4 : 2)} (${percent(last[key] / first[key] * 100 - 100, 1)} over selected window)`;
    setText("ratio-insight", `GLD / SLV: ${ratioMove("gldSlvRatio")}. GDX / GLD: ${ratioMove("gdxGldRatio")}. These ETF price ratios track relative performance.`);
    draw();
  });
}

function renderRegression(data) {
  const s = data.snapshot;
  const rows = data.rollingRegression || [];
  const last = rows.at(-1);
  const hasBeta = Number.isFinite(s.rollingBetaLatest) && Number.isFinite(s.rollingR2Latest);
  const state = !hasBeta ? "Model unavailable"
    : s.rollingBetaLatest < 0 && s.rollingR2Latest >= 0.12 ? "Rate-Coupled" : "Real-Rate Decoupling";
  setText("macro-regime", `${state}${last ? ` as of ${last.date}` : ""}. GLD beta is ${percent(s.rollingBetaLatest, 3)} per +10 bp TIPS, with R² of ${percent(s.rollingR2Latest * 100, 1)}. The out-of-sample residual is ${Number.isFinite(last?.residZ) && Number.isFinite(last?.residual60dPct) ? `${last.residZ}σ` : "unavailable"}.`);
  chart(byId("beta-chart"), () => timePlot(rows, [
    ["betaGldPer10bpsTips", quarterColor], ["betaGdxPer10bpsTips", monthColor, "dash"],
  ], true));
  chart(byId("r2-chart"), () => timePlot(rows.map((row) => ({ ...row, r2: row.rSquared * 100 })), [["r2", monthColor]], true));
  chart(byId("residual-chart"), () => timePlot(rows.filter((row) => Number.isFinite(row.residual60dPct)), [["residZ", quarterColor]], true));
}

function renderMetalsLab(data) {
  const s = data.snapshot;
  const r2 = s.rollingR2Latest;
  setText("metals-model-fit", Number.isFinite(r2)
    ? `In the latest 60-session fit, changes in 10Y TIPS explain ${percent(r2 * 100, 1)} of the variation in GLD daily returns. This fit statistic applies to GLD.`
    : "The latest GLD model fit is unavailable.");
  bindSliders([["tips-shock", "bp"], ["be-shock", "bp"], ["gld-target", "%"], ["gdx-target", "%"]], (tips, breakeven, gldTarget, gdxTarget) => {
    const gld = Number.isFinite(s.rollingBetaLatest) ? s.rollingBetaLatest * tips / 10 : null;
    const gdx = Number.isFinite(s.rollingGdxBetaLatest) ? s.rollingGdxBetaLatest * tips / 10 : null;
    setText("nominal-shock", basisPoints(tips + breakeven, true));
    setText("gld-attribution", percent(gld));
    setText("gdx-attribution", percent(gdx));
    const residual = (target, contribution) => contribution === null ? "unavailable" : percent(target - contribution);
    setText("metals-scenario-result", `Non-rate contribution required to reach your assumed return: GLD ${residual(gldTarget, gld)} and GDX ${residual(gdxTarget, gdx)}.`);
  });
}

loadJson(researchSource).then((data) => {
  setText("market-date", data.meta.latestMarketDate ? `Observation date ${data.meta.latestMarketDate}` : "Observation date unavailable");
  setText("refresh-stamp", data.meta.generatedAtUtc ? `Last successful refresh ${data.meta.generatedAtUtc}` : "FINTECH 534");
  if (byId("preview-chart")) renderPreview(data);
  if (byId("event-chart")) renderEventStudy(data);
  if (byId("corridor-chart")) renderLatest(data);
  if (byId("fund-size")) renderFundingLab(data);
  if (byId("metals-chart")) renderMetals(data);
  if (byId("beta-chart")) renderRegression(data);
  if (byId("tips-shock")) renderMetalsLab(data);
}).catch((error) => {
  setText("preview-note", "Market data is temporarily unavailable.");
  setText("finding", "Funding data is temporarily unavailable.");
  setText("funding-state", "Funding data is temporarily unavailable.");
  setText("market-date", "Data unavailable");
  setText("refresh-stamp", "Data unavailable.");
  console.error(error);
});
