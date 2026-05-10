import type { ReactNode } from "react";
import { useCallback, useEffect, useState } from "react";
import styles from "./dashboard.module.css";
import { useDecryption } from "../../hooks/useDecryption";
import {
  isUnlocked,
  type WrappedChildKeyMaterial,
} from "../../services/cryptoService";
import { log } from "../../lib/log";
import type { AuthedFetch } from "../../hooks/useAuth";
import { ApiError } from "../../lib/api";

export interface WeeklyReportProps {
  childId: string;
  wrappedCk: WrappedChildKeyMaterial | null;
  authedFetch: AuthedFetch;
  /** Optional CTA: navigate to the login screen so the user can re-enter
   *  passphrase. Falls back to a window.location swap. */
  onRequestUnlock?: () => void;
}

interface EncryptedReportPayload {
  ciphertext: string;
  nonce: string;
  /**
   * Backend exposes ``last_updated_at`` (filesystem mtime); old code
   * referenced ``generated_at``. We accept either to stay compatible.
   */
  last_updated_at?: string | null;
  generated_at?: string | null;
}

type ViewState =
  | { kind: "idle" }
  | { kind: "loading" }
  | { kind: "ready"; markdown: string; generatedAt: string | null }
  | { kind: "empty" }
  | { kind: "needs-unlock" }
  | { kind: "error"; message: string };

export default function WeeklyReport({
  childId,
  wrappedCk,
  authedFetch,
  onRequestUnlock,
}: WeeklyReportProps) {
  const { decryptString } = useDecryption(childId, wrappedCk);
  const [state, setState] = useState<ViewState>({ kind: "idle" });

  const fetchReport = useCallback(async () => {
    setState({ kind: "loading" });
    if (!isUnlocked()) {
      setState({ kind: "needs-unlock" });
      return;
    }
    try {
      const enc = await authedFetch<EncryptedReportPayload>(
        `/api/dashboard/report/${childId}`,
      );
      const generatedAt = enc.last_updated_at ?? enc.generated_at ?? null;
      try {
        const text = await decryptString(enc.ciphertext, enc.nonce);
        setState({ kind: "ready", markdown: text, generatedAt });
      } catch (err) {
        log.warn("report.decrypt.fail", {
          error: err instanceof Error ? err.name : "unknown",
        });
        setState({ kind: "needs-unlock" });
      }
    } catch (err) {
      const message = err instanceof Error ? err.message : "Couldn't load.";
      const status =
        err instanceof ApiError
          ? err.status
          : (err as { status?: unknown } | null)?.status;
      const looks404 =
        status === 404 ||
        /\b404\b|not[_ ]?found/i.test(message);
      if (looks404) {
        setState({ kind: "empty" });
        return;
      }
      log.warn("report.fetch.fail", {
        error: err instanceof Error ? err.name : "unknown",
      });
      setState({ kind: "error", message });
    }
  }, [authedFetch, childId, decryptString]);

  useEffect(() => {
    void fetchReport();
  }, [fetchReport]);

  const handleUnlock = useCallback(() => {
    if (onRequestUnlock) {
      onRequestUnlock();
      return;
    }
    if (typeof window !== "undefined") {
      window.location.assign("/parent/login");
    }
  }, [onRequestUnlock]);

  return (
    <section
      className={styles.card}
      data-testid={`parent-weekly-report-${childId}`}
      aria-labelledby={`report-${childId}`}
    >
      <header className={styles.cardHeader}>
        <h2 id={`report-${childId}`} className={styles.cardTitle}>
          Weekly report
        </h2>
        <div className={styles.heroActions}>
          <button
            type="button"
            className={styles.secondaryButton}
            onClick={() => void fetchReport()}
            data-testid={`parent-weekly-report-refresh-${childId}`}
          >
            Refresh
          </button>
        </div>
      </header>

      {state.kind === "loading" && (
        <p className={styles.muted}>Loading your weekly report…</p>
      )}

      {state.kind === "empty" && (
        <p className={styles.muted}>
          Your weekly report will appear here after the next session.
        </p>
      )}

      {state.kind === "needs-unlock" && (
        <div className={styles.noticeBanner} role="status">
          <p style={{ margin: 0 }}>
            Re-enter your passphrase to view this report. We never store it
            for you.
          </p>
          <div className={styles.heroActions} style={{ marginTop: 8 }}>
            <button
              type="button"
              className={styles.primaryButton}
              onClick={handleUnlock}
              data-testid={`parent-weekly-report-unlock-${childId}`}
            >
              Unlock dashboard
            </button>
          </div>
        </div>
      )}

      {state.kind === "error" && (
        <div role="alert" className={styles.errorBanner}>
          {state.message}
        </div>
      )}

      {state.kind === "ready" && (
        <article className={styles.reportBody}>
          {state.generatedAt && (
            <p className={styles.muted}>
              Generated {formatTimestamp(state.generatedAt)}
            </p>
          )}
          <SafeMarkdown source={state.markdown} />
        </article>
      )}
    </section>
  );
}

