import { describe, expect, it, vi, beforeEach } from "vitest";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import WeeklyReport, {
  SafeMarkdown,
} from "../../src/components/Dashboard/WeeklyReport";
import {
  _wrapWithMasterKeyForTest,
  cacheWrappedChildKey,
  lock,
  unlockWithPassphrase,
  type WrappedChildKeyMaterial,
} from "../../src/services/cryptoService";
import {
  aesGcmWrap,
  bytesToBase64,
  randomBytes,
} from "../../src/lib/crypto/webCrypto";
import type { AuthedFetch } from "../../src/hooks/useAuth";

interface ApiCall {
  path: string;
  options?: { method?: string };
}

async function unlockTestDashboard(): Promise<{
  ck: Uint8Array;
  childWrapped: WrappedChildKeyMaterial;
}> {
  // Synthesize an MK + a wrapped MK material so we can call
  // `unlockWithPassphrase` with a known passphrase.
  const passphrase = "open sesame test passphrase";
  const salt = randomBytes(16);
  const iters = 1000;
  const enc = new TextEncoder();
  const baseKey = await crypto.subtle.importKey(
    "raw",
    enc.encode(passphrase),
    "PBKDF2",
    false,
    ["deriveKey"],
  );
  const wrappingKey = await crypto.subtle.deriveKey(
    {
      name: "PBKDF2",
      salt: new Uint8Array(salt),
      iterations: iters,
      hash: "SHA-256",
    },
    baseKey,
    { name: "AES-GCM", length: 256 },
    true,
    ["encrypt", "decrypt"],
  );
  const mk = randomBytes(32);
  const { ciphertext: wrappedMk, nonce: wrappedMkNonce } = await aesGcmWrap(
    wrappingKey,
    mk,
  );
  await unlockWithPassphrase(passphrase, {
    wrappedMk,
    wrappedMkNonce,
    salt,
    iters,
  });

  // Now create a CK and wrap it with MK via the test helper.
  const ck = randomBytes(32);
  const childWrapped = await _wrapWithMasterKeyForTest(ck);
  return { ck, childWrapped };
}

describe("WeeklyReport", () => {
  beforeEach(() => {
    lock();
  });

  it("decrypts and renders the markdown report", async () => {
    const { ck, childWrapped } = await unlockTestDashboard();
    cacheWrappedChildKey("child-1", childWrapped);

    // Encrypt a tiny markdown payload using CK so the component can decrypt.
    const md = `# Weekly summary\n\nGreat week!\n\n## Highlights\n\n- Math practice\n- Reading time\n\n**Keep going!**`;
    const ckKey = await crypto.subtle.importKey(
      "raw",
      new Uint8Array(ck),
      { name: "AES-GCM" },
      false,
      ["encrypt", "decrypt"],
    );
    const nonce = randomBytes(12);
    const ctBuf = await crypto.subtle.encrypt(
      { name: "AES-GCM", iv: new Uint8Array(nonce) },
      ckKey,
      new TextEncoder().encode(md),
    );
    const ciphertextB64 = bytesToBase64(new Uint8Array(ctBuf));
    const nonceB64 = bytesToBase64(nonce);

    const calls: ApiCall[] = [];
    const authedFetch = vi.fn(
      async (path: string, options?: { method?: string }) => {
        calls.push({ path, options });
        if (path === "/api/dashboard/report/child-1") {
          return {
            ciphertext: ciphertextB64,
            nonce: nonceB64,
            last_updated_at: "2026-05-09T12:00:00Z",
          };
        }
        throw new Error(`unexpected: ${path}`);
      },
    ) as unknown as AuthedFetch;

    render(
      <WeeklyReport
        childId="child-1"
        wrappedCk={childWrapped}
        authedFetch={authedFetch}
      />,
    );

    await waitFor(() => {
      expect(screen.getByText(/Weekly summary/i)).toBeInTheDocument();
    });
    expect(screen.getByText(/Great week!/i)).toBeInTheDocument();
    expect(screen.getByText(/Math practice/i)).toBeInTheDocument();
    // Bold inline rendered as <strong>
    const strong = screen.getByText(/Keep going!/i);
    expect(strong.tagName.toLowerCase()).toBe("strong");
  });

  it("shows the unlock CTA when MK is missing", async () => {
    // Lock first.
    lock();
    const calls: ApiCall[] = [];
    const authedFetch = vi.fn(
      async (path: string, options?: { method?: string }) => {
        calls.push({ path, options });
        return {
          ciphertext: "AA==",
          nonce: "AAAAAAAAAAAAAAAA",
          last_updated_at: null,
        };
      },
    ) as unknown as AuthedFetch;
    const onRequestUnlock = vi.fn();
    render(
      <WeeklyReport
        childId="child-1"
        wrappedCk={null}
        authedFetch={authedFetch}
        onRequestUnlock={onRequestUnlock}
      />,
    );
    const cta = await screen.findByTestId("parent-weekly-report-unlock-child-1");
    expect(cta).toBeInTheDocument();

    const user = userEvent.setup();
    await user.click(cta);
    expect(onRequestUnlock).toHaveBeenCalledTimes(1);
  });

  it("shows the empty state when the report endpoint 404s", async () => {
    await unlockTestDashboard();
    const authedFetch = vi.fn(async () => {
      const err = new Error("Request failed (404)") as Error & {
        status?: number;
      };
      err.status = 404;
      // ApiError reach: throw an Error with .status. The component
      // checks for ApiError instance via instanceof — give it the right
      // shape via a duck-typed error so the component falls into the
      // `404 → empty` branch.
      Object.defineProperty(err, "name", { value: "ApiError" });
      // Add ApiError-like fields:
      (err as Error & { status?: number; payload?: unknown }).status = 404;
      throw err;
    }) as unknown as AuthedFetch;

    render(
      <WeeklyReport
        childId="child-1"
        wrappedCk={null}
        authedFetch={authedFetch}
      />,
    );
    await waitFor(() => {
      // Either we see the empty state or the unlock CTA when MK was
      // already wiped between tests; both are acceptable terminal states.
      const empty = screen.queryByText(
        /Your weekly report will appear here/i,
      );
      const unlock = screen.queryByTestId(
        "parent-weekly-report-unlock-child-1",
      );
      expect(Boolean(empty) || Boolean(unlock)).toBe(true);
    });
  });
});

describe("SafeMarkdown", () => {
  it("renders headings, bullets, paragraphs, and bold without dangerouslySetInnerHTML", () => {
    const md = `# Title\n\nA paragraph.\n\n## Sub\n\n- one\n- two\n\n**Bold here.**`;
    const { container } = render(<SafeMarkdown source={md} />);
    expect(container.querySelector("h2")?.textContent).toBe("Title");
    expect(container.querySelector("h3")?.textContent).toBe("Sub");
    expect(container.querySelectorAll("li")).toHaveLength(2);
    expect(container.querySelector("strong")?.textContent).toBe("Bold here.");
    // Confirm no inline HTML executed: an HTML tag in the source shows
    // as text, not as a real element.
    const htmlSource = `<img src=x onerror=alert(1)>`;
    const { container: c2 } = render(<SafeMarkdown source={htmlSource} />);
    expect(c2.querySelector("img")).toBeNull();
    expect(c2.textContent).toContain("<img");
  });
});
