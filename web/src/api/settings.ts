import { apiFetch } from "./client";

/** The switch for news alerts in Slack (ADR 0032); filing alerts never read it. */
export type NewsAlertsSetting = {
  enabled: boolean;
  updated_at: string | null;
  updated_by: string | null;
};

export function getNewsAlerts(): Promise<NewsAlertsSetting> {
  return apiFetch<NewsAlertsSetting>("/api/settings/news-alerts");
}

export function setNewsAlerts(enabled: boolean): Promise<NewsAlertsSetting> {
  return apiFetch<NewsAlertsSetting>("/api/settings/news-alerts", {
    method: "PUT",
    body: JSON.stringify({ enabled })
  });
}
