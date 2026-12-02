# 0033: Rules-based sentiment v1 for news, as a recomputable layer

Status: accepted with #104, 2 Dec 2026. Built in M5 week 2.

## Context

M5 asks for "rules-based sentiment v1 (carried over from the prototype) as a versioned derived layer that can be recomputed from the raw payloads". The prototype has two engines in `analysis/sentiment.py`: weighted keyword rules (`rules-v1`) and FinBERT. FinBERT stays in the prototype (CLAUDE.md, with torch and transformers), so only the rules come across. News now arrives from Finnhub as stories (ADR 0032), with each article's text kept unchanged in `raw_items` and S3 (ADR 0030).

## Decision

**The prototype's rules, unchanged.** The same 18 positive and 19 negative terms with their weights, whole-word matching (phrases as written), the score `(positive - negative) / max(positive + negative, 1)`, the thresholds (0.15 or more positive, -0.15 or less negative) and the confidence (0.45 with no term, 0.55 to 0.95 with more weight found). The terms that matched are stored, so every label can be explained.

**One sentiment per story,** from its first article's headline and summary: the text the importance step reads (ADR 0032), parsed unchanged from the raw payloads.

**A versioned layer.** `news_sentiment` holds one row per story and rules version (`rules-v1`). A new version scores every story again from the stored text; rows of older versions stay, so results can be compared. Re-parsing the raw payloads themselves, after a change to how articles are parsed, would be a separate one-off job reading S3; it isn't built, since nothing has needed it.

**A task on the research queue.** `score_news_sentiment` runs every 10 minutes and scores up to 5,000 stories without a row for the current version, newest first, history included. It calls no provider, so the news poll's 30-second budget is untouched. The module lives in `ingestion/`: it derives from a story's own text, so the as-of rule for research studies (ground rule 2) has nothing to guard, and it sits with the rest of the news processing.

## Consequences

- A rough, explainable signal, not a judgement: "record" and "cut" count the same in any sentence, and v1 has no word endings ("expands" is not "expand"). It isn't used for alerts or importance, which Claude Haiku judges (ADR 0032).
- Not shown in the app yet; the layer is there for research and for a later view.
- The backfilled year (tens of thousands of stories: the backfill runs averaged about 25 articles per company-day) is scored over some hours of runs; each run takes seconds.
- A better rule set is a new version, compared against v1 on the same stories before anything uses it.
