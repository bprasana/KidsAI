// Minimal ambient declarations for the node-only modules we touch in tests.
// We intentionally do NOT depend on @types/node at runtime; the real Node
// implementation is loaded by Vitest at execution time.
declare module "node:crypto" {
  export const webcrypto: Crypto;
}

// Playwright e2e specs run on Node and need to read a couple of env vars.
// We avoid pulling in @types/node by declaring the narrow subset we use.
declare const process: {
  env: { [key: string]: string | undefined };
};
