import { useEffect, useState, type ReactNode } from "react";
import { Link } from "react-router-dom";
import { ApiError, apiFetch } from "../../lib/api";
import { log } from "../../lib/log";

// Phase 9.2 — small "Admin" affordance the parent dashboard can render in its
// header. Self-contained: lazily probes ``GET /api/admin/metrics`` ONCE on
// mount and only renders the link if the probe returned 200. The result is
// cached in ``sessionStorage`` so subsequent dashboard mounts don't re-probe
// every time and quickly render the link without a network round-trip.
//
// Important: the probe runs only when this component mounts. ParentDashboard
// renders <AdminLink/> in its header; if you want to avoid the probe, just
// don't render this component for the user.
//
// The ``data-testid="admin-link-from-parent"`` makes the link greppable for
// the upcoming Playwright phase. It's only attached to the rendered <Link/>,
// not to the loading-state placeholder, so tests can wait on the link element
// directly.

const SS_KEY = "klc.parent.isAdmin";
type CachedFlag = "yes" | "no";

function readCache(): CachedFlag | null {
  try {
    const raw = sessionStorage.getItem(SS_KEY);
    if (raw === "yes" || raw === "no") return raw;
    return null;
  } catch {
    return null;
  }
}

function writeCache(flag: CachedFlag): void {
  try {
    sessionStorage.setItem(SS_KEY, flag);
  } catch {
    // ignore (private mode, quota)
  }
}

export interface AdminLinkProps {
  jwt: string | null;
  className?: string;
  children?: ReactNode;
}

export default function AdminLink({ jwt, className, children }: AdminLinkProps) {
  const cached = readCache();
  const [isAdmin, setIsAdmin] = useState<boolean | null>(
    cached === null ? null : cached === "yes",
  );

  useEffect(() => {
    if (!jwt) {
      setIsAdmin(false);
      return;
    }
    if (cached !== null) return; // already decided this session

    let cancelled = false;
    const ac = new AbortController();
    const probe = async (): Promise<void> => {
      try {
        await apiFetch("/api/admin/metrics?window_days=7", {
          jwt,
          signal: ac.signal,
        });
        if (cancelled) return;
        writeCache("yes");
        setIsAdmin(true);
      } catch (err) {
        if (cancelled) return;
        if (err instanceof DOMException && err.name === "AbortError") return;
        const status = err instanceof ApiError ? err.status : undefined;
        // Only persist a "no" decision for the fixed 403/404 cases. For 401 or
        // network errors, leave the cache empty so we re-probe next mount.
        if (status === 403 || status === 404) {
          writeCache("no");
          setIsAdmin(false);
        } else {
          setIsAdmin(false);
          log.warn("admin.link.probe.error", { status });
        }
      }
    };
    void probe();

    return () => {
      cancelled = true;
      ac.abort();
    };
  }, [jwt, cached]);

  if (!isAdmin) return null;
  return (
    <Link
      to="/admin"
      className={className}
      data-testid="admin-link-from-parent"
    >
      {children ?? "Admin"}
    </Link>
  );
}
