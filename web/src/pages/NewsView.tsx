import { useCallback, useEffect, useMemo, useState, type ReactNode } from "react";
import { useSearchParams } from "react-router-dom";
import {
  Button,
  Pagination,
  Segmented,
  Space,
  Table,
  Tag,
  Tooltip,
  Typography,
  type TableColumnsType
} from "antd";
import { ReloadOutlined } from "@ant-design/icons";

import { errorMessage } from "../api/client";
import { getFilingFacets, pollLine } from "../api/filings";
import {
  linkLabel,
  listNews,
  NEWS_POLL_TASK,
  outletLabel,
  scoreHint,
  type NewsPage,
  type NewsScope,
  type NewsStory
} from "../api/news";
import { listTasks, type TaskDefinition } from "../api/tasks";
import {
  CompanySelect,
  DayHeading,
  FilterLabel,
  isDay,
  rangeLabel,
  withDayHeadings,
  type DayRow
} from "../components/ListParts";
import { LoadError } from "../components/LoadError";
import { NewsAlertsSwitch } from "../components/NewsAlertsSwitch";
import { PageTitle } from "../components/PageTitle";
import { EMPTY, Timestamp } from "../components/Timestamp";
import { formatClock, formatRelative } from "../lib/time";
import { useTimeZone } from "../lib/timeZone";
import { useNarrow } from "../lib/useNarrow";

export const NEWS_PAGE_SIZE = 50;
const REFRESH_POLL_LINE_MS = 60_000;

type Row = NewsStory | DayRow;
type Loadable<T> = { data: T | null; loading: boolean; error: string | null; at: number | null };

/** Lists loaded this session, by query, so coming back shows one at once; Refresh reloads it. */
const newsCache = new Map<string, { data: NewsPage; at: number }>();

export function clearNewsCache(): void {
  newsCache.clear();
}

function Muted({ children }: { children: ReactNode }) {
  return <Typography.Text type="secondary">{children}</Typography.Text>;
}

/** The headline as a link to the article, over a muted line of its summary. */
function Headline({ story }: { story: NewsStory }) {
  return (
    <>
      <div className="truncate" title={story.headline}>
        {story.url ? (
          <a href={story.url} target="_blank" rel="noreferrer noopener">
            {story.headline}
          </a>
        ) : (
          story.headline
        )}
      </div>
      {story.summary && (
        <div className="truncate text-secondary text-text-muted" title={story.summary}>
          {story.summary}
        </div>
      )}
    </>
  );
}

/** One line per watchlist company the story is linked to: "NVDA", or "NVDA · Mentions" when the
 *  company isn't its subject. Hovering says why. */
function Links({ story }: { story: NewsStory }) {
  return (
    <>
      {story.links.map((link) => {
        const { label, why } = linkLabel(link);
        return (
          <div key={link.ticker}>
            <Tooltip title={why}>
              <span>
                {link.ticker}
                {label !== "About" && <span className="text-text-muted">{` · ${label}`}</span>}
              </span>
            </Tooltip>
          </div>
        );
      })}
    </>
  );
}

/** High in amber, as for filings; Medium and Low neutral. The reason, quote and judge show on hover.
 *  History is never judged; a new story waits for the next poll's judgement. */
function ImportanceCell({ story }: { story: NewsStory }) {
  const score = story.score;
  if (!score) {
    return (
      <Tooltip
        title={
          story.history
            ? "History is not judged"
            : "Not judged yet: stories about a company are judged by the next news poll"
        }
      >
        <span className="cursor-help text-text-muted">{EMPTY}</span>
      </Tooltip>
    );
  }
  const label = { high: "High", medium: "Medium", low: "Low" }[score.importance];
  return (
    <Tooltip
      title={
        <>
          {scoreHint(score).map((line) => (
            <div key={line}>{line}</div>
          ))}
        </>
      }
    >
      <Tag
        className="sentinel-tag cursor-help"
        color={score.importance === "high" ? "warning" : "default"}
      >
        {label}
      </Tag>
    </Tooltip>
  );
}

const storyColumns: TableColumnsType<NewsStory> = [
  {
    title: "Published",
    dataIndex: "published_at",
    width: 150,
    render: (value: string, story) => (
      <>
        <Timestamp value={value} clockOnly />
        {story.history && (
          <Tooltip title="Loaded with the company's first news, so it counts as history, not news">
            <div className="text-secondary text-text-muted">History</div>
          </Tooltip>
        )}
      </>
    )
  },
  { title: "Company", key: "links", width: 150, render: (_, story) => <Links story={story} /> },
  { title: "Headline", key: "headline", render: (_, story) => <Headline story={story} /> },
  {
    title: "Importance",
    key: "importance",
    width: 110,
    render: (_, story) => <ImportanceCell story={story} />
  },
  {
    title: "Outlet",
    key: "outlets",
    width: 170,
    render: (_, story) => (
      <span className="text-text-secondary" title={story.outlets.join(", ")}>
        {outletLabel(story.outlets)}
      </span>
    )
  }
];

