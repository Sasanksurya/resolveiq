// The free hosted API sleeps after 15 idle minutes and takes about a minute to wake.
// Before a request, when the server has not answered recently, ping it until it does and
// let <WakeBanner/> say why. Pinging first means a POST is never sent twice.
export const wakeConfig = {
  enabled: import.meta.env.PROD,
  awakeForMs: 10 * 60_000,
  slowAfterMs: 2_000,
  retryMs: 3_000,
  pingTimeoutMs: 10_000,
  giveUpMs: 480_000, // the first start of a new database takes about 5 minutes
};

let waking = false;
let lastAnswer = 0;
let pending: Promise<void> | null = null;
const listeners = new Set<() => void>();

export const isWaking = () => waking;

export function subscribeWake(listener: () => void): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

function setWaking(value: boolean): void {
  if (waking === value) return;
  waking = value;
  listeners.forEach((l) => l());
}

export function markAnswered(): void {
  lastAnswer = Date.now();
}

/** The server stopped answering: ping again before the next request. */
export function markAsleep(): void {
  lastAnswer = 0;
}

async function answers(): Promise<boolean> {
  try {
    const response = await fetch("/v1/healthz", { cache: "no-store", signal: AbortSignal.timeout(wakeConfig.pingTimeoutMs) });
    // The body too: a host's "starting up" page can answer 200 with HTML.
    return response.ok && (await response.json()).status === "ok";
  } catch {
    return false;
  }
}

async function ping(): Promise<void> {
  const deadline = Date.now() + wakeConfig.giveUpMs;
  const slow = setTimeout(() => setWaking(true), wakeConfig.slowAfterMs);
  try {
    while (!(await answers())) {
      setWaking(true);
      if (Date.now() >= deadline) return; // let the real request report the error
      await new Promise((resolve) => setTimeout(resolve, wakeConfig.retryMs));
    }
    markAnswered();
  } finally {
    clearTimeout(slow);
    setWaking(false);
  }
}

/** Resolves once the server has answered (or we gave up). Concurrent callers share one ping. */
export function ensureAwake(): Promise<void> {
  if (!wakeConfig.enabled || Date.now() - lastAnswer < wakeConfig.awakeForMs) return Promise.resolve();
  pending ??= ping().finally(() => {
    pending = null;
  });
  return pending;
}
