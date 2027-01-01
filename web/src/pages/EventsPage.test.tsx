// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeAll, describe, expect, it, vi } from "vitest";

import { filingsQuery, itemLabel, pollLine, type Filing, type FilingDetail } from "../api/filings";
import type { TaskDefinition } from "../api/tasks";
import { activeNavKey, navTarget } from "../components/TopBar";
import { MemoryRouter, Route, Routes, useLocation } from "react-router-dom";

import { installDomStubs } from "../test/dom";
import { clearDetailCache } from "./AlertDetail";
import { EventsPage, OldAlertAddress, clearListCache } from "./EventsPage";

/** Shows the current address. */
function Where() {
  const location = useLocation();
  return (
    <div data-testid="where">
      {location.pathname}
      {location.search}
    </div>
  );
}

/** The page inside a router, set up as the app does: one page for the list and an open filing. */
function renderPage(entry = "/?view=filings") {
  return render(
    <MemoryRouter initialEntries={[entry]}>
      <Routes>
        <Route element={<EventsPage />}>
          <Route path="/" element={null} />
          <Route path="/filings/:accessionNo" element={null} />
        </Route>
        <Route path="/alerts/:accessionNo" element={<OldAlertAddress />} />
        <Route path="/elsewhere" element={<div>elsewhere</div>} />
      </Routes>
      <Where />
    </MemoryRouter>
  );
}

beforeAll(installDomStubs);

/** Dates within the fixtures' year read without a year ("Fri, Nov 20"), so tests that check them run in Nov 2026. */
function inFixtureYear() {
  vi.useFakeTimers({ shouldAdvanceTime: true, toFake: ["Date"] });
  vi.setSystemTime(new Date("2026-11-25T15:00:00Z"));
}
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.useRealTimers();
  clearListCache();
  clearDetailCache();
});

const earnings: Filing = {
  accession_no: "0001045810-26-000001",
  cik: "0001045810",
  tickers: ["NVDA"],
  form_type: "8-K",
  items: [
    { number: "2.02", title: "Results of Operations and Financial Condition" },
    { number: "9.01", title: "Financial Statements and Exhibits" }
  ],
  accepted_at: "2026-11-20T21:05:00Z",
  filed_date: "2026-11-20",
  sec_url:
    "https://www.sec.gov/Archives/edgar/data/1045810/000104581026000001/0001045810-26-000001-index.htm",
  materiality: "high",
  materiality_reason: "Item 2.02 Results of Operations and Financial Condition",
  purchase_shares: null,
  slack: {
    status: "skipped",
    delivered_at: null,
    detail: "classified before the Slack notifier was switched on"
  },
  description: [],
  history: false
};

const form4: Filing = {
  accession_no: "0001018724-26-000002",
  cik: "0001018724",
  tickers: ["AMZN"],
  form_type: "4",
  items: [],
  accepted_at: "2026-11-21T04:30:00Z",
  filed_date: "2026-11-20",
  sec_url: "https://www.sec.gov/Archives/edgar/data/1018724/000101872426000002/x-index.htm",
  materiality: "high",
  materiality_reason: "Open-market purchase by Jassy Andrew R (Director)",
  purchase_shares: 12400,
  slack: { status: "delivered", delivered_at: "2026-11-21T04:34:10Z", detail: null },
  description: ["Open-market purchase 12,400 sh", "Jassy Andrew R · Director"],
  history: false
};

const quarterly: Filing = {
  ...form4,
  accession_no: "0001018724-26-000003",
  form_type: "10-Q",
  materiality: "low",
  materiality_reason: "10-Q: not pushed in v0",
  purchase_shares: null,
  slack: null,
  description: ["Quarterly report"]
};

const poller: TaskDefinition = {
  task_id: "ingest_sec_filings",
  label: "SEC filings",
  schedule_label: "Every 5 min",
  trigger_mode: "automatic",
  enabled: true,
  next_run_at: "2026-11-26T22:03:00Z",
  last_run: { id: 9, status: "succeeded", created_at: "2026-11-26T21:58:00Z" }
};

