import { apiFetch } from "./client";

/** How a story was linked to a watchlist company (ADR 0032). */
export type LinkMethod = "headline_start" | "cashtag" | "headline" | "summary";

export type NewsLink = { ticker: string; confidence: number; method: LinkMethod };

export type Importance = "high" | "medium" | "low";

/** How important the story is for a company it is about (ADR 0032, step 2). */
export type NewsScore = {
  ticker: string;
  importance: Importance;
  event_type: string;
  reason: string;
  /** The words from the headline or summary that show the event. */
  evidence: string | null;
  scorer: "claude" | "rules";
  /** Why the rules judged it instead of Claude, when they did. */
  fallback_reason: string | null;
};

export type NewsStory = {
  id: number;
  headline: string;
  summary: string | null;
  url: string | null;
  outlets: string[];
  item_count: number;
  published_at: string;
  first_seen_at: string;
  /** Loaded on the company's first poll, so never news to push. */
  history: boolean;
  links: NewsLink[];
  /** null until judged, and always for history. */
  score: NewsScore | null;
};

export type NewsPage = { items: NewsStory[]; total: number };

/** "about": the company leads the headline or is named as $TICKER; "all": any mention. */
export type NewsScope = "about" | "all";

export type NewsFilters = {
  tickers: string[];
  scope: NewsScope;
  /** "high": only stories judged High for a chosen company; undefined: all. */
  importance?: "high";
  /** A New York date ("YYYY-MM-DD"): only stories first seen from that day on. */
  seenSince?: string;
  limit: number;
  offset: number;
};

export const NEWS_POLL_TASK = "ingest_news";

export function newsQuery(filters: NewsFilters): string {
  const params = new URLSearchParams();
  for (const ticker of filters.tickers) params.append("ticker", ticker);
  params.set("scope", filters.scope);
  if (filters.importance) params.set("importance", filters.importance);
  if (filters.seenSince) params.set("seen_since", filters.seenSince);
  params.set("limit", String(filters.limit));
  params.set("offset", String(filters.offset));
  return params.toString();
}

export function listNews(filters: NewsFilters): Promise<NewsPage> {
  return apiFetch<NewsPage>(`/api/news?${newsQuery(filters)}`);
}

/** In plain words, how surely the story is about the company, and why. */
export function linkLabel(link: NewsLink): { label: string; why: string } {
  switch (link.method) {
    case "headline_start":
      return { label: "About", why: "The headline starts with the company's name" };
    case "cashtag":
      return { label: "About", why: `The story names $${link.ticker}` };
    case "headline":
      return { label: "Mentions", why: "The headline names the company, but it isn't the subject" };
    case "summary":
      return { label: "In summary", why: "Only the summary names the company" };
  }
}

/** "Yahoo", "Yahoo + Benzinga", "Yahoo + 2 more". */
export function outletLabel(outlets: string[]): string {
  if (outlets.length === 0) return "";
  if (outlets.length <= 2) return outlets.join(" + ");
  return `${outlets[0]} + ${outlets.length - 1} more`;
}

const EVENT_LABELS: Record<string, string> = {
  results: "Results",
  guidance: "Guidance",
  acquisition_or_merger: "Acquisition or merger",
  leadership_change: "Leadership change",
  debt_or_share_offering: "Debt or share offering",
  buyback_or_dividend: "Buyback or dividend",
  major_contract_or_partnership: "Major contract or partnership",
  product_launch: "Product launch",
  legal_or_regulatory: "Legal or regulatory",
  layoffs_or_restructuring: "Layoffs or restructuring",
  industry_initiative: "Industry or government initiative",
  analyst_rating: "Analyst rating",
  market_commentary: "Market commentary",
  other: "Other"
};

/** The kind of event, in plain words. */
export function eventLabel(eventType: string): string {
  return EVENT_LABELS[eventType] ?? eventType;
}

/** What the importance tag explains on hover: what happened, the words it rests on, and who judged it. */
export function scoreHint(score: NewsScore): string[] {
  const lines = [`${eventLabel(score.event_type)}: ${score.reason}`];
  if (score.evidence) lines.push(`“${score.evidence}”`);
  lines.push(
    score.scorer === "claude"
      ? "Judged by Claude Haiku"
      : `Judged by keyword rules${score.fallback_reason ? ` (${score.fallback_reason})` : ""}`
  );
  return lines;
}
