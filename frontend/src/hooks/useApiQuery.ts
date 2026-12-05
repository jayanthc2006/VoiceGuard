/** Reusable React query hook with loading, error, and AbortController cancellation. */

import { useCallback, useEffect, useRef, useState } from "react";
import { ApiError, isApiError } from "../api/errors";

export type QueryStatus = "idle" | "loading" | "success" | "error";

export interface UseApiQueryResult<T> {
  status: QueryStatus;
  data: T | null;
  error: ApiError | null;
  isLoading: boolean;
  refetch: () => void;
}

export interface UseApiQueryOptions {
  /** If false, waits for an explicit refetch() call before running. */
  immediate?: boolean;
}

export function useApiQuery<T>(
  queryFn: (signal: AbortSignal) => Promise<T>,
  options: UseApiQueryOptions = {}
): UseApiQueryResult<T> {
  const { immediate = true } = options;
  const [status, setStatus] = useState<QueryStatus>(immediate ? "loading" : "idle");
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState<ApiError | null>(null);

  const queryFnRef = useRef(queryFn);
  queryFnRef.current = queryFn;
  const activeControllerRef = useRef<AbortController | null>(null);

  const execute = useCallback(() => {
    activeControllerRef.current?.abort();
    const controller = new AbortController();
    activeControllerRef.current = controller;

    setStatus("loading");
    setError(null);

    queryFnRef
      .current(controller.signal)
      .then((result) => {
        if (controller.signal.aborted) {
          return;
        }
        setData(result);
        setStatus("success");
      })
      .catch((err: unknown) => {
        if (controller.signal.aborted || (isApiError(err) && err.isAborted)) {
          return;
        }
        const normalized = isApiError(err)
          ? err
          : new ApiError({
              kind: "NETWORK",
              path: "unknown",
              message: err instanceof Error ? err.message : "Unexpected API error.",
              cause: err,
            });
        setError(normalized);
        setStatus("error");
      });
  }, []);

  useEffect(() => {
    if (immediate) {
      execute();
    }
    return () => {
      activeControllerRef.current?.abort();
    };
  }, [immediate, execute]);

  return {
    status,
    data,
    error,
    isLoading: status === "loading",
    refetch: execute,
  };
}
