import { Layout, Spin } from "antd";
import { Navigate, Outlet, useLocation } from "react-router-dom";

import { LoadError } from "../components/LoadError";
import { TopBar } from "../components/TopBar";
import { TimeZoneProvider } from "../lib/timeZone";
import { useAuth } from "./AuthContext";

/** The signed-in shell: top bar plus the page. Signed-out visitors go to /login and come back after. */
export function RequireAuth() {
  const { state, retry } = useAuth();
  const location = useLocation();

  if (state.status === "loading") {
    return (
      <div className="flex min-h-screen items-center justify-center">
        <Spin />
      </div>
    );
  }
  if (state.status === "error") {
    return (
      <div className="p-24">
        <LoadError message={state.message} onRetry={retry} />
      </div>
    );
  }
  if (state.user === null) {
    return <Navigate to="/login" replace state={{ from: location.pathname + location.search }} />;
  }
  return (
    <TimeZoneProvider>
      <Layout className="min-h-screen">
        <TopBar username={state.user.username} />
        {/* 16px at the sides on a phone, 24px from 640px up (DESIGN.md, Layout). */}
        <Layout.Content className="min-w-0 p-16 sm:p-24">
          <Outlet />
        </Layout.Content>
      </Layout>
    </TimeZoneProvider>
  );
}
