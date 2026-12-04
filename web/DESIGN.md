# SentinelStream UI design

This is the spec for the web UI. The UI is built directly in React with Ant Design. There is no separate design tool: reference screenshots in `web/design/reference/` show the intended feel, and this file says what to keep from them and what to ignore.

## Principles

- **A quiet, dense working tool**, closer to SEC EDGAR or a Bloomberg terminal than to a SaaS dashboard. Information lives in tables and plain text, not cards.
- **Color carries meaning only**: status, materiality, gains and losses. Everything else is neutral.
- **Show only real data.** No placeholder metrics, no invented system telemetry (latency, feed or node names, "LIVE" badges), no fake keyboard shortcuts. If the backend does not provide a value, the UI does not show it.
- **Hide what is unfinished.** No "coming soon" sections or dead controls. A later milestone adds its own UI.
- **No trading language** (ground rule 7): never "buy", "sell", "signal" or "recommendation". Use "filing", "material", "flagged".

## Theme

**Colors.** `web/design/tokens.json` is the only source of color. Tailwind (`tailwind.config.ts`) and Ant Design (`src/antdTheme.ts`) both read from it. Semantic use:

| Color | Used for |
| --- | --- |
| Accent (`semantic.info`) | Links, focus rings, the selected nav tab, the selected row. Nothing decorative. |
| Amber (`semantic.warning`) | High materiality, `partial` runs |
| Red (`semantic.negative`) | `failed` runs, errors, negative returns |
| Green (`semantic.positive`) | `succeeded` runs (muted), positive returns |
| Neutral grey | Low materiality, `pending` and `skipped` runs, all other numbers |

**Typography.** One family in two cuts, self-hosted through `@fontsource/ibm-plex-sans` and `@fontsource/ibm-plex-mono` (SIL OFL 1.1; no font CDN). The aim is soft and readable, not a terminal look:

- **IBM Plex Sans** for all text, including numbers, times, tickers and form types. Set `font-variant-numeric: tabular-nums` globally so numbers align in columns without a monospace font.
- **IBM Plex Mono** only for identifiers: accession numbers, CIKs, trace IDs, task names and JSON.
- Table headers use normal sentence case, never uppercase or letter-spaced.

| Style | Size / line height | Weight |
| --- | --- | --- |
| Page title | 20 / 28 | 600 |
| Section title | 14 / 20 | 600 |
| Body and table cells | 13 / 20 | 400 |
| Secondary text, tags, table headers | 12 / 16 | 400 (headers 500) |

Nothing is smaller than 12px.

**Size and shape.** These are dense on purpose; they are what keeps Ant Design from looking like a stock admin template.

- Control height 28px (small 24px, large 32px). Table rows about 32px.
- Border radius 2px everywhere, including tags and buttons.
- 8px spacing grid, 4px inside tables and tags. Page padding 24px (16px below 640px wide).
- No shadows. Depth comes from 1px borders and the three background steps in `tokens.json`.
- Reference width 1440px. Content spans the full width, except the sign-in form.
- **Phones** (below 768px wide), mainly for opening an alert from a Slack link: the page never scrolls sideways. The top bar takes two rows (the wordmark, which never wraps, with the zone toggle and user menu, then the five tabs, closer together). A table wider than the screen scrolls sideways inside its own box, with its columns sized to their content so none is squeezed away. The Filings list becomes a stack of rows (see Events).

**Changes needed in code** (current values → spec):

- `src/antdTheme.ts`: `controlHeight` 40 → 28, `controlHeightSM` 32 → 24, add `controlHeightLG` 32, `borderRadius` 4 → 2, `borderRadiusLG` 6 → 2, `fontSize` 14 → 13, `fontFamily` Inter → IBM Plex Sans, Table `cellPaddingBlock` 10 → 6, `boxShadowSecondary` → `none`.
- `design/tokens.json`: sans font Inter → IBM Plex Sans, mono font JetBrains Mono → IBM Plex Mono; text styles and radii to the tables above.
- `src/index.css`: `font-variant-numeric: tabular-nums` on `body`.
- `src/index.css`: `.sentinel-tag` font size 10px → 12px.

