// Shared data loader, formatters, and 100% Regime-Aware Dynamic Narrative Engine

async function loadJson(url) {
  let data;
  if (window.location.protocol === 'file:') {
    const source = new URL(url, document.baseURI);
    const dataset = source.pathname.split('/').at(-1).replace(/\.json$/, '');
    source.pathname = source.pathname.replace(/\.json$/, '.js');
    await new Promise((resolve, reject) => {
      const script = document.createElement('script');
      script.src = source.href;
      script.onload = resolve;
      script.onerror = () => reject(new Error('Failed to load local data ' + url));
      document.head.append(script);
    });
    data = window.signalLedgerSnapshots?.[dataset];
    if (!data) throw new Error('Missing local data ' + url);
  } else {
    const resp = await fetch(url, { cache: 'no-cache' });
    if (!resp.ok) throw new Error('Failed to load ' + url);
    data = await resp.json();
  }
  const statusEl = document.getElementById('live-status-text');
  if (statusEl && data.meta) {
    statusEl.textContent = `Updated ${data.meta.latestMarketDate}`;
  }
  return data;
}

function fmtPct(val, decimals = 2) {
  if (val === null || val === undefined || Number.isNaN(val)) return '—';
  return (val * 100).toFixed(decimals) + '%';
}

function fmtNum(val, decimals = 2, suffix = '') {
  if (val === null || val === undefined || Number.isNaN(val)) return '—';
  return Number(val).toFixed(decimals) + suffix;
}

function fmtUsd(val) {
  if (val === null || val === undefined || Number.isNaN(val)) return '—';
  if (val >= 1e6) return '$' + (val / 1e6).toFixed(2) + 'M';
  if (val >= 1e3) return '$' + (val / 1e3).toFixed(1) + 'K';
  return '$' + Number(val).toFixed(0);
}

function flagshipFooter(meta) {
  return `FRED Treasury as-of ${meta.latestMarketDate || 'unavailable'} · Polymarket snapshot as-of ${meta.predictionMarketDate || 'unavailable'} · Refreshed ${meta.generatedAtUtc || 'unavailable'}`;
}

