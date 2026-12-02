import { Segmented } from "antd";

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

export function DayHeading({ label }: { label: string }) {
  return <span className="text-secondary font-medium text-text-secondary">{label}</span>;
}

/**
 * One chip per watchlist company, so narrowing to a company is one click. Each chip toggles, so
 * several can be on; "All companies" clears them.
 */
export function CompanyChips({
  options,
  selected,
  onChange
}: {
  options: string[];
  selected: string[];
  onChange: (tickers: string[]) => void;
}) {
  // A ticker in the address but no longer on the watchlist still shows, so it can be turned off.
  const shown = [...options, ...selected.filter((ticker) => !options.includes(ticker))];
  const chip = (label: string, pressed: boolean, onClick: () => void) => (
    <button
      key={label}
      type="button"
      aria-pressed={pressed}
      onClick={onClick}
      className={`h-24 cursor-pointer rounded border border-solid px-8 text-body ${
        pressed
          ? "border-semantic-info bg-state-selected text-text-primary"
          : "border-border-default bg-transparent text-text-secondary hover:bg-state-hover"
      }`}
    >
      {label}
    </button>
  );
  return (
    <div role="group" aria-label="Companies" className="flex flex-wrap items-center gap-4">
      {chip("All companies", selected.length === 0, () => onChange([]))}
      {shown.map((ticker) =>
        chip(ticker, selected.includes(ticker), () =>
          onChange(
            selected.includes(ticker) ? selected.filter((t) => t !== ticker) : [...selected, ticker]
          )
        )
      )}
    </div>
  );
}

export type AlertsView = "filings" | "news";

/** Filings or News: the Alerts page's two lists (ADR 0032). */
export function ViewSwitch({
  value,
  onChange,
  newsHighToday = 0
}: {
  value: AlertsView;
  onChange: (view: AlertsView) => void;
  /** Stories judged High today (New York), shown on the News option so they aren't missed. */
  newsHighToday?: number;
}) {
  return (
    <Segmented<AlertsView>
      aria-label="Show"
      value={value}
      onChange={onChange}
      options={[
        { value: "filings", label: "Filings" },
        { value: "news", label: newsHighToday > 0 ? `News · ${newsHighToday} High` : "News" }
      ]}
    />
  );
}
