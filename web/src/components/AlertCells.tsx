import { Tag, Tooltip, Typography } from "antd";
import type { ReactNode } from "react";

import type { Filing, SlackDelivery } from "../api/filings";
import { EMPTY, Timestamp } from "./Timestamp";

/** Cells shared by the Filings list and the filing detail pane. */

function Muted({ children }: { children: string }) {
  return <Typography.Text type="secondary">{children}</Typography.Text>;
}

/** Explains a cell on hover, straight away (a native title waits about a second). */
export function Hint({ text, children }: { text: string; children: ReactNode }) {
  return (
    <Tooltip title={text} mouseEnterDelay={0.05}>
      <span className="cursor-help">{children}</span>
    </Tooltip>
  );
}

/** DESIGN.md, Alerts: `High` amber, `Low` neutral. The rule's reason shows on hover. */
export function MaterialityTag({ filing }: { filing: Filing }) {
  if (!filing.materiality) {
    return (
      <Hint text="Not classified yet">
        <Muted>{EMPTY}</Muted>
      </Hint>
    );
  }
  const high = filing.materiality === "high";
  const tag = (
    <Tag className="sentinel-tag" color={high ? "warning" : "default"}>
      {high ? "High" : "Low"}
    </Tag>
  );
  return filing.materiality_reason ? <Hint text={filing.materiality_reason}>{tag}</Hint> : tag;
}

/**
 * The list's one cell for both questions a reader asks of an alert: how material, and did it reach
 * Slack. Low is the tag alone, since Low filings are never pushed. A high one adds its delivery, or
 * says why there is none: loaded as history, or not queued yet (the poll that found it queues it).
 */
export function AlertCell({ filing }: { filing: Filing }) {
  if (filing.materiality !== "high") return <MaterialityTag filing={filing} />;
  let status: ReactNode;
  if (filing.slack?.status === "delivered") {
    status = (
      <span>
        <Muted>Pushed </Muted>
        <Timestamp value={filing.slack.delivered_at} />
      </span>
    );
  } else if (filing.slack) {
    status = <Pushed slack={filing.slack} />;
  } else if (filing.history) {
    status = (
      <Hint text="Loaded as history when the company was added, so never sent to Slack. Only filings found by the 5-minute check are.">
        <Muted>History</Muted>
      </Hint>
    );
  } else {
    status = (
      <Hint text="Not queued for Slack yet: the next poll queues it">
        <Muted>Not queued yet</Muted>
      </Hint>
    );
  }
  return (
    <span className="flex flex-wrap items-center gap-x-8">
      <MaterialityTag filing={filing} />
      {status}
    </span>
  );
}

/** The Slack time once delivered; "Queued" while waiting; "Skipped" if it will never be sent. */
export function Pushed({ slack }: { slack: SlackDelivery | null }) {
  if (slack?.status === "delivered") return <Timestamp value={slack.delivered_at} />;
  if (slack?.status === "pending") {
    return (
      <Hint text={slack.detail ? `Last attempt: ${slack.detail}` : "Sent on the next poll"}>
        <Muted>Queued</Muted>
      </Hint>
    );
  }
  if (slack?.status === "skipped") {
    return (
      <Hint text={`Not pushed: ${slack.detail ?? "no reason recorded"}`}>
        <Muted>Skipped</Muted>
      </Hint>
    );
  }
  return <Muted>{EMPTY}</Muted>;
}