function buildFlagshipRegimes(data) {
  const s = data.snapshot || {};
  const poly = data.polymarket || {};
  const mc = data.vasicekMc || {};
  const opts = data.options || {};
  const history = data.crossHistory || [];
  const matched = history.filter(row => Number.isFinite(row.basisPct));
  const paired = matched.at(-1);
  const contract = poly.recessionMarket;

  const futures = s.ffImpliedMoveBps;
  const policyState = !Number.isFinite(futures) ? 'Futures reference unavailable'
    : futures < -10 ? 'Futures average below EFFR'
    : futures > 10 ? 'Futures average above EFFR' : 'Futures average near EFFR';
  const cuts = poly.fedCutsEvent?.expectedCutsBps;
  const policyText = `<strong>${policyState}.</strong> ZQ implies a monthly average of ${fmtNum(s.zqImpliedRate, 2, '%')} compared with EFFR at ${fmtNum(s.effr, 2, '%')}. The selected Polymarket calendar distribution implies ${fmtNum(cuts, 1, ' bp')} of cuts. The two numbers use different horizons and definitions.`;

  const z = s.basisZScore;
  const zNote = Number.isFinite(z)
    ? ` Z-score: ${z > 0 ? '+' : ''}${fmtNum(z, 2)}σ vs. prior matched sessions.`
    : ' A historical Z-score is unavailable.';
  const expiry = /^\d{4}-\d{2}-\d{2}$/.test(contract?.endDate) ? ` (${contract.endDate})` : '';
  const basisText = paired
    ? `<strong>${fmtNum(paired.basisPct, 2, ' percentage points')} on ${paired.date}.</strong> The daily 10Y–3M probit was ${fmtNum(paired.probitPct, 2, '%')} and the Polymarket recession contract was priced at ${fmtNum(paired.polyRecessionPct, 2, '%')}. ${matched.length} of ${history.length} trading sessions matched.${zNote} The model looks 12 months ahead. The contract has its own deadline${expiry} and settlement rules, so the gap is a descriptive comparison.`
    : '<strong>Comparison unavailable.</strong> There are no matched recession-contract prices in this window.';

  const books = (poly.orderbookDepths || []).slice(0, 5);
  const slips = books.map(book => book.slippage5kBuyBps).filter(Number.isFinite);
  const bookDate = data.meta?.predictionMarketDate;
  const liquidityDetails = [];
  if (Number.isFinite(contract?.volume24h)) liquidityDetails.push(`${fmtUsd(contract.volume24h)} in 24h volume`);
  if (Number.isFinite(contract?.spreadBps)) liquidityDetails.push(`a ${fmtNum(contract.spreadBps, 0, ' bp')} bid–ask spread`);
  const contractLiquidity = liquidityDetails.length ? `The recession contract showed ${liquidityDetails.join(' and ')}.` : 'Recession-contract liquidity figures are unavailable.';
  const sampleLiquidity = slips.length
    ? ` In the separate sample of active macro orderbooks, complete $5K simulated buys showed ${Math.min(...slips).toFixed(1)}–${Math.max(...slips).toFixed(1)} bp of slippage (${slips.length} of ${books.length} books).`
    : ' Complete $5K simulated buys are unavailable for the separate macro orderbook sample.';
  const liquidityText = `Polymarket snapshot${bookDate ? ` (${bookDate})` : ''}. ${contractLiquidity}${sampleLiquidity}`;

  const risk = mc.riskMetrics || {};
  const tlt = opts.tlt || {};
  const spy = opts.spy || {};
  const optionDescription = (name, option) => `${name} ATM IV ${fmtNum(option.atmIvPct, 1, '%')} (chain ${option.asOf || 'unavailable'}${option.carriedForward ? ', carried forward' : ''})`;
  const mcText = `<strong>Options and yield scenarios.</strong> ${optionDescription('TLT', tlt)} and ${optionDescription('SPY', spy)}. The 2,000-path historical-measure Vasicek model places the middle 90% of simulated 12-month 10Y yields at ${fmtNum(risk.p05Yield, 2, '%')} to ${fmtNum(risk.p95Yield, 2, '%')}.`;

  const spread = s.sofrMinusIorbBps;
  const fundingState = !Number.isFinite(spread) ? 'Funding data unavailable'
    : spread >= 5 ? 'Repo spread elevated' : spread <= -3 ? 'Repo trading below IORB' : 'Repo near IORB';
  const fundText = `<strong>${fundingState}.</strong> SOFR − IORB is ${fmtNum(spread, 1, ' bp')} (matched through ${data.meta?.fundingDate || 'unavailable'}). High-yield OAS is ${fmtNum(s.hyOasPct, 2, '%')} and VIX is ${fmtNum(s.vix, 1)}.`;

  const terminal = mc.fanChart?.at(-1);
  const center = terminal?.p50;
  const spot = s.dgs10;
  const direction = !Number.isFinite(center) || !Number.isFinite(spot) ? 'The model median is unavailable.'
    : Math.abs(center - spot) < 0.05 ? 'The simulated median is within 5 bp of the latest 10Y yield.'
    : `The simulated median is ${fmtNum(Math.abs(center - spot) * 100, 0, ' bp')} ${center > spot ? 'above' : 'below'} the latest 10Y yield.`;
  const watch = 'Monitoring thresholds: a 10Y–3M spread below 0 bp (about 27.3% at the inversion threshold in this daily model), or a recession contract price above 40% with more than $5K in 24h volume. Either is a reason to reassess recession pricing. Execution depth needs to be checked on that same contract.';
  const outlookText = `<strong>12-month watch.</strong> ${direction} The latest curve-model recession estimate is ${fmtPct(s.probitRecessionProb, 1)}. ${watch}`;
  return { policyText, basisText, liquidityText, mcText, fundText, outlookText };
}

if (window.Chart) {
  Chart.defaults.font.family = getComputedStyle(document.body).getPropertyValue("--sans").trim() || "system-ui, sans-serif";
  Chart.defaults.color = '#4d5c58';
  Chart.defaults.borderColor = '#dce0d7';
}
