import { useCallback, useEffect, useState } from "react";
import { Collapse, Descriptions, Space, Table, Tag, Typography, type TableColumnsType } from "antd";
import { Link } from "react-router-dom";

import { errorMessage } from "../api/client";
import {
  form4CodeLabel,
  formLabel,
  getFiling,
  itemLabel,
  type FilingDetail,
  type FilingIssuer,
  type Form4Transaction
} from "../api/filings";
import { AlertCell, Hint, Pushed } from "../components/AlertCells";
import { BaseRateSection } from "../components/BaseRates";
import { LoadError } from "../components/LoadError";
import { SectionTitle } from "../components/PageTitle";
import { EMPTY, Timestamp } from "../components/Timestamp";
import { formatDuration } from "../lib/time";

function Muted({ children }: { children: string }) {
  return <Typography.Text type="secondary">{children}</Typography.Text>;
}

const numberFormat = new Intl.NumberFormat("en-US", { maximumFractionDigits: 4 });
const priceFormat = new Intl.NumberFormat("en-US", {
  style: "currency",
  currency: "USD",
  maximumFractionDigits: 4
});

function amount(value: number | null, format: Intl.NumberFormat = numberFormat) {
  return value === null ? <Muted>{EMPTY}</Muted> : format.format(value);
}

const issuerColumns: TableColumnsType<FilingIssuer> = [
  {
    title: "Ticker",
    dataIndex: "ticker",
    width: 90,
    render: (ticker: string | null, issuer) =>
      ticker ?? <span className="font-mono">{issuer.cik}</span>
  },
  {
    title: "Materiality",
    dataIndex: "materiality",
    width: 110,
    render: (level: FilingIssuer["materiality"]) =>
      level ? (
        <Tag className="sentinel-tag" color={level === "high" ? "warning" : "default"}>
          {level === "high" ? "High" : "Low"}
        </Tag>
      ) : (
        <Muted>{EMPTY}</Muted>
      )
  },
  {
    title: "Rule",
    dataIndex: "materiality_reason",
    render: (reason: string | null) => reason ?? <Muted>Not classified yet</Muted>
  },
  {
    title: "Seen as",
    dataIndex: "is_backfill",
    width: 110,
    render: (history: boolean) =>
      history ? (
        <Hint text="Loaded when this company was first polled or onboarded, so never pushed">
          <Muted>History</Muted>
        </Hint>
      ) : (
        "News"
      )
  },
  {
    title: "First seen",
    dataIndex: "first_seen_at",
    width: 200,
    render: (value: string) => <Timestamp value={value} />
  }
];

const transactionColumns: TableColumnsType<Form4Transaction> = [
  {
    title: "Reporting owner",
    key: "owner",
    render: (_, t) => (
      <Space orientation="vertical" size={0}>
        <span>{t.reporting_owners}</span>
        {t.owner_roles && <Muted>{t.owner_roles}</Muted>}
      </Space>
    )
  },
  {
    title: "Security",
    dataIndex: "security_title",
    render: (value: string | null) => value ?? <Muted>{EMPTY}</Muted>
  },
  {
    title: "Date",
    dataIndex: "transaction_date",
    width: 110,
    render: (value: string | null) => value ?? <Muted>{EMPTY}</Muted>
  },
  {
    title: "Code",
    dataIndex: "transaction_code",
    width: 260,
    render: (code: string) => form4CodeLabel(code)
  },
  {
    title: "Shares",
    key: "shares",
    align: "right",
    width: 130,
    render: (_, t) => (
      <span>
        {t.acquired_disposed === "D" ? "−" : t.acquired_disposed === "A" ? "+" : ""}
        {amount(t.shares)}
      </span>
    )
  },
  {
    title: "Price",
    dataIndex: "price_per_share",
    align: "right",
    width: 110,
    render: (value: number | null) => amount(value, priceFormat)
  },
  {
    title: "Owned after",
    dataIndex: "shares_owned_after",
    align: "right",
    width: 140,
    render: (value: number | null) => amount(value)
  },
  {
    title: "Held",
    dataIndex: "direct_indirect",
    width: 80,
    render: (value: Form4Transaction["direct_indirect"]) =>
      value === "D" ? "Direct" : value === "I" ? "Indirect" : <Muted>{EMPTY}</Muted>
  }
];

/** Whether "Filing record" is open, remembered per browser: someone checking delivery times wants
 *  it open on every alert they step through, someone reading wants it out of the way. */
const RECORD_OPEN_KEY = "sentinelstream.alertRecordOpen";