const columns: TableColumnsType<Row> = storyColumns.map((column, index) => ({
  ...column,
  onCell: (row: Row) => (isDay(row) ? { colSpan: index === 0 ? storyColumns.length : 0 } : {}),
  render: (value: unknown, row: Row, rowIndex: number) => {
    if (isDay(row)) return index === 0 ? <DayHeading label={row.label} /> : null;
    return column.render ? column.render(value, row, rowIndex) : (value as string);
  }
})) as TableColumnsType<Row>;

function PhoneRow({ story }: { story: NewsStory }) {
  const { zone } = useTimeZone();
  const who = story.links.map((link) => link.ticker).join(", ");
  const outlet = outletLabel(story.outlets);
  return (
    <div className="border-0 border-b border-solid border-b-border-default px-8 py-8">
      <div className="font-medium text-text-primary">
        {[who, outlet].filter(Boolean).join(" · ")}
      </div>
      <Headline story={story} />
      <div className="mt-4 flex flex-wrap items-center gap-x-8 text-secondary text-text-muted">
        <span>
          {formatClock(story.published_at, undefined, zone).text}
          {story.history && " · History"}
        </span>
        {story.score && <ImportanceCell story={story} />}
      </div>
    </div>
  );
}

/**
 * The Events page's News tab, its default: watchlist news from Finnhub, newest first, one line per
 * story (ADR 0032). By default only stories judged High for a company they are about (its name leads
 * the headline), as the Filings tab shows High filings; "All" shows every story, and "All mentions"
 * adds those that only name a company.
 */