function formatTimestamp(iso: string): string {
  try {
    const d = new Date(iso);
    if (Number.isNaN(d.getTime())) return iso;
    return d.toLocaleString();
  } catch {
    return iso;
  }
}

/**
 * Minimal safe markdown renderer.
 *
 * Supports:
 *   - `# ` / `## ` / `### ` headings
 *   - `- ` (or `* `) bullet lists (single level)
 *   - `**bold**` and `*italic*` inline
 *   - Paragraphs (blank-line separated)
 *
 * Everything else is rendered as plain text. The renderer DOES NOT use
 * `dangerouslySetInnerHTML`; all output is built from React elements with
 * the source text inserted as text nodes only. This is the SafeReader
 * Phase 9 promise: even if Gemini emits something weird, the parent can
 * never get XSS'd from a freshly decrypted report.
 */
export function SafeMarkdown({ source }: { source: string }) {
  const blocks = parseMarkdownBlocks(source);
  return (
    <>
      {blocks.map((block, i) => {
        if (block.kind === "heading-1") {
          return <h2 key={i}>{renderInline(block.text)}</h2>;
        }
        if (block.kind === "heading-2") {
          return <h3 key={i}>{renderInline(block.text)}</h3>;
        }
        if (block.kind === "heading-3") {
          return <h4 key={i}>{renderInline(block.text)}</h4>;
        }
        if (block.kind === "list") {
          return (
            <ul key={i}>
              {block.items.map((item, j) => (
                <li key={j}>{renderInline(item)}</li>
              ))}
            </ul>
          );
        }
        return <p key={i}>{renderInline(block.text)}</p>;
      })}
    </>
  );
}

interface MdBlock {
  kind: "paragraph" | "heading-1" | "heading-2" | "heading-3" | "list";
  text: string;
  items: string[];
}

function parseMarkdownBlocks(source: string): MdBlock[] {
  const lines = source.replace(/\r\n/g, "\n").split("\n");
  const out: MdBlock[] = [];
  let buf: string[] = [];
  let inList: string[] | null = null;

  const flushParagraph = () => {
    const text = buf.join(" ").trim();
    if (text) {
      out.push({ kind: "paragraph", text, items: [] });
    }
    buf = [];
  };
  const flushList = () => {
    if (inList && inList.length) {
      out.push({ kind: "list", text: "", items: inList });
    }
    inList = null;
  };

  for (const raw of lines) {
    const line = raw.trimEnd();
    if (line.trim() === "") {
      flushParagraph();
      flushList();
      continue;
    }
    const headingMatch = /^(#{1,3})\s+(.+)$/.exec(line);
    if (headingMatch) {
      flushParagraph();
      flushList();
      const level = headingMatch[1].length;
      const text = headingMatch[2].trim();
      out.push({
        kind: level === 1 ? "heading-1" : level === 2 ? "heading-2" : "heading-3",
        text,
        items: [],
      });
      continue;
    }
    const bulletMatch = /^\s*[-*]\s+(.*)$/.exec(line);
    if (bulletMatch) {
      flushParagraph();
      if (!inList) inList = [];
      inList.push(bulletMatch[1].trim());
      continue;
    }
    flushList();
    buf.push(line.trim());
  }
  flushParagraph();
  flushList();
  return out;
}

function renderInline(text: string): ReactNode[] {
  const out: ReactNode[] = [];
  // Tokenize for **bold** and *italic*. Greedy bold first.
  const tokens = tokenizeInline(text);
  tokens.forEach((tok, i) => {
    if (tok.type === "bold") out.push(<strong key={i}>{tok.text}</strong>);
    else if (tok.type === "italic") out.push(<em key={i}>{tok.text}</em>);
    else out.push(<span key={i}>{tok.text}</span>);
  });
  return out;
}

interface InlineTok {
  type: "text" | "bold" | "italic";
  text: string;
}

function tokenizeInline(input: string): InlineTok[] {
  const out: InlineTok[] = [];
  let i = 0;
  let buf = "";
  while (i < input.length) {
    if (input.startsWith("**", i)) {
      const close = input.indexOf("**", i + 2);
      if (close > i + 2) {
        if (buf) {
          out.push({ type: "text", text: buf });
          buf = "";
        }
        out.push({ type: "bold", text: input.slice(i + 2, close) });
        i = close + 2;
        continue;
      }
    }
    if (input[i] === "*" && input[i + 1] !== "*") {
      const close = input.indexOf("*", i + 1);
      if (close > i + 1) {
        if (buf) {
          out.push({ type: "text", text: buf });
          buf = "";
        }
        out.push({ type: "italic", text: input.slice(i + 1, close) });
        i = close + 1;
        continue;
      }
    }
    buf += input[i];
    i += 1;
  }
  if (buf) out.push({ type: "text", text: buf });
  return out;
}
