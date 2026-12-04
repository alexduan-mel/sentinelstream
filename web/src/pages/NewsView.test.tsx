// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeAll, describe, expect, it, vi } from "vitest";
import { MemoryRouter, Route, Routes, useLocation } from "react-router-dom";

import {
  eventLabel,
  linkLabel,
  newsQuery,
  outletLabel,
  scoreHint,
  type NewsPage,
  type NewsStory
} from "../api/news";
import type { TaskDefinition } from "../api/tasks";
import { installDomStubs } from "../test/dom";
import { clearDetailCache } from "./AlertDetail";
import { EventsPage, clearListCache } from "./EventsPage";
import { clearNewsCache } from "./NewsView";

function Where() {
  const location = useLocation();
  return (
    <div data-testid="where">
      {location.pathname}
      {location.search}
    </div>
  );
}

function renderPage(entry = "/") {
  return render(
    <MemoryRouter initialEntries={[entry]}>
      <Routes>
        <Route element={<EventsPage />}>
          <Route path="/" element={null} />
          <Route path="/filings/:accessionNo" element={null} />
        </Route>
      </Routes>
      <Where />
    </MemoryRouter>
  );
}

const release: NewsStory = {
  id: 11,
  headline: "Nebius expands enterprise access to its AI Cloud through global partner ecosystem",
  summary: "AMSTERDAM -- Nebius (NASDAQ: NBIS) today announced",
  url: "https://finnhub.io/api/news?id=101",
  outlets: ["Benzinga", "Yahoo"],
  item_count: 2,
  published_at: "2026-12-01T10:00:00Z",
  first_seen_at: "2026-12-01T10:04:00Z",
  history: false,
  links: [{ ticker: "NBIS", confidence: 1, method: "headline_start" }],
  score: {
    ticker: "NBIS",
    importance: "high",
    event_type: "major_contract_or_partnership",
    reason: "Nebius opened its AI Cloud to partners worldwide.",
    evidence: "global partner ecosystem",
    scorer: "claude",
    fallback_reason: null
  }
};

const roundUp: NewsStory = {
  id: 12,
  headline: "Stock Market Today: Dow Up As Amazon Unveils Open AI Model",
  summary: null,
  url: null,
  outlets: ["Yahoo"],
  item_count: 1,
  published_at: "2026-12-01T09:00:00Z",
  first_seen_at: "2026-12-01T09:00:00Z",
  history: true,
  links: [{ ticker: "AMZN", confidence: 0.7, method: "headline" }],
  score: null
};

const newsPoller: TaskDefinition = {
  task_id: "ingest_news",
  label: "Ingest watchlist news",
  schedule_label: "Every 5 min",
  trigger_mode: "automatic",
  enabled: true,
  next_run_at: null,
  last_run: null
};

let filingsHighToday = 0;

let newsAlerts = {
  enabled: true,
  updated_at: null as string | null,
  updated_by: null as string | null
};

function mockApi(page: NewsPage = { items: [release, roundUp], total: 2 }, highFilings = 0) {
  filingsHighToday = highFilings;
  newsAlerts = { enabled: true, updated_at: null, updated_by: null };
  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    const json = (body: unknown) => new Response(JSON.stringify(body), { status: 200 });
    if (url === "/api/settings/news-alerts") {
      if (init?.method === "PUT") {
        const { enabled } = JSON.parse(String(init.body)) as { enabled: boolean };
        newsAlerts = { enabled, updated_at: "2026-12-02T15:20:00Z", updated_by: "admin" };
      }
      return json(newsAlerts);
    }
    if (url === "/api/filings/facets")
      return json({ tickers: ["AMZN", "NBIS", "NVDA"], form_types: [] });
    if (url.startsWith("/api/news?")) return json(page);
    // The Filings tab's count of today's High filings asks with accepted_from.
    if (url.startsWith("/api/filings?"))
      return json({ items: [], total: url.includes("accepted_from=") ? filingsHighToday : 0 });
    if (url === "/api/instruments")
      return json([{ symbol: "NBIS", name: "Nebius Group N.V.", role: "watchlist" }]);
    if (url === "/api/tasks") return json([newsPoller]);
    return new Response("{}", { status: 404 });
  });
  vi.stubGlobal("fetch", fetchMock);
  return fetchMock;
}