## Layout

- **Top bar** (48px, full width, bottom border): the text wordmark "SentinelStream" on the left; nav tabs **Events, Watchlist, Journal, Tasks, Glossary**, with a 2px underline on the active tab (clicking the selected tab from one of its sub-pages, such as an open filing or a ticker page, returns to the tab's own page); on the right, a user menu showing the username, with "Sign out". Left of the user menu, a small ET | AEDT toggle for the time zone (hidden when the browser's own zone is US Eastern). Nothing else goes in the top bar.
- **Page**: a title row (title plus a muted count, e.g. "Journal · 15"; Events puts its counts on its tabs), an optional filter row, then content. Pages scroll normally. There are no docked panes, no command palette and no keyboard-shortcut bar.
- **Times**: stored in UTC. Shown in US Eastern by default (`14:32 ET`), or in the browser's own zone (`14:32 AEDT`; AEST in winter, as Intl follows daylight saving) when the viewer picks it with the ET | AEDT toggle in the top bar. The choice is remembered per browser. Today: the clock time with a muted relative time (`8m ago`). Earlier: `Nov 23 14:32 ET`. Hovering a time shows the same moment in the other zone. Schedules tied to the US market keep ET ("Weekdays 18:30 ET"). The accepted-date filter uses calendar days in the zone shown. Durations: `3.4s`.
- **States**: every data view has a loading state (Table `loading`), an empty state (one line of muted text, no illustration) and an error state (inline Ant Design `Alert` with a Retry button).

## Pages

### Sign in (`/login`, M0)

- A 360px form in the centre: the text wordmark, username, password, and a "Sign in" button. No tagline, no illustration, no shadow, no sign-up or password reset.
- Errors appear inline above the button: "Incorrect username or password". On HTTP 429: "Too many attempts. Try again in N minutes", and the button is disabled.

### Tasks (`/tasks`, M0)

Data: `task_definitions`, `task_runs`.

- **Task definitions** table: Task (mono) · Schedule ("Every 5 min", "Weekdays 18:30 ET") · Trigger (Manual / Automatic) · Next run · Last status · a "Run now" button. "Run now" inserts a pending run and the API returns 202 (ground rule 4).
- **Run history** table, every run newest first, filterable by task and status: Started · Task · Mode · Status · Duration · Fetched · Inserted · Deduped (right-aligned, neutral) · Error (one line, truncated; hovering shows the full message).
- Status tags: `succeeded` muted green, `partial` amber, `failed` red, `running` accent, `pending` and `skipped` grey.
- Clicking anywhere on a row (or its +) expands it. The expanded row shows the trace ID (UUID, with a Copy button), the full error message, and `meta` as formatted JSON, plus "Run again", which queues a new run with the same parameters. There are no per-step timings: `task_runs` does not record them.
- While any run is pending or running, the page polls every 10 seconds.

### Events (`/`; Filings in M0–M1, News in M5)

Everything that happened to the watchlist companies, one source per tab. An **alert** is the High subset that is pushed to Slack; the page shows more than that, so it is called Events, after the `events` index it reads (ADR 0029). The tab in the top bar is **Events**.

```
Events                          Polls every 5 min · last ran 1m ago · next in 4m   Updated 1m ago   ⟳ Refresh
──────────────────────────────────────────────────────────────────────────────────────────────────────────────
 News · 22 High today    Filings · 1 High today                                       Slack news alerts ◉
 ━━━━━━━━━━━━━━━━━━━━
 [ All companies       ▾ ]   Importance  High | All     Scope  About the company | All mentions
──────────────────────────────────────────────────────────────────────────────────────────────────────────────
 Published · Company · Headline · Outlet · Importance                        (the selected tab's table)
```

From top to bottom:

