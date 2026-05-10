type LogLevel = "debug" | "info" | "warn" | "error";

const isProd = (() => {
  try {
    return Boolean(import.meta.env?.PROD);
  } catch {
    return false;
  }
})();

function emit(level: LogLevel, scope: string, meta?: Record<string, unknown>): void {
  if (isProd && level === "debug") return;
  const payload = meta ? { scope, ...meta } : { scope };
  switch (level) {
    case "debug":
      // eslint-disable-next-line no-console
      console.debug(`[kid-ui:${scope}]`, payload);
      return;
    case "info":
      // eslint-disable-next-line no-console
      console.info(`[kid-ui:${scope}]`, payload);
      return;
    case "warn":
      // eslint-disable-next-line no-console
      console.warn(`[kid-ui:${scope}]`, payload);
      return;
    case "error":
      // eslint-disable-next-line no-console
      console.error(`[kid-ui:${scope}]`, payload);
      return;
  }
}

export const log = {
  debug: (scope: string, meta?: Record<string, unknown>) => emit("debug", scope, meta),
  info: (scope: string, meta?: Record<string, unknown>) => emit("info", scope, meta),
  warn: (scope: string, meta?: Record<string, unknown>) => emit("warn", scope, meta),
  error: (scope: string, meta?: Record<string, unknown>) => emit("error", scope, meta),
};
