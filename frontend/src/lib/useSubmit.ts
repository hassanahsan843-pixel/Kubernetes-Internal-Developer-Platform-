import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useRef } from "react";
import { ApiError, call } from "./api";

/**
 * Send a change once. Trying again after a lost connection reuses the same key, so
 * the API recognises it and does not create a second record. A real answer, or
 * different input, starts a new key.
 */
export function useSubmit<T>(refresh: string[][], onDone?: (result: T) => void) {
  const client = useQueryClient();
  const attempt = useRef({ content: "", key: "" });
  return useMutation({
    gcTime: 0, // what was sent may be a secret, so a finished change is forgotten
    mutationFn: async (r: { path: string; method: string; body?: unknown; ifMatch?: string }) => {
      const content = JSON.stringify(r);
      if (attempt.current.content !== content) {
        attempt.current = { content, key: crypto.randomUUID() };
      }
      const headers: Record<string, string> = { "Idempotency-Key": attempt.current.key };
      if (r.ifMatch) headers["If-Match"] = r.ifMatch;
      try {
        const { data } = await call<T>(r.path, { method: r.method, body: r.body, headers });
        attempt.current.content = "";
        return data;
      } catch (error) {
        const answered = error instanceof ApiError && error.status >= 400 && error.status < 500;
        if (answered) attempt.current.content = "";
        throw error;
      }
    },
    onSuccess: async (result) => {
      await Promise.all(refresh.map((queryKey) => client.invalidateQueries({ queryKey })));
      onDone?.(result);
    },
  });
}