- **Title row:** "Events" with no count; the counts are on the tabs, and the total is in "1–50 of 4,665" under the table. On the right, freshness for the selected tab: its poll line, "Updated 4m ago" for the list shown, and a **Refresh** button (see each tab).
- **Tabs:** Ant Design `Tabs` with the 2px accent underline used by the top bar, directly under the title row, so which source is shown is the first thing read. **News** first and the default, then **Filings**, kept in the address (`?view=filings`; News, the default, is left out, and older `?view=news` links still work).
- **Why News first:** there is news about the watchlist every day, while High filings come a few times a week and each one already reaches Slack within minutes. The page is for the daily look at what's new; the rare filing is made hard to miss by its count instead.
- **Counts:** each tab adds "· N High today" when N > 0: stories first seen, or filings accepted, today in New York and High for a watchlist company. News's count is muted, since there is High news most days. Filings's count is amber (`semantic.warning`, the High color), since a High filing is rare and was pushed. Both are re-counted every minute from the list endpoints with today's date and High; no new API.
- Switching tabs keeps the companies and drops the other tab's filters. An open filing always shows the Filings tab.
- **Filter row:** the company select first, then the selected tab's filters. A Segmented whose options don't name it gets a muted 12px label in front ("Importance", "Scope", "Materiality"), so neighbouring High | All and About the company | All mentions controls read as different things.
- **Companies:** an Ant Design `Select` in multiple mode, 240px wide, with search, placeholder "All companies", and options "NVDA · NVIDIA Corp" matched on ticker or name. Selected companies show as tags inside it, as many as fit on its one line, then "+2", so it never grows taller. Several can be on; clearing it shows all companies. It scales to any watchlist size, which a row of chips does not. A ticker in the address that is no longer on the watchlist stays selected, so it can be removed. Kept in the address as today (`?ticker=NVDA&ticker=AMZN`).
- **On a phone**, the tabs stay one row, and the company select and each filter take the full width, one per line.

#### News tab (default, M5)

Watchlist news from Finnhub (ADR 0032).

- **Freshness:** the poll line is the news poll's ("Polls every 5 min · last ran 1m ago · next in 4m", or "News polling is off"), re-read every minute. The list is kept in memory and changes only on Refresh, as on the Filings tab.
- **High news by default**, like High filings on the Filings tab: an Importance Segmented, **High** (default) or **All** (`importance=all` in the address). An empty default list reads "No High news yet".
- A Scope Segmented: **About the company** (default: the company leads the headline or is named as $TICKER) or **All mentions**, kept in the address (`scope=all`; the default is left out).
- **Slack news alerts** switch at the right end of the tab strip, shown only on this tab and apart from the filters, since it is a setting and changes nothing in the list (step 3a): on, or off with "Off since 14:20 ET (admin); filings still go to Slack" in muted text beside it. It saves at once and takes effect before the next news message; filing alerts never read it, and turning it back on sends no backlog. On a phone it sits under the filters.
- One table, newest first by publication, with the same day headings as the Filings tab: Published (clock time; a muted "History" line for stories loaded with a company's first news) · Company (one line per linked company; "· Mentions" or "· In summary" muted when it isn't the subject, with the reason on hover) · Headline (a link to the article in a new tab, over a muted line of its summary) · Outlet ("Yahoo", "Benzinga + Yahoo", "Yahoo + 2 more") · Importance (`High` amber, `Medium` and `Low` neutral; hovering shows the kind of event and reason, the quoted words, and "Judged by Claude Haiku" or "Judged by keyword rules (why)"; a muted dash for history, which is never judged, and for a story not judged yet).
- Rows don't open a detail: the headline is the link. On a phone: "NBIS · Yahoo", the headline, then the clock time.
- Empty: "No news yet", or "No news matches these filters". Slack status joins in a later M5 step.

#### Filings tab (`/?view=filings`)

Data: `filings` plus the M1 materiality and notification records.