function detailOf(filing: Filing): FilingDetail {
  return {
    ...filing,
    report_date: null,
    primary_document: null,
    primary_document_url: null,
    first_seen_at: filing.accepted_at,
    detection_delay_seconds: null,
    slack_attempts: null,
    alert_latency_seconds: null,
    issuers: [],
    form4_transactions: [],
    base_rates: []
  };
}

/** A request for the Filings list itself, not the tab's "High today" count. */
function isListCall(url: string): boolean {
  return url.startsWith("/api/filings?") && !url.includes("accepted_from=");
}

function mockApi(
  page: { items: Filing[]; total: number } = { items: [form4, earnings], total: 2 }
) {
  const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
    const url = String(input);
    const json = (body: unknown) => new Response(JSON.stringify(body), { status: 200 });
    if (url === "/api/filings/facets")
      return json({ tickers: ["AMZN", "NVDA"], form_types: ["4", "8-K"] });
    if (url.startsWith("/api/filings?")) return json(page);
    if (url === "/api/tasks") return json([poller]);
    if (url === "/api/instruments")
      return json([
        { symbol: "AMZN", name: "Amazon.com Inc", role: "watchlist" },
        { symbol: "NVDA", name: "NVIDIA Corp", role: "watchlist" }
      ]);
    if (url.startsWith("/api/news?")) return json({ items: [], total: 0 });
    const detail = url.match(/^\/api\/filings\/(.+)$/);
    if (detail) {
      const filing = page.items.find((f) => f.accession_no === decodeURIComponent(detail[1]));
      if (filing) return json(detailOf(filing));
    }
    return new Response("{}", { status: 404 });
  });
  vi.stubGlobal("fetch", fetchMock);
  return fetchMock;
}

describe("filings helpers", () => {
  it("labels items with and without an SEC title", () => {
    expect(itemLabel(earnings.items[0])).toBe(
      "Item 2.02 · Results of Operations and Financial Condition"
    );
    expect(itemLabel({ number: "1.01", title: null })).toBe("Item 1.01");
  });

  it("repeats ticker and form parameters and skips empty dates", () => {
    const query = new URLSearchParams(
      filingsQuery({
        tickers: ["NVDA", "AMZN"],
        formTypes: ["8-K"],
        acceptedFrom: "2026-11-20",
        acceptedTo: "",
        limit: 50,
        offset: 50
      })
    );
    expect(query.getAll("ticker")).toEqual(["NVDA", "AMZN"]);
    expect(query.getAll("form_type")).toEqual(["8-K"]);
    expect(query.get("accepted_from")).toBe("2026-11-20");
    expect(query.has("accepted_to")).toBe(false);
    expect(query.get("offset")).toBe("50");
    expect(query.has("materiality")).toBe(false);
    const high = new URLSearchParams(
      filingsQuery({ tickers: [], formTypes: [], materiality: "high", limit: 50, offset: 0 })
    );
    expect(high.get("materiality")).toBe("high");
  });

  it("says how often the poller runs, when it last ran and when it runs next", () => {
    const now = new Date("2026-11-26T22:00:00Z");
    expect(pollLine(poller, now)).toBe("Polls every 5 min · last ran 2m ago · next in 3m");
    expect(pollLine({ ...poller, last_run: { ...poller.last_run!, status: "partial" } }, now)).toBe(
      "Polls every 5 min · last ran 2m ago (partial) · next in 3m"
    );
    expect(pollLine({ ...poller, last_run: { ...poller.last_run!, status: "running" } }, now)).toBe(
      "Polls every 5 min · polling now · next in 3m"
    );
    expect(pollLine({ ...poller, next_run_at: "2026-11-26T21:59:00Z" }, now)).toBe(
      "Polls every 5 min · last ran 2m ago · next due now"
    );
    expect(pollLine({ ...poller, last_run: null, next_run_at: null }, now)).toBe(
      "Polls every 5 min"
    );
    expect(pollLine({ ...poller, enabled: false }, now)).toBe("SEC polling is off");
    expect(pollLine(undefined, now)).toBeNull();
  });

  it("highlights Events on / and on filing detail pages", () => {
    expect(activeNavKey("/")).toBe("/");
    expect(activeNavKey("/filings/0001045810-26-000001")).toBe("/");
    expect(activeNavKey("/tasks")).toBe("/tasks");
    expect(activeNavKey("/tasksx")).toBe("");
  });

  it("goes back to the Filings tab when the Events tab is clicked with a filing open", () => {
    const open = "/filings/0001045810-26-000001";
    expect(navTarget("/", open, "?materiality=high")).toEqual({
      to: "/?materiality=high&view=filings",
      replace: true
    });
    expect(navTarget("/", open, "")).toEqual({ to: "/?view=filings", replace: true });
    expect(navTarget("/", open, "?materiality=high", true)).toBe(-1);
    expect(navTarget("/", "/", "?materiality=high")).toBeNull();
    expect(navTarget("/watchlist", "/watchlist/NVDA", "")).toEqual({
      to: "/watchlist",
      replace: false
    });
    expect(navTarget("/journal", "/journal/new", "?ticker=NVDA")).toEqual({
      to: "/journal",
      replace: false
    });
    expect(navTarget("/", "/tasks", "")).toEqual({ to: "/", replace: false });
  });
});

