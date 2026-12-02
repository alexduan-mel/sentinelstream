import { apiFetch } from "./client";

/** How a story was linked to a watchlist company (ADR 0032). */
export type LinkMethod = "headline_start" | "cashtag" | "headline" | "summary";

export type NewsLink = { ticker: string; confidence: number; method: LinkMethod };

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
};

export type NewsPage = { items: NewsStory[]; total: number };

/** "about": the company leads the headline or is named as $TICKER; "all": any mention. */
export type NewsScope = "about" | "all";

export type NewsFilters = {
  tickers: string[];
  scope: NewsScope;
  limit: number;
  offset: number;
};

export const NEWS_POLL_TASK = "ingest_news";

export function newsQuery(filters: NewsFilters): string {
  const params = new URLSearchParams();
  for (const ticker of filters.tickers) params.append("ticker", ticker);
  params.set("scope", filters.scope);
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