**Description** says what every filing is, in plain words: an 8-K's items with their titles from Form 8-K, one per line; a Form 4's trades by kind, largest first, at most two kinds then a count ("Sale 12,000 sh, withheld for tax 1,200 sh"), over a muted line naming who filed it and their role, from the Form 4 XML; any other form, what it is for ("Notice of a planned sale of restricted or control shares" for a 144, "(amended)" for an amendment). A form not yet described is a muted dash. A filing linked to several watchlist issuers shows each ticker. **Materiality · Slack** is one cell: the tag (High if the rules flag it for any linked issuer, a dash until the filing is classified; hovering shows the rule's reason), and for a High filing what happened in Slack: "Pushed" with the Slack time, "Queued" while waiting (hover for the last error), "Skipped" for an alert that will never be sent (hover for why), "History" when every company loaded it as history, or "Not queued yet" in the moment before the poll queues it. A Low filing is the tag alone: Low is never pushed. Hover explanations use Ant Design tooltips, which appear at once; a native `title` waits about a second and is easy to miss.

- One table, newest first, never grouped by company or materiality: Accepted · Ticker · Form · Description (e.g. "Item 5.02 · Departure of directors or officers", "Open-market purchase 12,400 sh") · Materiality · Slack (`High` amber with its Slack status, `Low` neutral) · "SEC ↗" link to the filing.
- **On a phone** the table becomes a stack of rows under the same day headings: "NVDA · 8-K"; the first line of the Description, with "+2 more" for further 8-K items; then the clock time and the Materiality · Slack cell. Tapping a row opens the detail full screen.
- **Day headings:** a row spanning the table starts each calendar day in the zone shown ("Today · Mon, Nov 30", "Yesterday · Sun, Nov 29", "Wed, Nov 25", with the year when it isn't this year), on the surface background and not clickable. Accepted then shows the clock time only ("16:10 ET", with "8m ago" today); hovering still gives the date and time in the other zone. Pagination sits under the table, since the headings are extra rows.
- Filters after the company select: Materiality Segmented (High / Low / All), form type select, date range.
- **The list shows High filings by default**: that is what was pushed or would be. Low and All are one click away. An empty default list reads "No High filings yet".
- High means materiality rules v0 only: 8-K items 1.01, 2.02, 4.02 and 5.02, and Form 4 open-market purchases (code P). Everything else is Low.
- Each row ends with a **Details** link (opens Filing detail) and "SEC ↗" (opens EDGAR); clicking anywhere else on the row opens Filing detail too, unless text is being selected.
- The filters live in the address (`/?view=filings&ticker=NVDA&materiality=all&page=2`; High, the default, is left out, and older links with `materiality=high` still work), and a filter change replaces it rather than adding a history step, so Back and bookmarks return to the same filtered list. An older address with Filings filters (`materiality`, `form`, `from`, `to`) and no `view` opens the Filings tab, since Filings used to be the default.
- **Freshness:** the poll line is the SEC poll's ("Polls every 5 min · last ran 2m ago · next in 3m", re-read every minute). A list once loaded is kept in memory for the session, so returning to it (from a filing, or from another tab) shows it at once, as it was. It changes only on Refresh. Each minute a quiet check asks whether newer filings match the filters; if so, an info line says "3 new filings since this list was loaded" with **Show** (back to page 1, reloaded). The table never reorders on its own while it is being read.

### Filing detail (`/filings/:accession`, reading pane)

Opening a filing slides its detail in from the right while the list narrows to a 220px column beside it, on the same page: the list is never reloaded or scrolled away. The address becomes `/filings/<accession>` with the list's filters kept (`?materiality=high`), so a link from Slack, the Journal or a bookmark opens the same view. The Events tab stays selected. Older `/alerts/<accession>` addresses, from bookmarks and browser history, redirect to `/filings/<accession>` with their query kept; links inside the app (Journal, Log a decision) point at `/filings/` directly.

- **The narrow column:** the same day headings, and one row per filing on the page, two lines: "NVDA · 8-K" (with "High" in amber when it is) and the accepted clock time. The open filing is marked with the accent rule and kept in view. Clicking a row opens it. Under the rows, "1–50 of 4,665". While open, the filter row collapses to one muted line ("Filtered: NVDA · High").
- **Moving:** ↑ and ↓ (or **‹ Newer** and **Older ›** in the pane's toolbar) open the next filing up or down; past the end of a page they load the next or previous page and open its first or last filing. Arrow keys are left alone while a text field, select or date picker has focus. Moving replaces the address, so Back closes the pane rather than stepping back through each filing.
- **Closing:** × in the toolbar, Esc, browser Back, or the Events tab. The full table returns as it was, at the same scroll position. A muted "↑ ↓ to move · Esc to close" sits by the toolbar on wide screens.
- The column and the pane scroll separately and fill the window's height. Below 768px wide there is no room for both: the pane takes the screen, with "← Events" above it.
- Details already opened this session are kept in memory, so stepping back to one is instant; Refresh forgets them.

The pane's content, in reading order: what the filing is and says, then what followed similar filings, then the record of how it was found and pushed, folded away.

- **The header:** tickers and form ("AMZN · Form 4") as the title; under it the same Materiality · Slack cell as the list (the tag, and for a High filing Pushed with its time, Queued, Skipped, History or Not queued yet), with "· 4m 10s after EDGAR accepted it" when it was pushed; for a high filing "Flagged:" with the rule that matched.
- **What it says:** the same lines as the list's Description (each 8-K item with its title; a Form 4's trades over a muted line naming who filed; otherwise what the form is for). Then one row of links: "Read the filing on SEC ↗" (the primary document, else the filing index), "Key financials:" each ticker's ticker page (M3), and "Log a decision:" each ticker's Log a decision page with this alert attached (M4).
- **Form 4 transactions** (only when stored): reporting owner and role, security, date, code with SEC's meaning ("P · Open-market or private purchase"), shares (+ acquired, − disposed), price, shares owned after, direct or indirect.
- **What followed similar filings** (M2, high filings only), from `base_rates` in the detail API (ADR 0018): a Segmented toggle for the filter setting ("$5+ and $1M+ a day", the default, or "All stocks"); then for each high event, its label ("Insider open-market purchase", "8-K item 2.02 …"), a muted line saying which past filings the numbers are based on ("Based on past filings from companies in the same broad industry (SIC group 36, which includes …)" or "Based on past filings from all US-listed companies (fewer than 30 in this company's industry, so pooled)") and when they were calculated, and a table: After (1, 5, 20, 60 sessions) · Past filings · Average vs QQQ · Median vs QQQ · Beat QQQ · 95% range · vs SPY · Average cost. Returns are signed percentages, green above zero and red below; a range with too few months is a dash explained on hover; each header has an ⓘ in plain words. A muted footnote says the returns are after costs and minus QQQ's over the same days, so the market's own moves are taken out, and are what followed past filings, not a forecast, with a link to the glossary. A high filing with none yet says so in one muted line.
- **Filing record**, a collapsed section whose heading says what is inside ("when EDGAR accepted it, when it was seen and pushed, its identifiers, and the company it is listed under"). Whether it is open is remembered per browser, so someone checking delivery times keeps it open while stepping through alerts. Inside:
  - An Ant Design `Descriptions` block: accepted by EDGAR, pushed to Slack (time, Queued or Skipped, with the reason on hover), first seen by the poller, detection delay (`first_seen_at - accepted_at`; "History" for filings loaded as history, where the gap says nothing about polling), acceptance to Slack (the M1 10-minute target), Slack attempts, accession number (mono, copyable), filer CIK, filing date, period of report, primary document and the filing index (links to SEC).
  - **Companies it is listed under**: one row per linked issuer with its own materiality, the rule's reason, whether it was news or history for that issuer, and when it was first seen.

### Watchlist (`/watchlist`, M1)

Data: `instruments` with their onboarding status (ADR 0010), newest filing and price coverage.

- An "Add ticker" input (what is typed is uppercased) and button at the top. The API checks the symbol with SEC before storing anything, so the table only ever holds real tickers. A refusal appears inline next to the input, and nothing is added: "XYZQ: not found on any US exchange", a fund, a duplicate ("NVDA is already on the watchlist"), a benchmark, a malformed symbol, or "Could not reach SEC to check MSFT. Try again in a minute." A valid ticker appears at once with its name and SEC identity, as Pending, and onboarding loads its history.
- **Tracked** table: Ticker · Name · Filer type (Domestic / Foreign private) · CIK (mono) · Onboarding (Pending grey / Backfilling accent / Ready muted green / Failed red) · Last filing (form plus time) · actions. Under the status, one truncated line gives `onboarding_error` (red for Failed, amber for a transient error while Backfilling), with the full text on hover. "Retry" appears for Failed rows and rows with an error. "Remove" is a neutral text action with a confirmation; it sets `active = false` and keeps history.
- Plain-language help on hover: an ⓘ next to CIK, Filer type and Onboarding explains the column (the Onboarding one gives the flow, Pending → Backfilling → Ready, or Failed), and each status tag says what it means and what happens next. A Backfilling row with an error says it waits for the daily setup run or Retry, instead of "Next: Ready".
- No per-step progress: `instruments` records the status, not the step in progress, and a ticker takes seconds. The page refreshes every 5 seconds while any ticker is pending or backfilling.
- **Benchmarks** table (QQQ, SPY): Ticker · Name (from Massive; an ETF has no SEC issuer) · Price history (status, then "501 daily bars · Nov 26, 2024 – Nov 25, 2026"). Benchmarks cannot be removed.

### Glossary (`/glossary`)

The text of `docs/glossary.md`, the one source for both GitHub and the app: plain-language meanings of every term the app uses, grouped as SEC and filings, Company financials, Alerts, Prices and markets, Research, and The app.

- **Two columns.** On the left, a topic list (200px) that stays in view while the page scrolls: each topic with its term count, the one being read marked with the accent rule; clicking jumps to it. On the right, the terms as dictionary rows separated by 1px rules: the term in bold, with what an abbreviation stands for in muted 12px text under it, in a 200px column; then the meaning, a muted **Example:** line, and **See also:** links to related terms.
- **Search** above both columns narrows them to terms whose name, expansion, meaning or example contains every word typed, and says "3 of 62 terms". Following a See also link clears the search, so the term it names is there.
- Each term and topic has an anchor (`/glossary#cik`, `/glossary#research`), so other pages can link to it.
- The file may only use the Markdown the page renders: headings, paragraphs, bold and code. Under a term, paragraphs starting `**Short for:**`, `**Example:**` and `**See also:**` (names separated by semicolons) become those fields. A test fails on anything else, or on a See also that names no term.
- **On a phone** (below 768px) it is one column: the topics wrap in a row of links above the terms, each term sits above its meaning, and the search box is full width.
- No cards, category labels, telemetry or keyboard shortcuts.

### Ticker (`/watchlist/:symbol`, M3)

Opened from a ticker on Watchlist (a link once SEC has tied it to a company) or from "Key financials:" on Filing detail. The Watchlist tab stays selected.

Data: `GET /api/instruments/{symbol}/financials` (ADR 0020), from `xbrl_facts`.

- "← Watchlist", then the ticker as the page title, with a muted line: company name · filer type · CIK.
- **Key financials**, with a Segmented toggle: Quarters (default, the latest 8) or Fiscal years. The choice is in the address (`?basis=annual`), replacing rather than adding a history step. A foreign private issuer files only annual reports with XBRL, so it gets fiscal years and a muted line saying why, with no toggle.
- One table: metrics down the side (each with an ⓘ giving its definition), periods across, newest first. Each header is the filing's own fiscal label ("Q3 FY2027", "FY2026") over a muted "Ended Oct 26, 2026". Period columns are 140px; spare width stays empty on the right.
- Every number is a link to the filing it came from (for a worked-out value, the most recently filed source). Hovering shows the exact figure, how it was arrived at (as filed; a longer period minus the part before; worked out from several values) and each filed value used: concept, period, form and filing date. Numbers stay neutral apart from the link color: a loss shows a minus sign, not red.
- An empty cell is a muted dash, with why on hover: nothing filed for that period, or for a fourth quarter's EPS, that per-share figures can't be split by subtraction.
- A muted footnote: the latest 8 periods at most, newest first, as filed in XBRL, restatements replace earlier figures, click for the filing, hover for the figure; a link to the glossary's Company financials topic.
- **Changes in the 10-K** (`GET /api/instruments/{symbol}/tenk-changes?item=1A|7`, ADR 0023), under Key financials. A Segmented toggle: Risk factors (default) or MD&A, kept in the address (`?item=7`).
  - One line names the two 10-Ks ("Risk factors in the 10-K for the year ended Dec 31, 2025, filed Feb 6, 2026, against the one filed Feb 7, 2025"), with links to the section in this year's and last year's document, opened at its heading. A muted line gives the counts: changed (and how many only in figures or dates), added, removed, unchanged.
  - **Summary** (M3 stretch, ADR 0024), when one has been written: a bordered box, at most 880px wide, titled "Summary", with up to six bullet points from Claude. Each point ends with links such as "[4] [5]" to the changes it cites; each change shows its number at the left of its row and is highlighted when linked to. A muted footnote names the model and date, says it was written from the changes shown (not the whole 10-K), how many points were left out for lacking a valid citation, and to check a point against its changes. A summary whose points were all rejected, or that the model declined, is one muted line instead; no summary yet shows nothing.
  - Changes in figures or dates only are hidden behind a checkbox with their count.
  - Changes are grouped under the heading they fall under (a risk title or a sub-heading such as "Overview"; "Start of the section" before the first), in this year's reading order.
  - Each change: a tag (Added green, Removed red, Changed neutral, with what it means on hover), the text (a changed paragraph word by word: struck-out words on a faint red, added words on a faint green), then a muted line with the paragraph number in each year, the share of words that stayed, and a link to the section in the 10-K it is in. Text is at most 880px wide; on a phone the tag sits above it.
  - No comparison: one muted line, saying a 20-F filer is not compared yet, or that two years of 10-Ks are needed.
  - A muted footnote: paragraphs are matched by wording, not by a model; figure tables are left out; a link to the glossary.

### Journal (`/journal`, M4)

The owner's own decisions (ADR 0025). Data: `GET /api/journal`.

- Title "Journal · N", with a primary "Log a decision" button on the right. Under it, a ticker select (in the address, `?ticker=NVDA`, replacing rather than adding a history step) and a muted line naming the tickers with an open position ("Open positions: NVDA", or "No open positions").
- Data: `GET /api/journal` (`?symbol=` when filtered, so the summaries cover the same entries), with scores, alpha and beta, the combined record and the money view (ADRs 0026–0028), worked out on each load.
- **Record of calls** (when any entry is measured): one plain paragraph, counts first: "8 of 12 measured entries have 20+ trading days: 5 right (green), 3 wrong (red). Average alpha of the calls: +2.1%. Beta of what you held: 1.42, over 230 days. 4 more are too early to judge." A muted line says each entry counts once, what alpha is, how Trimmed, Closed and Pass are judged, and to read the counts first. At most 880px wide.
- One table, newest first: Logged (time) · Ticker (link to its ticker page) · Action (neutral tag with what it means on hover; a red "Withdrawn" tag beside it, with the reason on hover) · Thesis (up to three lines; "Corrected" in muted text when it was; "From 8-K · Nov 19, 2026" under it, linking to Filing detail) · Trade ("Nov 20, 2026 · $185.25 · 12.5 sh"; "Next close" muted, explained on hover, when no trade was given; "Not a trade" for a Pass) · Return · vs QQQ · Alpha · Beta · Call · a **Details** link. Score headers have an ⓘ in plain words.
  - Return, vs QQQ and Alpha are signed percentages, green above zero and red below. Hovering Return gives where it started (your trade price or the close) and ended (the Closed entry or the latest close), the dates and sessions, and QQQ's and SPY's returns over the same days; a trade price outside its day's range is marked "*" and explained. Hovering Alpha gives the split ("Return +12.0% = market part +9.0% + alpha +3.0%"), beta × QQQ, and r² with the day count.
  - Before a close to start from: "Waiting" (muted, explained on hover). Under 20 trading days: Alpha "Too early" (muted, with the day count on hover), Beta and Call a dash. Withdrawn entries have no score.
  - Call is "Right" (green) or "Wrong" (red), with the rule for that action on hover.
- **My money** (when there are positions), under the entries: Ticker (filters the page) · Position ("Open · Nov 20, 2026 – now"; a left-out one says why under it) · Put in · Taken out · Value now · Profit · Same money in QQQ · Difference, with a total row for the complete positions. A muted footnote says how "Same money in QQQ" works, that it is complete only if every trade is logged with its share count (and how many positions are left out), and that dividends are not included.
- Details expands the row: who logged it and when; **As first logged**, with the original thesis or alert, if a correction changed it; every correction with its time, who and the reason; then the actions "Correct the thesis", "Remove the alert link" (when linked) and "Withdraw". Each opens a small inline form that asks for a reason, says the original stays visible (or, for Withdraw, that the entry stays listed and stops counting), and shows a refusal inline. A withdrawn entry has no actions.
- A muted footnote: the entries are your own decisions; each is logged at the server's time and never edited; a trade's price is checked against that day's prices; returns are price changes from stored daily prices, worked out on each load, without dividends; a link to the glossary's Journal topic.
- The entries table scrolls sideways below 1400px, so the thesis keeps room to read.
- Empty: "No decisions logged yet" (or "No entries for NVDA").
- No buy or sell language beyond the action names.

### Log a decision (`/journal/new`, M4)

Opened from "Log a decision" on Journal (`?ticker=` when filtered) or from Filing detail (`?ticker=NVDA&alert=<accession>`). The Journal tab stays selected. A single column, at most 640px wide.

- "← Journal" (or "← Filing" when opened from one), then the title.
- **Ticker:** a select of ready watchlist companies only, and a muted line saying whether it has an open position in the Journal.
- **From alert** (only when opened from one): the form and items, linking back to the alert, its acceptance time, and "Don't link" (and "Link it again"). An alert filed for another ticker says it won't be linked.
- **What you did:** Opened · Added · Trimmed · Closed · Pass as a button group. Actions the position doesn't allow are disabled, with why on hover. The chosen one's meaning is shown under it.
- **Thesis:** a text area with a character count (4,000 at most).
- **Trade details (optional)**, not for a Pass: trade day (future days and weekends disabled), price per share and shares, with a muted line saying they are as traded and checked against that day's low–high range (a trade today is checked after the close).
- Errors, from the page or the API, appear inline above the buttons. "Log decision" (primary) and "Cancel"; a muted line says the entry is logged at that moment and can't be edited, only corrected or withdrawn, and that without a trade day and price it is measured from the first close after it. On success, the Journal opens filtered to the ticker.

## Reference screenshots

`web/design/reference/` holds early mockups at 1440px wide. **Follow this file wherever a screenshot disagrees with it.**

| File | Keep | Ignore |
| --- | --- | --- |
| `alerts.png` | Table density, form tags, time column format | Uppercase monospace headers and monospace numbers (see Typography), three-level materiality, "Synthesized summary" column, the wrapped filter rows, the price tape, "LIVE" and latency badges, the shortcut bar and footer |
| `tasks.png` | Definitions table, runs table, status tags, the expanded row with error and JSON | `sync_watchlist_metrics`, "Execution pipeline steps" cards, run and node IDs, Celery, Redis and worker names, green inserted counts, the top bar style |
| `watchlist.png` | Add-ticker input with inline error, onboarding `Steps`, the benchmarks section | Company names for SPCX and ANT (SpaceX, Anthropic), "Section 01 /" labels, the capacity limit, the filer filter, "Refresh status", 5y backfill text, all telemetry |
| `signin.png` | Centred narrow form | The tagline, the "Enter ↵" hint, the shadow |