describe("EventsPage", () => {
  it("lists filings with ticker, form, 8-K items and an SEC link", async () => {
    mockApi();
    renderPage();

    const row = (await screen.findByText("NVDA", { selector: "td" })).closest("tr") as HTMLElement;
    expect(within(row).getByText("8-K")).toBeTruthy();
    expect(
      within(row).getByText("Item 2.02 · Results of Operations and Financial Condition")
    ).toBeTruthy();
    expect(within(row).getByText("Item 9.01 · Financial Statements and Exhibits")).toBeTruthy();
    const link = within(row).getByRole("link", { name: /0001045810-26-000001 on SEC EDGAR/ });
    expect(link.getAttribute("href")).toBe(earnings.sec_url);
    expect(link.getAttribute("target")).toBe("_blank");

    const form4Row = screen.getByText("AMZN", { selector: "td" }).closest("tr") as HTMLElement;
    expect(within(form4Row).queryByText(/^Item/)).toBeNull();
    expect(screen.getByRole("heading", { name: "Events" })).toBeTruthy();
    expect(screen.getByText("1–2 of 2")).toBeTruthy();
  });

  it("shows every issuer a shared filing is listed under, and a dash when none is known", async () => {
    const shared: Filing = { ...earnings, tickers: ["AMZN", "NVDA"] };
    const unknown: Filing = { ...form4, accession_no: "0000000001-26-000003", tickers: [] };
    mockApi({ items: [shared, unknown], total: 2 });
    renderPage();

    expect(await screen.findByText("AMZN, NVDA")).toBeTruthy();
    const unknownRow = screen
      .getByRole("link", { name: /0000000001-26-000003 on SEC EDGAR/ })
      .closest("tr") as HTMLElement;
    expect(within(unknownRow).getByTitle(`CIK ${form4.cik}`)).toBeTruthy();
  });

  it("shows materiality with the rule's reason and when Slack got it", async () => {
    inFixtureYear();
    mockApi({ items: [form4, quarterly, earnings], total: 3 });
    renderPage();

    await screen.findByText("NVDA", { selector: "td" });
    const headers = screen.getAllByRole("columnheader").map((cell) => cell.textContent);
    expect(headers).toEqual([
      "Accepted",
      "Ticker",
      "Form",
      "Description",
      "Materiality · Slack",
      ""
    ]);

    const purchase = screen
      .getByRole("link", { name: /0001018724-26-000002 on SEC EDGAR/ })
      .closest("tr")!;
    expect(
      within(purchase as HTMLElement).getByText("Open-market purchase 12,400 sh")
    ).toBeTruthy();
    expect(within(purchase as HTMLElement).getByText("Jassy Andrew R · Director")).toBeTruthy();
    fireEvent.mouseEnter(within(purchase as HTMLElement).getByText("High"));
    expect(await screen.findByText(form4.materiality_reason!)).toBeTruthy();
    expect(within(purchase as HTMLElement).getByText("Nov 20 23:34 ET")).toBeTruthy();

    const low = screen
      .getByRole("link", { name: /0001018724-26-000003 on SEC EDGAR/ })
      .closest("tr")!;
    expect(within(low as HTMLElement).getByText("Low")).toBeTruthy();
    expect(within(low as HTMLElement).getByText("Quarterly report")).toBeTruthy();
    // Low filings are never pushed, so the cell says nothing about Slack.
    expect(within(low as HTMLElement).queryByText(/Pushed|Skipped|History|Queued/)).toBeNull();

    const skipped = screen.getByText("NVDA", { selector: "td" }).closest("tr") as HTMLElement;
    fireEvent.mouseEnter(within(skipped).getByText("Skipped"));
    expect(
      await screen.findByText("Not pushed: classified before the Slack notifier was switched on")
    ).toBeTruthy();
  });

  it("says why a High filing has no Slack delivery: history, or not queued yet", async () => {
    const history: Filing = {
      ...earnings,
      accession_no: "0001045810-26-000007",
      slack: null,
      history: true
    };
    const fresh: Filing = { ...earnings, accession_no: "0001045810-26-000008", slack: null };
    mockApi({ items: [history, fresh], total: 2 });
    renderPage();

    fireEvent.mouseEnter(await screen.findByText("History"));
    expect(await screen.findByText(/^Loaded as history when the company was added/)).toBeTruthy();
    fireEvent.mouseEnter(screen.getByText("Not queued yet"));
    expect(
      await screen.findByText("Not queued for Slack yet: the next poll queues it")
    ).toBeTruthy();
  });

  it("shows queued alerts and filings not classified yet", async () => {
    const queued: Filing = {
      ...earnings,
      slack: {
        status: "pending",
        delivered_at: null,
        detail: "Slack answered HTTP 503: unavailable"
      }
    };
    const unclassified: Filing = {
      ...quarterly,
      accession_no: "0001018724-26-000009",
      materiality: null,
      materiality_reason: null
    };
    mockApi({ items: [queued, unclassified], total: 2 });
    renderPage();

    fireEvent.mouseEnter(await screen.findByText("Queued"));
    expect(
      await screen.findByText("Last attempt: Slack answered HTTP 503: unavailable")
    ).toBeTruthy();
    const unclassifiedRow = screen
      .getByRole("link", { name: /0001018724-26-000009 on SEC EDGAR/ })
      .closest("tr") as HTMLElement;
    fireEvent.mouseEnter(within(unclassifiedRow).getAllByText("—")[0]);
    expect(await screen.findByText("Not classified yet")).toBeTruthy();
  });

  it("filters by materiality and shows the poll line", async () => {
    const fetchMock = mockApi();
    renderPage();

    expect(await screen.findByText(/^Polls every 5 min · /)).toBeTruthy();
    fireEvent.click(screen.getByRole("radio", { name: "Low" }));
    await waitFor(() =>
      expect(
        fetchMock.mock.calls.some(([input]) => String(input).includes("materiality=low"))
      ).toBe(true)
    );
  });

  it("shows a one-line empty state", async () => {
    mockApi({ items: [], total: 0 });
    renderPage();

    expect(await screen.findByText("No High filings yet")).toBeTruthy();
  });

  it("shows an error with Retry, and retries", async () => {
    let calls = 0;
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input);
        if (url === "/api/filings/facets") {
          return new Response(JSON.stringify({ tickers: [], form_types: [] }), { status: 200 });
        }
        calls += 1;
        if (calls === 1) {
          return new Response(JSON.stringify({ detail: "database unavailable" }), { status: 503 });
        }
        return new Response(JSON.stringify({ items: [earnings], total: 1 }), { status: 200 });
      })
    );
    renderPage();

    expect(await screen.findByText("database unavailable")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Retry" }));
    await waitFor(() => expect(screen.getByText("NVDA", { selector: "td" })).toBeTruthy());
  });
  it("opens a filing beside a narrow list, keeping the filters in the address", async () => {
    mockApi();
    renderPage("/?materiality=high&ticker=NVDA");

    fireEvent.click(await screen.findByRole("link", { name: "Details of 0001045810-26-000001" }));
    expect(await screen.findByRole("heading", { name: "NVDA · 8-K" })).toBeTruthy();
    expect(screen.getByTestId("where").textContent).toBe(
      "/filings/0001045810-26-000001?materiality=high&ticker=NVDA"
    );
    const list = screen.getByRole("navigation", { name: "Filings list" });
    const current = within(list).getByRole("button", { current: true });
    expect(current.textContent).toContain("NVDA · 8-K"); // formLabel keeps 8-K as is
    expect(screen.getByText("Filtered: NVDA · High")).toBeTruthy();
  });

  it("closes with ×, Esc or Back, showing the list as it was without loading it again", async () => {
    const fetchMock = mockApi();
    renderPage();
    const listCalls = () =>
      fetchMock.mock.calls.filter(([input]) => isListCall(String(input))).length;

    fireEvent.click(await screen.findByText("NVDA", { selector: "td" }));
    expect(await screen.findByRole("heading", { name: "NVDA · 8-K" })).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Close" }));
    await waitFor(() => expect(screen.getByTestId("where").textContent).toBe("/?view=filings"));
    expect(screen.queryByRole("navigation", { name: "Filings list" })).toBeNull();

    fireEvent.click(screen.getByText("NVDA", { selector: "td" }));
    await screen.findByRole("heading", { name: "NVDA · 8-K" });
    fireEvent.keyDown(window, { key: "Escape" });
    await waitFor(() => expect(screen.getByTestId("where").textContent).toBe("/?view=filings"));
    expect(listCalls()).toBe(1);
  });

  it("moves between filings with the arrow keys and Newer / Older, without adding history", async () => {
    mockApi({ items: [form4, earnings, quarterly], total: 3 });
    renderPage();

    fireEvent.click((await screen.findAllByText("AMZN", { selector: "td" }))[0]);
    expect(await screen.findByRole("heading", { name: "AMZN · Form 4" })).toBeTruthy();
    expect(
      (screen.getByRole("button", { name: "Newer filing" }) as HTMLButtonElement).disabled
    ).toBe(true);

    fireEvent.keyDown(window, { key: "ArrowDown" });
    expect(await screen.findByRole("heading", { name: "NVDA · 8-K" })).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Older filing" }));
    expect(await screen.findByRole("heading", { name: "AMZN · 10-Q" })).toBeTruthy();
    expect(
      (screen.getByRole("button", { name: "Older filing" }) as HTMLButtonElement).disabled
    ).toBe(true);
    fireEvent.keyDown(window, { key: "ArrowUp" });
    expect(await screen.findByRole("heading", { name: "NVDA · 8-K" })).toBeTruthy();

    // Stepping replaced the address each time, so one Esc (Back) returns to the list.
    fireEvent.keyDown(window, { key: "Escape" });
    await waitFor(() => expect(screen.getByTestId("where").textContent).toBe("/?view=filings"));
  });

  it("leaves the arrow keys alone while a filter is being typed in", async () => {
    mockApi({ items: [form4, earnings], total: 2 });
    renderPage();
    fireEvent.click(await screen.findByText("AMZN", { selector: "td" }));
    await screen.findByRole("heading", { name: "AMZN · Form 4" });

    const input = document.createElement("input");
    document.body.appendChild(input);
    fireEvent.keyDown(input, { key: "ArrowDown" });
    expect(screen.getByRole("heading", { name: "AMZN · Form 4" })).toBeTruthy();
    input.remove();
  });

  it("sends an older /alerts/ address to the same filing at /filings/, query kept", async () => {
    mockApi();
    renderPage("/alerts/0001045810-26-000001?materiality=all");

    expect(await screen.findByRole("heading", { name: "NVDA · 8-K" })).toBeTruthy();
    expect(screen.getByTestId("where").textContent).toBe(
      "/filings/0001045810-26-000001?materiality=all"
    );
    expect(screen.getByRole("tab", { name: /^Filings/, selected: true })).toBeTruthy();
  });

  it("opens a link to a filing straight in the pane, and closing it shows the list", async () => {
    mockApi();
    renderPage("/filings/0001045810-26-000001");

    expect(await screen.findByRole("heading", { name: "NVDA · 8-K" })).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Close" }));
    await waitFor(() => expect(screen.getByTestId("where").textContent).toBe("/?view=filings"));
    expect(await screen.findByText("AMZN", { selector: "td" })).toBeTruthy();
  });

  it("keeps a loaded list across visits and reloads it only on Refresh", async () => {
    const fetchMock = mockApi();
    const { unmount } = renderPage();
    expect(await screen.findByText("Updated just now")).toBeTruthy();
    unmount();

    renderPage();
    expect(screen.getByText("NVDA", { selector: "td" })).toBeTruthy(); // at once, from memory
    const listCalls = () =>
      fetchMock.mock.calls.filter(([input]) => isListCall(String(input))).length;
    expect(listCalls()).toBe(1);

    fireEvent.click(screen.getByRole("button", { name: /Refresh/ }));
    await waitFor(() => expect(listCalls()).toBe(2));
  });

  it("says when newer filings match, and shows them only when asked", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    let total = 2;
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      const json = (body: unknown) => new Response(JSON.stringify(body), { status: 200 });
      if (url === "/api/filings/facets") return json({ tickers: [], form_types: [] });
      if (url === "/api/tasks") return json([poller]);
      return json({ items: [form4, earnings], total });
    });
    vi.stubGlobal("fetch", fetchMock);
    renderPage();
    await screen.findByText("NVDA", { selector: "td" });

    total = 5;
    await vi.advanceTimersByTimeAsync(60_000);
    expect(await screen.findByText("3 new filings since this list was loaded")).toBeTruthy();
    expect(screen.getByText("NVDA", { selector: "td" })).toBeTruthy(); // the table did not change

    fireEvent.click(screen.getByRole("button", { name: "Show" }));
    await waitFor(() =>
      expect(screen.queryByText("3 new filings since this list was loaded")).toBeNull()
    );
  });

  it("reads its filters from the address and writes changes back to it, starting again at page 1", async () => {
    const fetchMock = mockApi();
    // An older Filings link, from when Filings was the default: no view, but a Filings filter.
    renderPage("/?materiality=high&ticker=NVDA&page=2");

    await waitFor(() => {
      const query = fetchMock.mock.calls.map(([input]) => String(input)).find(isListCall);
      expect(query).toContain("materiality=high");
      expect(query).toContain("ticker=NVDA");
      expect(query).toContain("offset=50"); // page 2
    });
    expect((screen.getByRole("radio", { name: "High" }) as HTMLInputElement).checked).toBe(true);

    fireEvent.click(screen.getByRole("radio", { name: "Low" }));
    await waitFor(() =>
      expect(screen.getByTestId("where").textContent).toBe(
        "/?ticker=NVDA&materiality=low&view=filings"
      )
    );
    fireEvent.click(screen.getByRole("radio", { name: "All" }));
    await waitFor(() =>
      expect(screen.getByTestId("where").textContent).toBe(
        "/?ticker=NVDA&view=filings&materiality=all"
      )
    );
    fireEvent.click(screen.getByRole("radio", { name: "High" }));
    // Back to High drops the last Filings filter; the address names the tab, so it stays on Filings.
    await waitFor(() =>
      expect(screen.getByTestId("where").textContent).toBe("/?ticker=NVDA&view=filings")
    );
    expect(screen.getByRole("tab", { name: /Filings/, selected: true })).toBeTruthy();
  });

  it("opens a filing from its row, but not from its SEC link", async () => {
    mockApi();
    renderPage();

    const link = await screen.findByRole("link", { name: /0001045810-26-000001 on SEC EDGAR/ });
    fireEvent.click(link);
    expect(screen.getByTestId("where").textContent).toBe("/?view=filings");

    fireEvent.click(screen.getByText("NVDA", { selector: "td" }));
    expect(await screen.findByRole("heading", { name: "NVDA · 8-K" })).toBeTruthy();
  });

  it("shows High filings unless asked for all of them", async () => {
    const fetchMock = mockApi();
    renderPage();
    const lastQuery = () =>
      fetchMock.mock.calls
        .map(([input]) => String(input))
        .filter(isListCall)
        .pop();

    await screen.findByText("NVDA", { selector: "td" });
    expect(lastQuery()).toContain("materiality=high");
    expect((screen.getByRole("radio", { name: "High" }) as HTMLInputElement).checked).toBe(true);
    expect(screen.getByTestId("where").textContent).toBe("/?view=filings");

    fireEvent.click(screen.getByRole("radio", { name: "All" }));
    await waitFor(() => expect(lastQuery()).not.toContain("materiality="));
  });

  it("narrows to companies picked in the select, found by ticker or name", async () => {
    mockApi();
    renderPage();
    await screen.findByText("NVDA", { selector: "td" });
    const select = screen.getByRole("combobox", { name: "Companies" });

    fireEvent.mouseDown(select);
    fireEvent.click(await screen.findByText("NVDA · NVIDIA Corp"));
    await waitFor(() =>
      expect(screen.getByTestId("where").textContent).toBe("/?view=filings&ticker=NVDA")
    );

    // Searching by name finds AMZN.
    fireEvent.change(select, { target: { value: "amazon" } });
    fireEvent.click(await screen.findByText("AMZN · Amazon.com Inc"));
    await waitFor(() =>
      expect(screen.getByTestId("where").textContent).toBe("/?view=filings&ticker=NVDA&ticker=AMZN")
    );
  });

  it("keeps a ticker in the address that is no longer on the watchlist, so it can be removed", async () => {
    mockApi();
    renderPage("/?view=filings&ticker=MSFT");
    await screen.findByText("NVDA", { selector: "td" });
    fireEvent.mouseDown(screen.getByRole("combobox", { name: "Companies" }));
    const msft = await screen.findByRole("option", { name: "MSFT" });
    expect(msft.getAttribute("aria-selected")).toBe("true");
  });

  it("starts each day with a heading and shows clock times under it", async () => {
    inFixtureYear();
    // AMZN's Form 4 at 04:30 UTC on 21 Nov is 23:30 ET on the 20th, the same day as NVDA's 8-K.
    const older: Filing = { ...quarterly, accepted_at: "2026-11-18T15:00:00Z" };
    mockApi({ items: [form4, earnings, older], total: 3 });
    renderPage();

    const headings = await screen.findAllByText(/^(Fri, Nov 20|Wed, Nov 18)$/);
    expect(headings.map((h) => h.textContent)).toEqual(["Fri, Nov 20", "Wed, Nov 18"]);
    const nvda = screen.getByText("NVDA", { selector: "td" }).closest("tr") as HTMLElement;
    expect(within(nvda).getByText("16:05 ET")).toBeTruthy();
    // A heading row is not a filing: clicking it opens nothing.
    fireEvent.click(headings[0]);
    expect(screen.getByTestId("where").textContent).toBe("/?view=filings");
  });

  it("pages below the table and keeps the page in the address", async () => {
    mockApi({ items: [form4, earnings], total: 120 });
    renderPage();
    await screen.findByText("NVDA", { selector: "td" });

    const pager = document.querySelector(".ant-pagination") as HTMLElement;
    expect(pager).toBeTruthy();
    fireEvent.click(within(pager).getByText("2"));
    await waitFor(() =>
      expect(screen.getByTestId("where").textContent).toBe("/?view=filings&page=2")
    );
  });

  it("shows a stack of rows instead of the table on a phone, and opens one when tapped", async () => {
    inFixtureYear();
    const width = window.innerWidth;
    Object.defineProperty(window, "innerWidth", { configurable: true, value: 390 });
    try {
      mockApi({ items: [form4, earnings], total: 2 });
      renderPage();

      const list = await screen.findByRole("region", { name: "Filings" });
      expect(screen.queryByRole("table")).toBeNull();
      const rows = within(list).getAllByRole("button");
      expect(rows.map((row) => row.textContent)).toEqual([
        expect.stringContaining("AMZN · Form 4"),
        expect.stringContaining("NVDA · 8-K")
      ]);
      // The first item and how many more, the time, and the Materiality · Slack cell.
      expect(
        within(rows[1]).getByText("Item 2.02 · Results of Operations and Financial Condition")
      ).toBeTruthy();
      expect(within(rows[1]).getByText("+1 more")).toBeTruthy();
      expect(within(rows[1]).getByText("16:05 ET")).toBeTruthy();
      expect(within(rows[1]).getByText("Skipped")).toBeTruthy();
      expect(within(list).getByText("Fri, Nov 20")).toBeTruthy();

      fireEvent.click(rows[1]);
      expect(await screen.findByRole("heading", { name: "NVDA · 8-K" })).toBeTruthy();
      expect(screen.getByText("← Events")).toBeTruthy();
    } finally {
      Object.defineProperty(window, "innerWidth", { configurable: true, value: width });
    }
  });
});
