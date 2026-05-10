import { useCallback, useEffect, useMemo, useState } from "react";
import {
  Link,
  Navigate,
  Route,
  Routes,
  useNavigate,
  useParams,
} from "react-router-dom";
import styles from "./dashboard.module.css";
import {
  useAuth,
  type AuthedFetch,
  type ChildSummary,
} from "../../hooks/useAuth";
import { useDashboardLive } from "../../hooks/useDashboardLive";
import ChildOverview from "./ChildOverview";
import Settings from "./Settings";
import WeeklyReport from "./WeeklyReport";
import CreateChildForm from "./CreateChildForm";
import RecentSessions from "./RecentSessions";
import AlertsPanel from "./AlertsPanel";
import LiveMirror from "./LiveMirror";
import FeedbackSummary from "./FeedbackSummary";
import AdminLink from "../Admin/AdminLink";
import {
  isUnlocked,
  lock as cryptoLock,
  restoreMKFromSession,
} from "../../services/cryptoService";
import type { WrappedChildKeyMaterial } from "../../services/cryptoService";
import { base64ToBytes } from "../../lib/crypto/webCrypto";
import { log } from "../../lib/log";
import type { LiveSessionInfo } from "../../types/dashboard";

export default function ParentDashboard() {
  const auth = useAuth();
  const navigate = useNavigate();
  const [toast, setToast] = useState<string | null>(null);

  // Single source of truth for "currently live" sessions across the entire
  // dashboard. Children, RecentSessions, and LiveMirror all read from this
  // poll. 15s cadence is short enough that the active/expired badges feel
  // current; AbortController + visibilitychange handling are inside
  // useDashboardLive.
  const liveSessions = useDashboardLive<LiveSessionInfo[]>({
    path: "/api/dashboard/live/sessions",
    jwt: auth.jwt,
    intervalMs: 15_000,
  });

  // The wrapped CK material is delivered on every ChildSummary (via /verify-otp
  // and /api/parent/children). The plaintext CK never enters the dashboard;
  // unwrapping happens on demand inside cryptoService and is wiped right after.
  const wrappedCkByChild = useMemo<Map<string, WrappedChildKeyMaterial>>(() => {
    const m = new Map<string, WrappedChildKeyMaterial>();
    for (const c of auth.children) {
      if (c.wrapped_child_key_mk && c.wrapped_child_key_mk_nonce) {
        m.set(c.id, {
          ct: base64ToBytes(c.wrapped_child_key_mk),
          nonce: base64ToBytes(c.wrapped_child_key_mk_nonce),
        });
      }
    }
    return m;
  }, [auth.children]);

  useEffect(() => {
    if (!auth.jwt) {
      navigate("/parent/login", { replace: true });
    }
  }, [auth.jwt, navigate]);

  // Footgun 2 (closed) — on mount, try to restore the MK from the
  // tab-scoped sessionStorage cache. A successful restore leaves
  // `isUnlocked()` true so the dashboard renders fully unlocked
  // through a reload / HMR refresh without the passphrase prompt.
  // We intentionally depend on the stable `markUnlocked` callback
  // rather than the whole `auth` object so this effect runs once per
  // mount, not on every render.
  const { markUnlocked } = auth;
  useEffect(() => {
    let cancelled = false;
    void (async () => {
      const restored = await restoreMKFromSession();
      if (!cancelled && restored) {
        markUnlocked();
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [markUnlocked]);

  useEffect(() => {
    if (!toast) return;
    const id = setTimeout(() => setToast(null), 3000);
    return () => clearTimeout(id);
  }, [toast]);

  const showToast = useCallback((msg: string) => setToast(msg), []);

  const handleKill = useCallback(
    async (childSessionId: string) => {
      await auth.authedFetch("/api/auth/kill-session", {
        method: "POST",
        body: { child_session_id: childSessionId },
      });
      showToast("Session ended.");
      log.info("dashboard.session.killed");
      void liveSessions.refresh();
    },
    [auth, liveSessions, showToast],
  );

  const handleChildCreated = useCallback(
    (child: ChildSummary) => {
      auth.setChildren([...auth.children, child]);
      navigate(`/parent/dashboard/child/${child.id}`);
    },
    [auth, navigate],
  );

  const liveByChild = useMemo<Map<string, LiveSessionInfo>>(() => {
    const out = new Map<string, LiveSessionInfo>();
    for (const ls of liveSessions.data ?? []) {
      const existing = out.get(ls.child_id);
      if (
        !existing ||
        new Date(ls.started_at).getTime() >
          new Date(existing.started_at).getTime()
      ) {
        out.set(ls.child_id, ls);
      }
    }
    return out;
  }, [liveSessions.data]);

  const sessionForChild = useCallback(
    (childId: string): string | null => {
      return liveByChild.get(childId)?.child_session_id ?? null;
    },
    [liveByChild],
  );

  if (!auth.jwt) return null;

  const handleLockVault = useCallback(() => {
    // Wipe both the in-module MK and the persisted sessionStorage cache.
    // The vault badge below ticks off "Unlocked" → "Locked" on the next
    // poll inside `useAuth`. Any subsequent action that needs MK will
    // route the parent through the existing passphrase prompt
    // (re-login flow at `/parent/login`).
    cryptoLock();
    showToast("Vault locked. Sign in again to unlock.");
  }, [showToast]);

  return (
    <div className={styles.shell}>
      <Sidebar
        children={auth.children}
        unlocked={auth.unlocked}
        jwt={auth.jwt}
        onSignOut={() => {
          auth.signOut();
          navigate("/parent/login", { replace: true });
        }}
        onLockVault={handleLockVault}
      />

      <main className={styles.main} aria-live="polite">
        <Routes>
          <Route
            path=""
            element={
              <DashboardHome
                children={auth.children}
                jwt={auth.jwt}
                authedFetch={auth.authedFetch}
                onCreated={handleChildCreated}
                onToast={showToast}
              />
            }
          />
          <Route
            path="child/:childId"
            element={
              <ChildOverviewRoute
                children={auth.children}
                jwt={auth.jwt}
                authedFetch={auth.authedFetch}
                wrappedCkByChild={wrappedCkByChild}
                liveSessions={liveSessions.data}
                liveByChild={liveByChild}
                sessionForChild={sessionForChild}
                onKill={handleKill}
                onToast={showToast}
                onRequestUnlock={() =>
                  navigate("/parent/login", { replace: false })
                }
              />
            }
          />
          <Route
            path="child/:childId/report"
            element={
              <WeeklyReportRoute
                children={auth.children}
                wrappedCkByChild={wrappedCkByChild}
                authedFetch={auth.authedFetch}
                onRequestUnlock={() =>
                  navigate("/parent/login", { replace: false })
                }
              />
            }
          />
          <Route
            path="child/:childId/settings"
            element={
              <SettingsRoute
                children={auth.children}
                authedFetch={auth.authedFetch}
                onSaved={(updated) => {
                  auth.setChildren(
                    auth.children.map((c) =>
                      c.id === updated.id ? updated : c,
                    ),
                  );
                }}
                onToast={showToast}
              />
            }
          />
          <Route
            path="settings"
            element={
              <GlobalSettings jwt={auth.jwt} onToast={showToast} />
            }
          />
          <Route path="*" element={<Navigate to="" replace />} />
        </Routes>

        {toast && (
          <div role="status" className={styles.toast}>
            {toast}
          </div>
        )}
      </main>
    </div>
  );
}

interface SidebarProps {
  children: ChildSummary[];
  unlocked: boolean;
  jwt: string | null;
  onSignOut: () => void;
  onLockVault: () => void;
}

function Sidebar({
  children,
  unlocked,
  jwt,
  onSignOut,
  onLockVault,
}: SidebarProps) {
  return (
    <aside
      className={styles.sidebar}
      aria-label="Parent dashboard navigation"
    >
      <div className={styles.brand}>
        <span aria-hidden="true">🛡️</span>
        <span className={styles.brandText}>Parent Dashboard</span>
      </div>

      <Link to="" className={styles.sidebarLink} data-testid="parent-home-link">
        Home
      </Link>
      <AdminLink jwt={jwt} className={styles.sidebarLink} />

      <h2 className={styles.sidebarHeading}>Children</h2>
      <ul className={styles.childList} aria-label="Children">
        {children.length === 0 ? (
          <li className={styles.muted}>No children yet.</li>
        ) : (
          children.map((c) => (
            <li key={c.id} data-testid="child-row" data-child-id={c.id}>
              <Link
                to={`child/${c.id}`}
                className={styles.childRow}
                aria-label={`Open ${c.nickname_hint ?? "child"}`}
              >
                <span className={styles.childName}>
                  {c.nickname_hint ?? "Child"}
                </span>
                <span
                  className={`${styles.statusPill} ${
                    c.has_active_grant ? styles.statusOn : styles.statusOff
                  }`}
                >
                  {c.has_active_grant ? "Active" : "Idle"}
                </span>
              </Link>
            </li>
          ))
        )}
      </ul>

      <div className={styles.sidebarFooter}>
        <Link to="settings" className={styles.sidebarLink}>
          Settings
        </Link>
        <span
          className={`${styles.statusPill} ${
            unlocked ? styles.statusOn : styles.statusOff
          }`}
          aria-label={unlocked ? "Dashboard unlocked" : "Dashboard locked"}
        >
          {unlocked ? "Unlocked" : "Locked"}
        </span>
        <button
          type="button"
          onClick={onLockVault}
          className={styles.secondaryButton}
          data-testid="parent-lock-vault"
          disabled={!unlocked}
          aria-label="Lock vault and require passphrase to unlock"
        >
          Lock vault
        </button>
        <button
          type="button"
          onClick={onSignOut}
          className={styles.secondaryButton}
          data-testid="parent-sign-out"
        >
          Sign out
        </button>
      </div>
    </aside>
  );
}

interface DashboardHomeProps {
  children: ChildSummary[];
  jwt: string | null;
  authedFetch: AuthedFetch;
  onCreated: (child: ChildSummary) => void;
  onToast: (msg: string) => void;
}

function DashboardHome({
  children,
  jwt,
  authedFetch,
  onCreated,
  onToast,
}: DashboardHomeProps) {
  return (
    <div className={styles.homeGrid}>
      <section className={styles.heroCard}>
        <h1 className={styles.heroTitle}>Welcome back</h1>
        <p className={styles.muted}>
          {children.length === 0
            ? "Add your first child to get started."
            : "Pick a child from the sidebar to see their activity."}
        </p>
      </section>
      <CreateChildForm
        authedFetch={authedFetch}
        onCreated={onCreated}
        onToast={onToast}
      />
      <AlertsPanel jwt={jwt} onToast={onToast} />
    </div>
  );
}

interface ChildOverviewRouteProps {
  children: ChildSummary[];
  jwt: string | null;
  authedFetch: AuthedFetch;
  wrappedCkByChild: Map<string, WrappedChildKeyMaterial>;
  liveSessions: LiveSessionInfo[] | null;
  liveByChild: Map<string, LiveSessionInfo>;
  sessionForChild: (childId: string) => string | null;
  onKill: (csId: string) => Promise<void>;
  onToast: (msg: string) => void;
  onRequestUnlock: () => void;
}

function ChildOverviewRoute({
  children,
  jwt,
  authedFetch,
  wrappedCkByChild,
  liveSessions,
  liveByChild,
  sessionForChild,
  onKill,
  onToast,
  onRequestUnlock,
}: ChildOverviewRouteProps) {
  const { childId } = useParams<{ childId: string }>();
  const child = useMemo(
    () => children.find((c) => c.id === childId),
    [children, childId],
  );
  if (!child) return <Navigate to="" replace />;
  const wrappedCk = childId ? wrappedCkByChild.get(childId) ?? null : null;
  const csid = sessionForChild(child.id);
  const live = liveByChild.get(child.id) ?? null;
  const unlocked = isUnlocked();
  return (
    <div className={styles.overviewGrid}>
      {!unlocked && (
        <div role="status" className={styles.noticeBanner}>
          Some features need your passphrase. Sign back in to fully unlock.
        </div>
      )}
      <ChildOverview
        child={child}
        jwt={jwt}
        authedFetch={authedFetch}
        wrappedCk={wrappedCk}
        childSessionId={csid}
        onKillSession={onKill}
        onToast={onToast}
      />
      <RecentSessions
        childId={child.id}
        jwt={jwt}
        liveSessions={liveSessions}
      />
      <LiveMirror
        childSessionId={csid}
        jwt={jwt}
        hasOpenWs={live?.has_open_ws ?? undefined}
        onKillSession={onKill}
      />
      <FeedbackSummary childId={child.id} jwt={jwt} />
      <WeeklyReport
        childId={child.id}
        wrappedCk={wrappedCk}
        authedFetch={authedFetch}
        onRequestUnlock={onRequestUnlock}
      />
      <Settings
        child={child}
        authedFetch={authedFetch}
        onToast={onToast}
      />
      <AlertsPanel jwt={jwt} onToast={onToast} />
    </div>
  );
}

interface WeeklyReportRouteProps {
  children: ChildSummary[];
  wrappedCkByChild: Map<string, WrappedChildKeyMaterial>;
  authedFetch: AuthedFetch;
  onRequestUnlock: () => void;
}

function WeeklyReportRoute({
  children,
  wrappedCkByChild,
  authedFetch,
  onRequestUnlock,
}: WeeklyReportRouteProps) {
  const { childId } = useParams<{ childId: string }>();
  const child = children.find((c) => c.id === childId);
  if (!child) return <Navigate to="" replace />;
  const wrappedCk = childId ? wrappedCkByChild.get(childId) ?? null : null;
  return (
    <WeeklyReport
      childId={child.id}
      wrappedCk={wrappedCk}
      authedFetch={authedFetch}
      onRequestUnlock={onRequestUnlock}
    />
  );
}

interface SettingsRouteProps {
  children: ChildSummary[];
  authedFetch: AuthedFetch;
  onSaved: (updated: ChildSummary) => void;
  onToast: (msg: string) => void;
}

function SettingsRoute({
  children,
  authedFetch,
  onSaved,
  onToast,
}: SettingsRouteProps) {
  const { childId } = useParams<{ childId: string }>();
  const child = children.find((c) => c.id === childId);
  if (!child) return <Navigate to="" replace />;
  return (
    <Settings
      child={child}
      authedFetch={authedFetch}
      onSaved={onSaved}
      onToast={onToast}
    />
  );
}

interface GlobalSettingsProps {
  jwt: string | null;
  onToast: (msg: string) => void;
}

function GlobalSettings({ jwt, onToast }: GlobalSettingsProps) {
  return (
    <section className={styles.card}>
      <h1 className={styles.cardTitle}>Account settings</h1>
      <p className={styles.muted}>
        Manage your alerts and per-child settings here.
      </p>
      <AlertsPanel jwt={jwt} onToast={onToast} />
    </section>
  );
}
