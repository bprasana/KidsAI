import { useMemo } from "react";
import type { DeviceFingerprint } from "../types/chat";

function readFingerprint(): DeviceFingerprint {
  const nav: Navigator | undefined = typeof navigator !== "undefined" ? navigator : undefined;
  const scr: Screen | undefined = typeof screen !== "undefined" ? screen : undefined;
  let tz = "UTC";
  try {
    tz = Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC";
  } catch {
    tz = "UTC";
  }
  const screenStr = scr ? `${scr.width}x${scr.height}x${scr.colorDepth ?? 24}` : "0x0x0";
  return {
    user_agent: nav?.userAgent ?? "unknown",
    screen: screenStr,
    tz,
    lang: nav?.language ?? "en",
  };
}

export function useFingerprint(): DeviceFingerprint {
  return useMemo(readFingerprint, []);
}

export default useFingerprint;
