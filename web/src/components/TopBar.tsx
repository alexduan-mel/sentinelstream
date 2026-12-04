import { Button, Dropdown, Layout, Segmented, Tabs, Typography } from "antd";
import { useLocation, useNavigate } from "react-router-dom";

import { useAuth } from "../auth/AuthContext";
import { US_EASTERN, zoneLabel } from "../lib/time";
import { useTimeZone, type ZoneChoice } from "../lib/timeZone";
import { useNarrow } from "../lib/useNarrow";

/** Only pages that exist get a tab (DESIGN.md: hide what is unfinished). */
export const NAV_ITEMS = [
  { key: "/", label: "Events" },
  { key: "/watchlist", label: "Watchlist" },
  { key: "/journal", label: "Journal" },
  { key: "/tasks", label: "Tasks" },
  { key: "/glossary", label: "Glossary" }
];

/** The nav tab for a path: Events for "/" and filing detail pages, other tabs also for their sub-paths. */
export function activeNavKey(pathname: string): string {
  const match = NAV_ITEMS.find((item) =>
    item.key === "/"
      ? pathname === "/" || pathname.startsWith("/filings/")
      : pathname === item.key || pathname.startsWith(`${item.key}/`)
  );
  return match?.key ?? "";
}

/**
 * Where a click on a nav tab goes, or null to stay. A tab also works when it is already selected but
 * a sub-page is open: Events closes the reading pane as × and Esc do (a step back when it was opened
 * from the list, else the list with the same filters, replacing the address so Back doesn't reopen
 * it), Watchlist leaves a ticker page, Journal leaves Log a decision.
 */
export function navTarget(
  key: string,
  pathname: string,
  search: string,
  fromList = false
): { to: string; replace: boolean } | -1 | null {
  if (pathname === key) return null;
  if (key === "/" && pathname.startsWith("/filings/")) {
    if (fromList) return -1;
    const params = new URLSearchParams(search);
    params.set("view", "filings");
    return { to: `/?${params.toString()}`, replace: true };
  }
  return { to: key, replace: false };
}

/** ET | AEDT: which clock the page's times use. Hidden for viewers whose own zone is US Eastern. */
export function ZoneToggle() {
  const { choice, localZone, setChoice } = useTimeZone();
  if (localZone === US_EASTERN) return null;
  return (
    <Segmented<ZoneChoice>
      size="small"
      aria-label="Time zone"
      value={choice}
      onChange={setChoice}
      options={[
        { value: "et", label: "ET", title: "US Eastern, the market's clock" },
        { value: "local", label: zoneLabel(new Date(), localZone), title: localZone }
      ]}
    />
  );
}

export function TopBar({ username }: { username: string }) {
  const { signOut } = useAuth();
  const navigate = useNavigate();
  const location = useLocation();
  const active = activeNavKey(location.pathname);
  const narrow = useNarrow();

  // On a phone the five tabs don't fit beside the name and the user menu, so they take a row of
  // their own under them, closer together; the name never wraps.
  return (
    <Layout.Header
      className={`flex items-center border-0 border-b border-solid border-border-default ${
        narrow ? "sentinel-top-bar-narrow flex-wrap gap-x-16" : "gap-32"
      }`}
    >
      <Typography.Text strong className="shrink-0 whitespace-nowrap !text-section-title">
        SentinelStream
      </Typography.Text>
      <Tabs
        className={`sentinel-nav-tabs min-w-0 ${narrow ? "order-last w-full" : "flex-1"}`}
        tabBarGutter={narrow ? 16 : undefined}
        activeKey={active}
        items={NAV_ITEMS}
        // onTabClick, not onChange: onChange skips a click on the tab that is already selected.
        onTabClick={(key) => {
          const fromList = (location.state as { fromList?: boolean } | null)?.fromList;
          const target = navTarget(key, location.pathname, location.search, fromList);
          if (target === -1) navigate(-1);
          else if (target) navigate(target.to, { replace: target.replace });
        }}
      />
      {narrow && <span className="flex-1" />}
      <ZoneToggle />
      <Dropdown
        trigger={["click"]}
        menu={{
          items: [{ key: "sign-out", label: "Sign out" }],
          onClick: ({ key }) => {
            if (key === "sign-out") void signOut();
          }
        }}
      >
        <Button type="text">{username}</Button>
      </Dropdown>
    </Layout.Header>
  );
}
