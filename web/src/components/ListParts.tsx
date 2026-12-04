import { useEffect, useState, type ReactNode } from "react";
import { Select, Tabs } from "antd";

import { listInstruments } from "../api/instruments";

import { dayHeading, dayKey } from "../lib/time";

/** A heading row that starts each calendar day (in the zone shown) within a list. */
export type DayRow = { day: string; label: string };

export function isDay<T extends object>(row: T | DayRow): row is DayRow {
  return "day" in row;
}

/** The items with a heading before the first item of each day. They arrive newest first; ``at``
 *  gives each item's time (a filing's acceptance, a story's publication). */
export function withDayHeadings<T>(
  items: T[],
  now: Date,
  zone: string,
  at: (item: T) => string
): (T | DayRow)[] {
  const rows: (T | DayRow)[] = [];
  let current: string | null = null;
  for (const item of items) {
    const day = dayKey(at(item), zone);
    if (day !== current) {
      rows.push({ day, label: dayHeading(at(item), now, zone) });
      current = day;
    }
    rows.push(item);
  }
  return rows;
}

/** "1–50 of 4,665": the rows shown and the total, under a list. */
export function rangeLabel(total: number, [first, last]: [number, number]): string {
  return `${first.toLocaleString("en-US")}–${last.toLocaleString("en-US")} of ${total.toLocaleString("en-US")}`;
}

export function DayHeading({ label }: { label: string }) {
  return <span className="text-secondary font-medium text-text-secondary">{label}</span>;
}

/** Watchlist companies for the company select, loaded once per session: "NVDA" and its name. */
let companyNames: Promise<Map<string, string | null>> | null = null;

function loadCompanyNames(): Promise<Map<string, string | null>> {
  companyNames ??= listInstruments()
    .then(
      (instruments) =>
        new Map(
          instruments
            .filter((instrument) => instrument.role === "watchlist")
            .map((instrument) => [instrument.symbol, instrument.name] as const)
        )
    )
    .catch(() => {
      companyNames = null; // try again next time; the select still works with tickers alone
      return new Map<string, string | null>();
    });
  return companyNames;
}

export function clearCompanyNames(): void {
  companyNames = null;
}

type CompanyOption = { value: string; label: string; name: string | null };

/**
 * Which companies to show: a searchable select, several at once, matched on ticker or name. Empty
 * means all. It scales to any watchlist, which a row of chips did not (DESIGN.md, Events).
 */
export function CompanySelect({
  options,
  selected,
  onChange
}: {
  /** Tickers to offer besides the watchlist (those with filings, say). */
  options: string[];
  selected: string[];
  onChange: (tickers: string[]) => void;
}) {
  const [names, setNames] = useState<Map<string, string | null>>(new Map());
  useEffect(() => {
    let cancelled = false;
    void loadCompanyNames().then((loaded) => {
      if (!cancelled) setNames(loaded);
    });
    return () => {
      cancelled = true;
    };
  }, []);
  // A ticker in the address but no longer on the watchlist still shows, so it can be removed.
  const tickers = [...new Set([...names.keys(), ...options, ...selected])].sort();
  const choices: CompanyOption[] = tickers.map((ticker) => ({
    value: ticker,
    label: ticker,
    name: names.get(ticker) ?? null
  }));
  return (
    <Select<string[], CompanyOption>
      mode="multiple"
      allowClear
      showSearch={{
        filterOption: (input, option) => {
          const text = input.trim().toLowerCase();
          return (
            !!option &&
            (option.value.toLowerCase().includes(text) ||
              (option.name ?? "").toLowerCase().includes(text))
          );
        }
      }}
      aria-label="Companies"
      placeholder="All companies"
      className="w-full sm:w-[240px]"
      value={selected}
      onChange={onChange}
      options={choices}
      optionRender={(option) =>
        option.data.name ? `${option.data.value} · ${option.data.name}` : option.data.value
      }
      maxTagCount="responsive"
      maxTagPlaceholder={(omitted) => `+${omitted.length}`}
    />
  );
}

/** A muted label in front of a filter whose options don't name it ("Importance", "Scope"). */
export function FilterLabel({ children }: { children: string }) {
  return <span className="text-secondary text-text-muted">{children}</span>;
}

export type EventsView = "news" | "filings";

/**
 * News | Filings, the Events page's two lists, as tabs under the title (DESIGN.md, Events). Each
 * adds "· N High today" when there is any: muted for news, which has High stories most days, amber
 * for filings, which rarely do and were pushed.
 */
export function EventTabs({
  value,
  onChange,
  newsHighToday,
  filingsHighToday,
  extra
}: {
  value: EventsView;
  onChange: (view: EventsView) => void;
  newsHighToday: number;
  filingsHighToday: number;
  /** At the end of the tab strip: a setting for the shown tab (the Slack news alerts switch). */
  extra?: ReactNode;
}) {
  const label = (name: string, count: number, amber: boolean) => (
    <span>
      {name}
      {count > 0 && (
        <span
          className={`font-normal ${amber ? "text-semantic-warning" : "text-text-muted"}`}
        >{` · ${count} High today`}</span>
      )}
    </span>
  );
  return (
    <Tabs
      className="sentinel-event-tabs"
      activeKey={value}
      onChange={(key) => onChange(key as EventsView)}
      tabBarExtraContent={extra ? { right: extra } : undefined}
      items={[
        { key: "news", label: label("News", newsHighToday, false) },
        { key: "filings", label: label("Filings", filingsHighToday, true) }
      ]}
    />
  );
}
