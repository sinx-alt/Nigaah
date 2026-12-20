import { useEffect, useState } from "react";
import type { Filters } from "./types";

export const API = "http://localhost:8000";
export function query(filters: Filters) {
  return new URLSearchParams({
    modis_min: String(filters.modis), viirs: filters.viirs.join(","), type: filters.kind,
  }).toString();
}

export function useApi<T>(path: string | null) {
  const [result, setResult] = useState<{ path: string | null; data: T | null; error: string | null }>({
    path: null, data: null, error: null,
  });
  useEffect(() => {
    if (!path) return;
    const controller = new AbortController();
    fetch(API + path, { signal: controller.signal })
      .then(async response => {
        if (!response.ok) {
          const body = await response.json().catch(() => ({}));
          throw new Error(body.error || `Request failed (${response.status})`);
        }
        return response.json() as Promise<T>;
      })
      .then(data => setResult({ path, data, error: null }))
      .catch(error => {
        if (!controller.signal.aborted)
          setResult({ path, data: null, error: error instanceof Error ? error.message : "Request failed" });
      });
    return () => controller.abort();
  }, [path]);
  return {
    data: result.path === path ? result.data : null,
    error: result.path === path ? result.error : null,
    loading: Boolean(path && result.path !== path),
  };
}

export const format = (n: number | null | undefined) =>
  n == null ? "—" : Math.round(n).toLocaleString("en-IN");
