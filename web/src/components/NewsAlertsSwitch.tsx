import { useEffect, useState } from "react";
import { Switch, Typography } from "antd";

import { errorMessage } from "../api/client";
import { getNewsAlerts, setNewsAlerts, type NewsAlertsSetting } from "../api/settings";
import { formatClock } from "../lib/time";
import { useTimeZone } from "../lib/timeZone";

/**
 * "Slack news alerts": on, or off since when and by whom. Turning it off stops the next news
 * message; filing alerts are not affected, and turning it back on sends no backlog (ADR 0032).
 */
export function NewsAlertsSwitch() {
  const { zone } = useTimeZone();
  const [setting, setSetting] = useState<NewsAlertsSetting | null>(null);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    getNewsAlerts()
      .then(setSetting)
      .catch((reason) => setError(errorMessage(reason)));
  }, []);

  const change = async (enabled: boolean) => {
    setSaving(true);
    setError(null);
    try {
      setSetting(await setNewsAlerts(enabled));
    } catch (reason) {
      setError(errorMessage(reason));
    } finally {
      setSaving(false);
    }
  };

  const since =
    setting && !setting.enabled && setting.updated_at
      ? `Off since ${formatClock(setting.updated_at, undefined, zone).text}${
          setting.updated_by ? ` (${setting.updated_by})` : ""
        }; filings still go to Slack`
      : null;

  return (
    <span className="inline-flex flex-wrap items-center gap-8">
      <Switch
        size="small"
        aria-label="Slack news alerts"
        checked={setting?.enabled ?? false}
        disabled={setting === null}
        loading={saving}
        onChange={(enabled) => void change(enabled)}
      />
      <span>Slack news alerts</span>
      {since && <Typography.Text type="secondary">{since}</Typography.Text>}
      {error && <Typography.Text type="danger">{error}</Typography.Text>}
    </span>
  );
}
