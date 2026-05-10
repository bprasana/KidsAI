import { useEffect, useState } from "react";

export type SessionTimerLevel = "ok" | "warn" | "danger" | "ended";

export interface SessionTimerState {
  remainingMs: number;
  level: SessionTimerLevel;
}

const WARN_MS = 5 * 60 * 1000;
const DANGER_MS = 60 * 1000;

function compute(endsAt: number, now: number): SessionTimerState {
  const remainingMs = Math.max(0, endsAt - now);
  let level: SessionTimerLevel = "ok";
  if (remainingMs <= 0) level = "ended";
  else if (remainingMs <= DANGER_MS) level = "danger";
  else if (remainingMs <= WARN_MS) level = "warn";
  return { remainingMs, level };
}

export function useSessionTimer(endsAt: number): SessionTimerState {
  const [state, setState] = useState<SessionTimerState>(() => compute(endsAt, Date.now()));

  useEffect(() => {
    setState(compute(endsAt, Date.now()));
    const id = setInterval(() => {
      setState(compute(endsAt, Date.now()));
    }, 1000);
    return () => clearInterval(id);
  }, [endsAt]);

  return state;
}

export default useSessionTimer;
