# Journal

The Journal records the owner's own decisions (Opened, Added, Trimmed, Closed or Pass) with a thesis, optionally the alert it came from, and for a real trade its day, price and shares. It is left out of the [screenshots](screenshots.md) on purpose, since it holds the owner's own positions.

## An append-only ledger

The time comes from the server, a trade price is checked against that day's range, and an entry is never edited, only corrected or withdrawn by a later row ([ADR 0025](decisions/0025-journal-ledger.md)). Log one from the Journal tab, or with "Log a decision" on an alert's page.

| Endpoint | Purpose |
| --- | --- |
| `GET /api/journal` | The ledger, with scores |
| `POST /api/journal` | Log a decision |
| `POST /api/journal/{id}/corrections` | Correct or withdraw an entry |

## Scoring

- **Against the benchmark.** Each entry is scored from its trade price, or the first close after it was logged, against QQQ and SPY over the same days, worked out from stored prices on each request ([ADR 0026](decisions/0026-journal-scores.md)).
- **Alpha and beta.** Its return is split into the part QQQ's moves explain (beta times QQQ's return) and the rest, alpha, from a regression of its daily returns once it has 20 of them ([ADR 0027](decisions/0027-journal-alpha-beta.md)).
- **The Journal page** shows each entry's return, vs QQQ, alpha, beta and whether the call was right, a record of all calls together, and a "my money" view of the positions logged with share counts against the same dollars in QQQ ([ADR 0028](decisions/0028-journal-money-view.md)).