/** List requests, leaving out the switch's count of today's High news. */
const newsCalls = (fetchMock: ReturnType<typeof mockApi>) =>
  fetchMock.mock.calls
    .map(([input]) => String(input))
    .filter((url) => url.startsWith("/api/news?") && !url.includes("seen_since"));

const lastNewsCall = (fetchMock: ReturnType<typeof mockApi>) => {
  const calls = newsCalls(fetchMock);
  return calls[calls.length - 1];
};

beforeAll(installDomStubs);
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  clearListCache();
  clearDetailCache();
  clearNewsCache();
});

describe("news helpers", () => {
  it("builds the query and labels links and outlets in plain words", () => {
    expect(newsQuery({ tickers: ["NVDA", "AMZN"], scope: "about", limit: 50, offset: 50 })).toBe(
      "ticker=NVDA&ticker=AMZN&scope=about&limit=50&offset=50"
    );
    expect(linkLabel({ ticker: "NVDA", confidence: 1, method: "cashtag" })).toEqual({
      label: "About",
      why: "The story names $NVDA"
    });
    expect(linkLabel({ ticker: "NVDA", confidence: 0.4, method: "summary" }).label).toBe(
      "In summary"
    );
    expect(outletLabel(["Yahoo"])).toBe("Yahoo");
    expect(outletLabel(["Benzinga", "Yahoo"])).toBe("Benzinga + Yahoo");
    expect(outletLabel(["A", "B", "C"])).toBe("A + 2 more");
  });

  it("explains a score in plain words, saying who judged it", () => {
    expect(eventLabel("debt_or_share_offering")).toBe("Debt or share offering");
    expect(eventLabel("something_new")).toBe("something_new");
    expect(scoreHint(release.score!)).toEqual([
      "Major contract or partnership: Nebius opened its AI Cloud to partners worldwide.",
      "“global partner ecosystem”",
      "Judged by Claude Haiku"
    ]);
    const byRules = {
      ...release.score!,
      scorer: "rules" as const,
      evidence: null,
      fallback_reason: "daily limit: 500 Claude scorings a day reached"
    };
    expect(scoreHint(byRules)[1]).toBe(
      "Judged by keyword rules (daily limit: 500 Claude scorings a day reached)"
    );
  });
});

