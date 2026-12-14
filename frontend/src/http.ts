/** Shared HTTP client used by both `src/api.ts` and `src/lab/api.ts`.
 *
 *  Centralizes credential handling, error parsing, diagnostic timing, and 5xx
 *  error capture so every API surface behaves consistently.
 */

import { noteCall, record } from "./errors";

export type PdfSplitField = "split" | "name" | "check" | "cut";

export type ApiErrorDetail = {
  code?: string;
  previousSnapshotId?: string | null;
  cutId?: string;
  field?: PdfSplitField;
};

export class ApiError extends Error {
  constructor(
    public status: number,
    message: string,
    public detail?: ApiErrorDetail,
  ) {
    super(message);
  }
}

export function json(body: unknown, method = "POST"): RequestInit {
  return {
    method,
    headers: { "content-type": "application/json" },
    body: JSON.stringify(body),
  };
}

export async function requestRaw(path: string, init?: RequestInit): Promise<Response> {
  const url = path.startsWith("/api") ? path : `/api${path}`;
  const loggedPath = url.startsWith("/api") ? url.slice(4) || "/" : url;
  const headers = new Headers(init?.headers);
  if (typeof init?.body === "string" && !headers.has("content-type")) {
    headers.set("content-type", "application/json");
  }
  const began = performance.now();
  const response = await fetch(url, {
    credentials: "same-origin",
    ...init,
    headers,
  });
  noteCall(loggedPath, performance.now() - began, response.status);
  if (!response.ok) {
    let message = response.statusText || `Request failed (${response.status})`;
    let detail: ApiErrorDetail | undefined;
    try {
      const body = await response.json();
      if (body?.detail && typeof body.detail === "object" && typeof body.detail.message === "string") {
        detail = body.detail;
        message = body.detail.message;
      } else if (typeof body?.detail === "string" && body.detail) {
        message = body.detail;
      } else if (typeof body?.error === "string" && body.error) {
        message = body.error;
      }
    } catch {
      /* a non-JSON error body is still an error */
    }
    if (response.status >= 500) record("api", `${response.status} ${loggedPath}: ${message}`);
    throw new ApiError(response.status, message, detail);
  }
  return response;
}

export async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await requestRaw(path, init);
  if (response.status === 204) return undefined as T;
  return (await response.json()) as T;
}
