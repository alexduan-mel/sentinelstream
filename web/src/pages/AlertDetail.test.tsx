// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeAll, describe, expect, it, vi } from "vitest";

import {
  form4CodeLabel,
  type BaseRate,
  type BaseRateStats,
  type FilingDetail
} from "../api/filings";
import { installDomStubs } from "../test/dom";
import { AlertDetail, clearDetailCache } from "./AlertDetail";

// A plain in-memory store: Node 25's own localStorage global shadows jsdom's and is unusable here.
const stored = new Map<string, string>();
beforeAll(() => {
  installDomStubs();
  Object.defineProperty(window, "localStorage", {
    configurable: true,
    value: {
      getItem: (key: string) => stored.get(key) ?? null,
      setItem: (key: string, value: string) => void stored.set(key, value),
      removeItem: (key: string) => void stored.delete(key),
      clear: () => stored.clear()
    }
  });
});
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  clearDetailCache();
  window.localStorage.clear();
});

function openRecord() {
  fireEvent.click(screen.getByText("Filing record"));
}

function stats(n: number, mean: number, extra: Partial<BaseRateStats> = {}): BaseRateStats {
  return {
    n,
    mean,
    median: mean / 2,
    hit_rate: 0.55,
    ci_low: -0.004,
    ci_high: 0.021,
    months: 22,
    mean_gross_return: mean + 0.01,
    mean_benchmark_return: 0.01,
    mean_cost: 0.002,
    mean_excess_vs_reference: mean + 0.001,
    ended_early: 3,
    ...extra
  };
}

const insiderBaseRate: BaseRate = {
  event_kind: "insider_purchase",
  event_key: "",
  label: "Insider open-market purchase",
  scope: "market",
  scope_label:
    "Based on past filings from all US-listed companies (fewer than 30 in this company's industry, so pooled)",
  as_of: "2026-11-27T11:00:00Z",
  variants: {
    main: {
      "1": stats(2309, 0.0012),
      "5": stats(2243, -0.004),
      "20": stats(1977, 0.0085),
      "60": stats(1276, 0.011, { ci_low: null, ci_high: null, months: 4 })
    },
    none: { "1": stats(9000, 0.02), "5": null, "20": stats(8000, 0.031), "60": null }
  }
};

const purchase: FilingDetail = {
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
  purchase_shares: 1000,
  slack: { status: "delivered", delivered_at: "2026-11-21T04:34:10Z", detail: null },
  description: ["Open-market purchase 1,000 sh", "Jassy Andrew R · Director"],
  history: false,
  report_date: "2026-11-19",
  primary_document: "xslF345X05/form4.xml",
  primary_document_url:
    "https://www.sec.gov/Archives/edgar/data/1018724/000101872426000002/xslF345X05/form4.xml",
  first_seen_at: "2026-11-21T04:33:00Z",
  detection_delay_seconds: 180,
  slack_attempts: 1,
  alert_latency_seconds: 250,
  issuers: [
    {
      ticker: "AMZN",
      cik: "0001018724",
      materiality: "high",
      materiality_reason: "Open-market purchase by Jassy Andrew R (Director)",
      is_backfill: false,
      first_seen_at: "2026-11-21T04:33:00Z"
    }
  ],
  form4_transactions: [
    {
      line_no: 1,
      reporting_owners: "Jassy Andrew R",
      owner_roles: "Director",
      security_title: "Common Stock",
      transaction_date: "2026-11-19",
      transaction_code: "P",
      acquired_disposed: "A",
      shares: 1000,
      price_per_share: 181.25,
      shares_owned_after: 12400,
      direct_indirect: "D"
    }
  ],
  base_rates: [insiderBaseRate]
};

function renderAt(accession: string, body: unknown, status = 200) {
  const fetchMock = vi.fn(async () => new Response(JSON.stringify(body), { status }));
  vi.stubGlobal("fetch", fetchMock);
  render(
    <MemoryRouter>
      <AlertDetail accessionNo={accession} />
    </MemoryRouter>
  );
  return fetchMock;
}

