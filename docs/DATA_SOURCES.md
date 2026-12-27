# Data sources

The collectors target public data or existing authorized access. No paid fallback was added. Provider availability, plan limits and redistribution terms were not verified offline. The existing model call is separate and can incur charges. A missing key disables the affected feed or its keyed features.
"Saved copy" is how long an earlier run may stand in when the source fails. It keeps its original dates and is named on the website and in the prompt.

| Source | Content | Nature | Key | Saved copy |
|---|---|---|---|---|
| FRED, daily | Nasdaq-100, S&P 500, VIX, VXN, 2 and 10-year yields, real yield, breakeven, high-yield spread, oil | Official data | FRED_API_KEY recommended | 7 days |
| FRED, monthly | PCE and core PCE inflation | Official data | FRED_API_KEY recommended | 45 days |
| FRED, global (new) | Dollar index, currencies, Fed and ECB policy rates, SOFR, German, UK and Japanese yields, Nikkei 225, investment-grade spread, gas, copper, financial conditions, Fed balance sheet, reverse repo, claims, retail sales, output, GDP, debt to GDP | Official data | FRED_API_KEY recommended | 14 days |
| ECB data portal (new) | Same-day euro reference rates with dollar crosses, euro area AAA 2 and 10-year yields | Official data | none | 7 days |
| US Fiscal Data (new) | Total US public debt | Official data | none | 10 days |
| ECB, Bank of England, Bank of Japan feeds (new) | Official news of the last 7 days | Official data | none | never |
| US Treasury | Par yield curve, same day | Official data | none | 7 days |
| TreasuryDirect | Note and bond auctions | Official data | none | never |
| BLS | CPI, PPI, unemployment, payrolls | Official data | BLS_API_KEY optional | 45 days |
| Release calendars | BLS, FRED release dates, FOMC | Official data | FRED_API_KEY for the FRED part | 5 days, each part on its own, future events only |
| Federal Reserve | Press releases and speeches | Official data | none | never |
| SEC EDGAR | 8-K filings of ten large Nasdaq-100 companies | Official data | CONTACT_EMAIL recommended | never |
| EIA | Oil and gas inventories | Official data | EIA_API_KEY | 14 days |
| CFTC | Weekly Nasdaq-100 futures long contracts minus short contracts by participant group | Official data | none | 14 days |
| Cboe index files | VIX, VXN, VVIX, SKEW, VIX9D, COR1M | Official data | none | 7 days |
| Cboe Insights | Market commentary | Commentary | none | own post archive |
| Atlanta Fed GDPNow | Growth estimate | Model estimate | FRED_API_KEY recommended | 14 days |
| Kalshi, Polymarket | Fed odds from both venues, CPI, PCE and payroll markets from Kalshi | Market expectations | none | never |
| Weekly calendar (wider) | Forecasts for US releases and the main releases of seven other economies | Unofficial calendar | none | never |
| Alpha Vantage | Earnings dates | Unofficial calendar | ALPHAVANTAGE_API_KEY | never |
| GDELT, Google News | News titles, one entry per story | Unverified news | none | never |

## Rules applied in code

- A newer quote wins for each currency pair, Treasury maturity, VIX and VXN. On tied dates the EU reference rate, US Treasury or Cboe wins over the corresponding FRED observation. FRED price history can also fill a failed or older Nasdaq-100 or VIX quote. The failed request remains visible. Yield and volatility checks compare matching dates. The Fed and ECB rate gap requires a common observation date.
- **What a row may support.** Measurements, documents, scheduled events, estimates and market expectations have citable rows where available. News titles and commentary supply context. Rows without a mark are official figures. `[official]` is a document, `[scheduled]` a date, `[expectation]` a market price, `[estimate]` the GDPNow model and `[unofficial]` the consensus calendar and the earnings dates. The last three never support "verified", "official" or a direction. An entry that cites a scheduled or unofficial event cannot be positive or negative.
- **Completed sessions.** FRED daily market series, the Cboe index files and the Treasury curve end at the last US session that had closed. Later rows are left out with a warning. In a saved copy, the time of its fetch decides. When the cutoff leaves a feed empty, the engine marks it unavailable. Policy series and international data follow their own release dates. The historical odds need a VIX close at most one session old.
- **Event dates.** Date and time in the brief come from the supplied row. The BLS schedule and the FOMC page decide alone for what they cover, including revisions, cancellations and rows of the unofficial calendar. Other events need a row of the FRED or unofficial calendar, an earnings date, an auction or a reported date in a sentence that names the event. A clock match alone is insufficient. Event identity includes country, private versus official survey, named issuers and auction maturity where relevant. A matching official release on the same day overrides a different time in a consensus row while retaining the estimate. A replaced time is kept in the saved brief as `corrected_from`.
- **Weekly figures.** "On the week" needs two EIA reports exactly seven days apart, a change in futures positions two reports six to eight days apart.
- **Changes.** Closes of US indices and volatility indices show a change only from the session directly before. Saved US closes must pass the same endpoint checks. Other daily series add "since" and a date when more than one session lies between two values, for example after a bond market holiday.
- **Choice of a saved copy.** The copy with the newest observation wins, whenever it was saved. A valid live answer for the same series takes precedence because a later observation may have been withdrawn. When an eligible saved series has a later observation date, the engine warns with both dates. A copy of a copy is never made. A row dated after the run is dropped, and a wrong date in the middle rejects the series.
- **Calendars.** A page without a single dated event or meeting is a failure, and so is an earnings table without its columns or without any dated row. A failed part is filled from the last run in which that part worked, so a cancelled release does not return.
- **Freshness.** A value counts as old after 5 days (daily), 12 days (daily series released weekly), 14 days (weekly), 110 days (monthly) or 280 days (quarterly). Months and quarters are counted from their first day and shown as a period, such as Nov 2025 or Q3 2025.
- Temporary errors normally receive one retry. The collector skips hosts after four consecutive temporary failures. The seven-minute budget limits new requests during structured data collection. Commentary, history, model and delivery calls have separate limits.
- Source health counts feeds that provided usable data, including partial responses. The detail column lists failed components where known. Saved copies keep their observation date and fetch time. A derived fact carries the oldest contributing fetch time if any part came from a saved copy. An unavailable source stays failed. The cache windows in the table are ceilings. The engine normally prunes snapshots after 30 days.
- SEC filings, scheduled events and central bank items have citable rows alongside numeric observations. Event dates are scheduled dates. Feed publication times are stored in UTC and shown in Central European time. Prediction prices carry the retrieval date. The close of the market is a separate field. Kalshi dollar quotes are converted to percent and legacy cent quotes already express percent.
- The configured FRED series are listed in `SERIES`, `MONTHLY_SERIES` and `WORLD_SERIES` in `sources.py`. The unkeyed path uses the FRED graph CSV endpoint. The workflow probe reports missing global series and missing ECB crosses or maturities without logging provider bodies. The engine does not use the optional Alpha Vantage news helper. No external research repository was accessed.
- A headline alone cannot establish a verified fact. Reports can be repeated or syndicated. The news count measures distinct publisher names and does not establish independent corroboration.

## Known gaps

- No free, reliable daily source for gold, UK and Japanese yields, or non-US equity indices other than the Nikkei 225 was added. The engine says so instead of guessing.
- Foreign inflation and growth figures appear only through the weekly calendar and central bank news.
- US data remains the most detailed.
