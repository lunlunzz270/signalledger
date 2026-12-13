# SignalLedger

Zilun Chen’s quantitative finance portfolio for FINTECH 534. The flagship study compares U.S. recession and rates signals with the Treasury curve and Polymarket. SOFR Desk studies the financing corridor and quarter-end recovery. Macro & Metals tracks cross-asset returns and rolling real-rate sensitivity.

## Preview locally

Open `index.html` in a browser and keep the project folders alongside it. The site includes data snapshots and Chart.js for local use. For a hosted-style preview, run `python3 -m http.server 8000` from this directory and visit `http://localhost:8000/`.

## Refresh and publish

- `pip install -r requirements.txt` installs the flagship and metals data dependencies.
- `python3 update_data.py` refreshes the flagship and metals data. Polymarket history is fetched from the [Data API V2](https://docs.polymarket.com/api-reference/markets/get-a-tokens-price-history). `python3 update_sofr.py` refreshes the FRED funding data independently.
- Each updater writes both the hosted JSON and its matching local JavaScript snapshot.
- GitHub Pages uses **GitHub Actions** as its source. The workflow refreshes on U.S. weekdays and on manual dispatch. It commits updated datasets and publishes the staged website in the same run. Reported market dates can lag the refresh time because sources release on different calendars.

## Research conventions

- **Flagship.** The NY Fed-style probability is a daily approximation of the published monthly yield-curve approach. The displayed contract and curve model use separate horizons. Basis Z-scores compare the latest matched difference with up to 90 preceding matched observations. The barrier lab estimates historical first-passage probabilities. Its pricing-measure column applies a user-specified probability adjustment.
- **SOFR Desk.** An event spike is a day-zero spread at least 1 bp above its prior five-session median. Recovery is the first day that reverses 75% of that increase, observed through day +5. Period summaries report spike counts and how many recovered.
- **Macro & Metals.** ETF curves are based on close-to-close prices. The 60-session regressions fit GLD and GDX log returns against TIPS yield changes. A rolling one-day-ahead model produces the residual series. The scenario lab applies these historical coefficients to user inputs.