describe("AlertDetail", () => {
  it("shows what the filing is, how fast it was seen and pushed, and its Form 4 rows", async () => {
    const fetchMock = renderAt(purchase.accession_no, purchase);

    expect(await screen.findByRole("heading", { name: "AMZN · Form 4" })).toBeTruthy();
    expect(screen.getByRole("link", { name: "AMZN" }).getAttribute("href")).toBe("/watchlist/AMZN");
    expect(screen.getByRole("link", { name: "Log a decision on AMZN" }).getAttribute("href")).toBe(
      "/journal/new?ticker=AMZN&alert=0001018724-26-000002"
    );
    expect(fetchMock).toHaveBeenCalledWith("/api/filings/0001018724-26-000002", expect.anything());
    expect(screen.getByText("Open-market purchase 1,000 sh")).toBeTruthy();
    expect(screen.getByText("Jassy Andrew R · Director")).toBeTruthy();
    expect(
      screen.getByText("Flagged: Open-market purchase by Jassy Andrew R (Director)")
    ).toBeTruthy();
    // Delivery and how fast, under the title, without opening the record.
    expect(screen.getByText("· 4m 10s after EDGAR accepted it")).toBeTruthy();
    expect(
      screen.getByRole("link", { name: "Read the filing on SEC ↗" }).getAttribute("href")
    ).toBe(purchase.primary_document_url);

    openRecord();
    expect(screen.getByText("3m 0s")).toBeTruthy(); // detection delay
    expect(screen.getByText("4m 10s")).toBeTruthy(); // acceptance to Slack
    expect(screen.getByRole("link", { name: "xslF345X05/form4.xml ↗" }).getAttribute("href")).toBe(
      purchase.primary_document_url
    );

    const row = screen
      .getByText("Jassy Andrew R", { selector: "td span" })
      .closest("tr") as HTMLElement;
    expect(within(row).getByText("P · Open-market or private purchase")).toBeTruthy();
    expect(within(row).getByText("$181.25")).toBeTruthy();
    expect(within(row).getByText("12,400")).toBeTruthy();
    expect(within(row).getByText("Direct")).toBeTruthy();
  });

  it("marks history, which has no detection delay, and hides an empty Form 4 section", async () => {
    renderAt("0001045810-26-000001", {
      ...purchase,
      accession_no: "0001045810-26-000001",
      tickers: ["NVDA"],
      form_type: "8-K",
      items: [{ number: "2.02", title: "Results of Operations and Financial Condition" }],
      purchase_shares: null,
      slack: null,
      history: true,
      description: [],
      detection_delay_seconds: null,
      alert_latency_seconds: null,
      slack_attempts: null,
      issuers: [{ ...purchase.issuers[0], ticker: "NVDA", is_backfill: true }],
      form4_transactions: []
    });

    expect(await screen.findByRole("heading", { name: "NVDA · 8-K" })).toBeTruthy();
    expect(
      screen.getByText("Item 2.02 · Results of Operations and Financial Condition")
    ).toBeTruthy();
    expect(screen.getAllByText("History").length).toBe(1); // why it was never pushed, by the tag
    openRecord();
    expect(screen.getAllByText("History").length).toBe(3); // and detection delay, the issuer row
    expect(screen.queryByText("Form 4 transactions")).toBeNull();
  });

  it("shows a missing filing as an error with Retry", async () => {
    renderAt("0001045810-26-999999", { detail: "No stored filing 0001045810-26-999999" }, 404);

    expect(await screen.findByText("No stored filing 0001045810-26-999999")).toBeTruthy();
    expect(screen.getByRole("button", { name: "Retry" })).toBeTruthy();
  });

  it("shows a filing already loaded at once, without asking the API again", async () => {
    const fetchMock = renderAt(purchase.accession_no, purchase);
    expect(await screen.findByRole("heading", { name: "AMZN · Form 4" })).toBeTruthy();
    cleanup();

    render(
      <MemoryRouter>
        <AlertDetail accessionNo={purchase.accession_no} />
      </MemoryRouter>
    );
    expect(screen.getByRole("heading", { name: "AMZN · Form 4" })).toBeTruthy();
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

  it("shows what followed similar filings, with gains and losses coloured, for both filter settings", async () => {
    renderAt(purchase.accession_no, purchase);

    expect(await screen.findByText("What followed similar filings")).toBeTruthy();
    expect(screen.getByText("Insider open-market purchase")).toBeTruthy();
    expect(
      screen.getByText(/Based on past filings from all US-listed companies \(fewer than 30/)
    ).toBeTruthy();
    const twenty = screen.getByText("20 sessions").closest("tr") as HTMLElement;
    expect(within(twenty).getByText("1,977")).toBeTruthy();
    expect(within(twenty).getByText("+0.9%").className).toContain("text-semantic-positive");
    expect(within(twenty).getByText("55%")).toBeTruthy();
    expect(within(twenty).getByText("-0.4%").className).toContain("text-semantic-negative"); // range low
    expect(within(twenty).getByText("+2.1%")).toBeTruthy();
    expect(within(twenty).getByText("-0.2%")).toBeTruthy(); // average cost
    const five = screen.getByText("5 sessions").closest("tr") as HTMLElement;
    expect(within(five).getAllByText("-0.4%")[0].className).toContain("text-semantic-negative");
    // Too few months for a range: a dash, explained on hover.
    const sixty = screen.getByText("60 sessions").closest("tr") as HTMLElement;
    expect(within(sixty).queryByText(/to/)).toBeNull();
    expect(screen.getByText(/market's own moves are taken out/)).toBeTruthy();
    expect(screen.getByText(/not a forecast/)).toBeTruthy();

    fireEvent.click(screen.getByText("All stocks"));
    const all = screen.getByText("20 sessions").closest("tr") as HTMLElement;
    expect(within(all).getByText("8,000")).toBeTruthy();
    expect(within(all).getByText("+3.1%")).toBeTruthy();
  });

  it("says when a high filing has no base rate yet, and shows none for a low filing", async () => {
    renderAt(purchase.accession_no, { ...purchase, base_rates: [] });
    expect(await screen.findByText(/No base rate yet/)).toBeTruthy();
    cleanup();
    clearDetailCache();

    renderAt(purchase.accession_no, { ...purchase, materiality: "low", base_rates: [] });
    expect(await screen.findByRole("heading", { name: "AMZN · Form 4" })).toBeTruthy();
    expect(screen.queryByText("What followed similar filings")).toBeNull();
  });

  it("labels Form 4 codes from SEC's list", () => {
    expect(form4CodeLabel("S")).toBe("S · Open-market or private sale");
    expect(form4CodeLabel("Q")).toBe("Q");
  });

  it("reads in order: what it says, Form 4 rows, base rates, then the record, collapsed", async () => {
    renderAt(purchase.accession_no, purchase);
    await screen.findByRole("heading", { name: "AMZN · Form 4" });

    const text = document.body.textContent ?? "";
    const at = (s: string) => text.indexOf(s);
    expect(at("Open-market purchase 1,000 sh")).toBeLessThan(at("Form 4 transactions"));
    expect(at("Form 4 transactions")).toBeLessThan(at("What followed similar filings"));
    expect(at("What followed similar filings")).toBeLessThan(at("Filing record"));
    expect(screen.queryByText("Accession number")).toBeNull(); // collapsed
    expect(screen.getByText(/the company it is listed under$/)).toBeTruthy();
  });

  it("remembers in this browser whether the record was left open", async () => {
    renderAt(purchase.accession_no, purchase);
    await screen.findByRole("heading", { name: "AMZN · Form 4" });
    openRecord();
    expect(await screen.findByText("Accession number")).toBeTruthy();
    cleanup();

    render(
      <MemoryRouter>
        <AlertDetail accessionNo={purchase.accession_no} />
      </MemoryRouter>
    );
    expect(screen.getByText("Accession number")).toBeTruthy(); // open from the start
  });

  it("says nothing about Slack timing for a filing that was not pushed", async () => {
    renderAt(purchase.accession_no, {
      ...purchase,
      slack: { status: "skipped", delivered_at: null, detail: "too old" },
      alert_latency_seconds: null
    });
    expect(await screen.findByText("Skipped")).toBeTruthy();
    expect(screen.queryByText(/after EDGAR accepted it/)).toBeNull();
  });
});
