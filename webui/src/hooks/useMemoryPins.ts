import { useCallback, useEffect, useRef, useState } from "react";

import { useClient } from "@/providers/ClientProvider";
import {
  ApiError,
  fetchMemoryPins,
  setMemoryPin,
  type MemoryPins,
} from "@/lib/api";

/** The pinned guidance pages (the rules injected into every prompt) and the
 *  one write that changes them.
 *
 * `setPin` resolves with the refreshed set and also stores it, so every
 * surface reading `data` follows a change made from any of them. It rethrows
 * on failure — the caller owns how a rejected pin is explained. `busy` is
 * shared so no two pin changes are in flight at once. */
export function useMemoryPins(enabled: boolean): {
  data: MemoryPins | null;
  error: string | null;
  busy: boolean;
  refresh: () => Promise<void>;
  setPin: (ref: string, pinned: boolean) => Promise<MemoryPins>;
} {
  const { token } = useClient();
  const tokenRef = useRef(token);
  tokenRef.current = token;
  const [data, setData] = useState<MemoryPins | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  // Bumped on every load and write. A read that started before a later
  // write must not land after it and put the older set back.
  const seqRef = useRef(0);

  const refresh = useCallback(async () => {
    if (!tokenRef.current) return;
    const seq = ++seqRef.current;
    try {
      const next = await fetchMemoryPins(tokenRef.current);
      if (seq !== seqRef.current) return;
      setError(null);
      setData(next);
    } catch (e) {
      if (seq !== seqRef.current) return;
      const msg = e instanceof ApiError ? `HTTP ${e.status}` : (e as Error).message;
      setError(msg);
    }
  }, []);

  const setPin = useCallback(async (ref: string, pinned: boolean) => {
    setBusy(true);
    try {
      const next = await setMemoryPin(tokenRef.current ?? "", ref, pinned);
      seqRef.current += 1;
      setData(next);
      setError(null);
      return next;
    } finally {
      setBusy(false);
    }
  }, []);

  useEffect(() => {
    if (!enabled) return;
    void refresh();
  }, [enabled, refresh]);

  return { data, error, busy, refresh, setPin };
}