function readRecordOpen(): boolean {
  try {
    return window.localStorage.getItem(RECORD_OPEN_KEY) === "1";
  } catch {
    return false;
  }
}

function saveRecordOpen(open: boolean): void {
  try {
    window.localStorage.setItem(RECORD_OPEN_KEY, open ? "1" : "0");
  } catch {
    // Not remembered; the section still opens and closes for this visit.
  }
}

/** Details already loaded this session, so stepping back to one is instant. */
const detailCache = new Map<string, FilingDetail>();

/** Forget cached details (tests, and the list's Refresh, which may change delivery status). */
export function clearDetailCache(): void {
  detailCache.clear();
}

/**
 * One filing, in reading order (DESIGN.md, Filing detail): what it is and says, then what followed
 * similar filings, then the record of how it was found and pushed, collapsed. Shown in the Events
 * page's reading pane; ``toolbar`` holds the pane's Newer, Older and close.
 */
export function AlertDetail({
  accessionNo,
  toolbar
}: {
  accessionNo: string;
  toolbar?: React.ReactNode;
}) {
  const [state, setState] = useState<{
    data: FilingDetail | null;
    loading: boolean;
    error: string | null;
  }>(() => {
    const cached = detailCache.get(accessionNo);
    return { data: cached ?? null, loading: !cached, error: null };
  });

  const load = useCallback(
    async (force = false) => {
      const cached = force ? undefined : detailCache.get(accessionNo);
      if (cached) {
        setState({ data: cached, loading: false, error: null });
        return;
      }
      setState({ data: null, loading: true, error: null });
      try {
        const data = await getFiling(accessionNo);
        detailCache.set(accessionNo, data);
        setState({ data, loading: false, error: null });
      } catch (error) {
        setState({ data: null, loading: false, error: errorMessage(error) });
      }
    },
    [accessionNo]
  );

  useEffect(() => {
    void load();
  }, [load]);

  const [recordOpen, setRecordOpen] = useState(readRecordOpen);

  const bar = toolbar ? <div className="flex justify-end">{toolbar}</div> : null;
  if (state.error) {
    return (
      <Space orientation="vertical" size={16} className="w-full">
        {bar}
        <LoadError message={state.error} onRetry={() => void load(true)} />
      </Space>
    );
  }
  const filing = state.data;
  if (!filing) {
    return (
      <Space orientation="vertical" size={16} className="w-full">
        {bar}
        <Muted>Loading…</Muted>
      </Space>
    );
  }

  // The same lines as the list's Description: 8-K items, else what the filing is in plain words.
  const lines = filing.items.length > 0 ? filing.items.map(itemLabel) : filing.description;
  const title = `${filing.tickers.join(", ") || `CIK ${filing.cik}`} · ${formLabel(filing.form_type)}`;
  const latency =
    filing.slack?.status === "delivered" && filing.alert_latency_seconds !== null
      ? `${formatDuration(filing.alert_latency_seconds)} after EDGAR accepted it`
      : null;
  const listedUnder = filing.issuers.length;

  return (
    <Space orientation="vertical" size={24} className="w-full">
      <Space orientation="vertical" size={4} className="w-full">
        <div className="flex flex-wrap items-start justify-between gap-8">
          <Typography.Title level={2} className="!m-0 !text-page-title">
            {title}
          </Typography.Title>
          {toolbar}
        </div>
        <div className="flex flex-wrap items-center gap-x-8">
          <AlertCell filing={filing} />
          {latency && <Muted>{`· ${latency}`}</Muted>}
        </div>
        {filing.materiality === "high" && filing.materiality_reason && (
          <Muted>{`Flagged: ${filing.materiality_reason}`}</Muted>
        )}
        <div className="mt-8">
          {lines.map((line, index) => (
            <div
              key={line}
              className={index > 0 && filing.items.length === 0 ? "text-text-muted" : ""}
            >
              {line}
            </div>
          ))}
        </div>
        <Space size={16} wrap className="mt-8">
          <a
            href={filing.primary_document_url ?? filing.sec_url}
            target="_blank"
            rel="noopener noreferrer"
          >
            Read the filing on SEC ↗
          </a>
          {filing.tickers.length > 0 && (
            <span>
              <Muted>Key financials: </Muted>
              {filing.tickers.map((ticker, index) => (
                <span key={ticker}>
                  {index > 0 && ", "}
                  <Link to={`/watchlist/${encodeURIComponent(ticker)}`}>{ticker}</Link>
                </span>
              ))}
            </span>
          )}
          {filing.tickers.length > 0 && (
            <span>
              <Muted>Log a decision: </Muted>
              {filing.tickers.map((ticker, index) => (
                <span key={ticker}>
                  {index > 0 && ", "}
                  <Link
                    to={`/journal/new?ticker=${encodeURIComponent(ticker)}&alert=${filing.accession_no}`}
                    aria-label={`Log a decision on ${ticker}`}
                  >
                    {ticker}
                  </Link>
                </span>
              ))}
            </span>
          )}
        </Space>
      </Space>

      {filing.form4_transactions.length > 0 && (
        <Space orientation="vertical" size={8} className="w-full">
          <SectionTitle>Form 4 transactions</SectionTitle>
          <Table<Form4Transaction>
            rowKey="line_no"
            size="small"
            tableLayout="fixed"
            columns={transactionColumns}
            dataSource={filing.form4_transactions}
            pagination={false}
          />
        </Space>
      )}

      {filing.materiality === "high" && <BaseRateSection rates={filing.base_rates ?? []} />}

      <Collapse
        ghost
        size="small"
        activeKey={recordOpen ? ["record"] : []}
        onChange={(keys) => {
          const open = keys.includes("record");
          setRecordOpen(open);
          saveRecordOpen(open);
        }}
        items={[
          {
            key: "record",
            label: (
              <span>
                <span className="font-semibold">Filing record</span>
                <Muted>
                  {` · when EDGAR accepted it, when it was seen and pushed, its identifiers, and the ${
                    listedUnder === 1 ? "company" : `${listedUnder} companies`
                  } it is listed under`}
                </Muted>
              </span>
            ),
            children: (
              <Space orientation="vertical" size={16} className="w-full">
                <Descriptions
                  bordered
                  size="small"
                  column={2}
                  items={[
                    {
                      key: "accepted",
                      label: "Accepted by EDGAR",
                      children: <Timestamp value={filing.accepted_at} />
                    },
                    {
                      key: "pushed",
                      label: "Pushed to Slack",
                      children: <Pushed slack={filing.slack} />
                    },
                    {
                      key: "seen",
                      label: "First seen by the poller",
                      children: <Timestamp value={filing.first_seen_at} />
                    },
                    {
                      key: "detection",
                      label: "Detection delay",
                      children:
                        filing.detection_delay_seconds === null ? (
                          <Hint text="Loaded as history when the company was first polled or onboarded, so the gap says nothing about polling">
                            <Muted>History</Muted>
                          </Hint>
                        ) : (
                          formatDuration(filing.detection_delay_seconds)
                        )
                    },
                    {
                      key: "latency",
                      label: "Acceptance to Slack",
                      children:
                        filing.alert_latency_seconds === null ? (
                          <Muted>{EMPTY}</Muted>
                        ) : (
                          formatDuration(filing.alert_latency_seconds)
                        )
                    },
                    {
                      key: "attempts",
                      label: "Slack attempts",
                      children: filing.slack_attempts ?? <Muted>{EMPTY}</Muted>
                    },
                    {
                      key: "accession",
                      label: "Accession number",
                      children: (
                        <Typography.Text className="font-mono" copyable>
                          {filing.accession_no}
                        </Typography.Text>
                      )
                    },
                    {
                      key: "cik",
                      label: "Filer CIK",
                      children: <span className="font-mono">{filing.cik}</span>
                    },
                    { key: "filed", label: "Filing date", children: filing.filed_date },
                    {
                      key: "report",
                      label: "Period of report",
                      children: filing.report_date ?? <Muted>{EMPTY}</Muted>
                    },
                    {
                      key: "document",
                      label: "Primary document",
                      children: filing.primary_document_url ? (
                        <a
                          href={filing.primary_document_url}
                          target="_blank"
                          rel="noopener noreferrer"
                        >
                          {filing.primary_document} ↗
                        </a>
                      ) : (
                        <Muted>{EMPTY}</Muted>
                      )
                    },
                    {
                      key: "index",
                      label: "Filing index",
                      children: (
                        <a href={filing.sec_url} target="_blank" rel="noopener noreferrer">
                          SEC ↗
                        </a>
                      )
                    }
                  ]}
                />
                <SectionTitle>Companies it is listed under</SectionTitle>
                <Table<FilingIssuer>
                  rowKey="cik"
                  size="small"
                  tableLayout="fixed"
                  columns={issuerColumns}
                  dataSource={filing.issuers}
                  pagination={false}
                />
              </Space>
            )
          }
        ]}
      />
    </Space>
  );
}