export function NewsView({ tabs }: { tabs: ReactNode }) {
  const [params, setParams] = useSearchParams();
  const narrow = useNarrow();
  const { zone: timeZone } = useTimeZone();
  const search = params.toString();
  const { tickers, scope, importance, page } = useMemo(() => {
    const current = new URLSearchParams(search);
    return {
      tickers: current.getAll("ticker"),
      scope: (current.get("scope") === "all" ? "all" : "about") as NewsScope,
      // High news by default, like High filings; "importance=all" shows every story.
      importance: (current.get("importance") === "all" ? "all" : "high") as "high" | "all",
      page: Math.max(1, Number.parseInt(current.get("page") ?? "1", 10) || 1)
    };
  }, [search]);
  const [news, setNews] = useState<Loadable<NewsPage>>({
    data: null,
    loading: true,
    error: null,
    at: null
  });
  const [companies, setCompanies] = useState<string[]>([]);
  const [poller, setPoller] = useState<TaskDefinition | undefined>(undefined);
  const [now, setNow] = useState(() => new Date());

  const setFilter = useCallback(
    (key: string, value: string | string[] | null) => {
      setParams(
        (current) => {
          const next = new URLSearchParams(current);
          next.delete(key);
          for (const item of Array.isArray(value) ? value : value ? [value] : []) {
            next.append(key, item);
          }
          if (key !== "page") next.delete("page");
          return next;
        },
        { replace: true }
      );
    },
    [setParams]
  );

  const query = useMemo(
    () => ({
      tickers,
      scope,
      importance: importance === "high" ? ("high" as const) : undefined,
      limit: NEWS_PAGE_SIZE,
      offset: (page - 1) * NEWS_PAGE_SIZE
    }),
    [tickers, scope, importance, page]
  );
  const cacheKey = useMemo(() => JSON.stringify(query), [query]);

  const load = useCallback(
    async (force = false) => {
      const cached = force ? undefined : newsCache.get(cacheKey);
      if (cached) {
        setNews({ data: cached.data, loading: false, error: null, at: cached.at });
        return;
      }
      setNews((current) => ({ ...current, loading: true, error: null }));
      try {
        const data = await listNews(query);
        const at = Date.now();
        newsCache.set(cacheKey, { data, at });
        setNews({ data, loading: false, error: null, at });
      } catch (error) {
        setNews((current) => ({ ...current, loading: false, error: errorMessage(error) }));
      }
    },
    [cacheKey, query]
  );

  useEffect(() => {
    void load();
  }, [load]);

  // Companies with filings join the watchlist in the select; if they fail to load, the list still works unfiltered.
  useEffect(() => {
    getFilingFacets()
      .then((facets) => setCompanies(facets.tickers))
      .catch(() => undefined);
  }, []);

  // The poll line re-reads the news poll's schedule every minute.
  useEffect(() => {
    let cancelled = false;
    const tick = () => {
      listTasks()
        .then((tasks) => {
          if (cancelled) return;
          setPoller(tasks.find((task) => task.task_id === NEWS_POLL_TASK));
          setNow(new Date());
        })
        .catch(() => undefined);
    };
    tick();
    const timer = setInterval(tick, REFRESH_POLL_LINE_MS);
    return () => {
      cancelled = true;
      clearInterval(timer);
    };
  }, []);

  const refresh = useCallback(() => {
    newsCache.clear();
    void load(true);
  }, [load]);

  const items = useMemo(() => news.data?.items ?? [], [news.data]);
  const rows = useMemo(
    () => withDayHeadings(items, now, timeZone, (story) => story.published_at),
    [items, now, timeZone]
  );
  const total = news.data?.total ?? 0;
  const filtered = tickers.length > 0 || scope !== "about" || importance !== "high";
  const empty = filtered ? "No news matches these filters" : "No High news yet";
  const poll = pollLine(poller, now, "News polling is off");
  const updated = news.at === null ? null : `Updated ${formatRelative(new Date(news.at), now)}`;

  return (
    <Space orientation="vertical" size={16} className="w-full">
      <div className="flex flex-wrap items-center justify-between gap-8">
        <PageTitle title="Events" />
        <Space size={12} wrap>
          {poll && <Muted>{poll}</Muted>}
          {updated && <Muted>{updated.replace("<1m ago", "just now")}</Muted>}
          <Button
            size="small"
            icon={<ReloadOutlined />}
            loading={news.loading && news.data !== null}
            onClick={refresh}
          >
            Refresh
          </Button>
        </Space>
      </div>

      {tabs}
      <div className="flex flex-wrap items-center gap-8">
        <Space size={8} wrap className={narrow ? "w-full [&>.ant-space-item]:w-full" : undefined}>
          <CompanySelect
            options={companies}
            selected={tickers}
            onChange={(value) => setFilter("ticker", value)}
          />
          <Space size={8}>
            <FilterLabel>Importance</FilterLabel>
            <Segmented<"high" | "all">
              aria-label="Importance"
              value={importance}
              onChange={(value) => setFilter("importance", value === "high" ? null : value)}
              options={[
                { value: "high", label: "High" },
                { value: "all", label: "All" }
              ]}
            />
          </Space>
          <Space size={8}>
            <FilterLabel>Scope</FilterLabel>
            <Segmented<NewsScope>
              aria-label="Scope"
              value={scope}
              onChange={(value) => setFilter("scope", value === "about" ? null : value)}
              options={[
                { value: "about", label: "About the company" },
                { value: "all", label: "All mentions" }
              ]}
            />
          </Space>
        </Space>
        {/* On a phone the switch sits under the filters; on a wider screen it ends the tab strip. */}
        {narrow && <NewsAlertsSwitch />}
      </div>

      {news.error ? (
        <LoadError message={news.error} onRetry={() => void load(true)} />
      ) : (
        <div>
          {narrow ? (
            news.loading && news.data === null ? (
              <Muted>Loading…</Muted>
            ) : rows.length === 0 ? (
              <Muted>{empty}</Muted>
            ) : (
              <section
                aria-label="News"
                className="border-0 border-t border-solid border-border-default"
              >
                {rows.map((row) =>
                  isDay(row) ? (
                    <div
                      key={`day-${row.day}`}
                      className="border-0 border-b border-solid border-b-border-default bg-bg-surface px-8 py-4"
                    >
                      <DayHeading label={row.label} />
                    </div>
                  ) : (
                    <PhoneRow key={row.id} story={row} />
                  )
                )}
              </section>
            )
          ) : (
            <Table<Row>
              aria-label="News"
              rowKey={(row) => (isDay(row) ? `day-${row.day}` : String(row.id))}
              onRow={(row) => (isDay(row) ? { className: "sentinel-day-row" } : {})}
              size="small"
              tableLayout="fixed"
              columns={columns}
              dataSource={rows}
              loading={news.loading && news.data === null}
              pagination={false}
              locale={{ emptyText: <Muted>{empty}</Muted> }}
            />
          )}
          {total > 0 && (
            <Pagination
              className="!mt-16 flex justify-end"
              size="small"
              current={page}
              pageSize={NEWS_PAGE_SIZE}
              total={total}
              showSizeChanger={false}
              showTotal={rangeLabel}
              onChange={(next) => setFilter("page", next > 1 ? String(next) : null)}
            />
          )}
        </div>
      )}
    </Space>
  );
}
