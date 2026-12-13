import { useSyncExternalStore } from "react";
import { isWaking, subscribeWake } from "../api/wake";

export function WakeBanner() {
  const waking = useSyncExternalStore(subscribeWake, isWaking);
  if (!waking) return null;
  return (
    <p role="status" className="fixed inset-x-0 top-0 z-50 bg-amber-100 px-4 py-2 text-center text-sm text-amber-900 shadow">
      Waking up the server… The free demo host sleeps when idle; this can take a minute or two.
    </p>
  );
}