describe("News view", () => {
  it("lists stories with their companies, links and outlets", async () => {
    const fetchMock = mockApi();
    renderPage();

    const link = await screen.findByRole("link", { name: release.headline });
    expect(link.getAttribute("href")).toBe(release.url);
    expect(link.getAttribute("target")).toBe("_blank");
    expect(screen.getByText("Benzinga + Yahoo")).toBeTruthy();
    // A company that isn't the subject says so; history is marked.
    const roundUpRow = screen.getByText(roundUp.headline).closest("tr") as HTMLElement;
    expect(within(roundUpRow).getByText("· Mentions")).toBeTruthy();
    expect(within(roundUpRow).getByText("History")).toBeTruthy();
    // By default only High stories about the company are asked for.
    expect(newsCalls(fetchMock)[0]).toContain("scope=about&importance=high");
    expect(screen.getByText(/Polls every 5 min/)).toBeTruthy();
  });

  it("shows how important each story is, and why on hover", async () => {
    mockApi();
    renderPage();

    const row = (await screen.findByRole("link", { name: release.headline })).closest(
      "tr"
    ) as HTMLElement;
    const tag = within(row).getByText("High");
    fireEvent.mouseEnter(tag);
    expect(await screen.findByText("Judged by Claude Haiku")).toBeTruthy();
    expect(screen.getByText("“global partner ecosystem”")).toBeTruthy();
    // History is never judged, so it has no tag.
    const historyRow = screen.getByText(roundUp.headline).closest("tr") as HTMLElement;
    expect(within(historyRow).queryByText(/High|Medium|Low/)).toBeNull();
  });

  it("opens on News, and switches tabs keeping the chosen companies", async () => {
    const fetchMock = mockApi();
    renderPage("/?view=filings&ticker=NBIS&materiality=all");

    await screen.findByText("No filings match these filters");
    fireEvent.click(await screen.findByRole("tab", { name: "News · 2 High today" }));

    await screen.findByRole("link", { name: release.headline });
    // News is the default, so the address leaves the view out.
    expect(screen.getByTestId("where").textContent).toBe("/?ticker=NBIS");
    expect(lastNewsCall(fetchMock)).toContain("ticker=NBIS");

    fireEvent.click(screen.getByRole("tab", { name: "Filings" }));
    await waitFor(() =>
      expect(screen.getByTestId("where").textContent).toBe("/?ticker=NBIS&view=filings")
    );
  });

  it("opens News for the plain address and older news links, Filings for older filings links", async () => {
    mockApi();
    const { unmount } = renderPage("/");
    expect(await screen.findByRole("tab", { name: /^News/, selected: true })).toBeTruthy();
    unmount();

    renderPage("/?view=news&ticker=NBIS");
    expect(await screen.findByRole("tab", { name: /^News/, selected: true })).toBeTruthy();
    cleanup();

    renderPage("/?ticker=NBIS&materiality=all");
    expect(await screen.findByRole("tab", { name: /^Filings/, selected: true })).toBeTruthy();
  });

  it("counts today's High filings on the Filings tab, in amber", async () => {
    mockApi(undefined, 1);
    renderPage();

    const tab = await screen.findByRole("tab", { name: "Filings · 1 High today" });
    expect(within(tab).getByText("· 1 High today").className).toContain("text-semantic-warning");
    const news = screen.getByRole("tab", { name: "News · 2 High today" });
    expect(within(news).getByText("· 2 High today").className).toContain("text-text-muted");
  });

  it("asks for all mentions when chosen, and says so when nothing matches", async () => {
    const fetchMock = mockApi({ items: [], total: 0 });
    renderPage();

    await screen.findByText("No High news yet");
    fireEvent.click(screen.getByRole("radio", { name: "All mentions" }));

    await waitFor(() => expect(lastNewsCall(fetchMock)).toContain("scope=all"));
    expect(screen.getByTestId("where").textContent).toBe("/?scope=all");
    await screen.findByText("No news matches these filters");
  });

  it("shows every story with All, and counts today's High news on its tab", async () => {
    const fetchMock = mockApi();
    renderPage();

    await screen.findByRole("link", { name: release.headline });
    fireEvent.click(screen.getByRole("radio", { name: "All" }));

    await waitFor(() => expect(lastNewsCall(fetchMock)).not.toContain("importance"));
    expect(screen.getByTestId("where").textContent).toBe("/?importance=all");
    const count = fetchMock.mock.calls
      .map(([input]) => String(input))
      .find((url) => url.includes("seen_since"));
    expect(count).toMatch(/importance=high&seen_since=\d{4}-\d{2}-\d{2}&limit=1/);
    expect(screen.getByRole("tab", { name: "News · 2 High today" })).toBeTruthy();
  });

  it("switches Slack news alerts off, saying since when and that filings still go", async () => {
    const fetchMock = mockApi();
    renderPage();

    const toggle = await screen.findByRole("switch", { name: "Slack news alerts" });
    await waitFor(() => expect(toggle.getAttribute("aria-checked")).toBe("true"));
    fireEvent.click(toggle);

    expect(
      await screen.findByText(/Off since .* \(admin\); filings still go to Slack/)
    ).toBeTruthy();
    const put = fetchMock.mock.calls.find(([, init]) => init?.method === "PUT");
    expect(put?.[0]).toBe("/api/settings/news-alerts");
    expect(JSON.parse(String(put?.[1]?.body))).toEqual({ enabled: false });
    expect(toggle.getAttribute("aria-checked")).toBe("false");
  });

  it("shows filings, not news, when a filing is open", async () => {
    const fetchMock = mockApi();
    renderPage("/filings/0001045810-26-000001?view=news");

    await waitFor(() => expect(fetchMock.mock.calls.length).toBeGreaterThan(0));
    expect(newsCalls(fetchMock)).toEqual([]);
  });
});
