/**
 * Core API client for OpenTutor backend.
 *
 * Simple fetch-based client. Phase 1 may upgrade to tRPC or orpc.
 */

import { toast } from "sonner";

import { apiFetch, API_BASE, buildApiHeaders } from "./fetch";

export { API_BASE };

/** Show a toast for API errors (non-chat requests). */
function showApiErrorToast(err: ApiError): void {
  if (typeof window === "undefined") return;
  const description = err.status === 429
    ? "Rate limit reached. Please wait a moment."
    : err.status === 503
      ? "Service temporarily unavailable."
      : err.detail || err.message;
  toast.error("Request failed", { description, duration: 5000 });
}

export type JsonObject = Record<string, unknown>;
export type NullableDateTime = string | null;

export class ApiError extends Error {
  status: number;
  code?: string;
  detail?: string;

  constructor(message: string, options: { status: number; code?: string; detail?: string }) {
    super(message);
    this.name = "ApiError";
    this.status = options.status;
    this.code = options.code;
    this.detail = options.detail;
  }
}

export interface VersionedBatch {
  batch_id: string;
  version: number;
  replaced: boolean;
}

export interface SavedGeneratedAsset extends VersionedBatch {
  id: string;
}

export interface ContentMutationResult {
  nodes_created: number;
}

export interface GeneratedBatchSummaryBase {
  batch_id: string;
  title: string;
  current_version: number;
  is_active: boolean;
  updated_at: NullableDateTime;
}

export async function parseApiError(res: Response): Promise<ApiError> {
  const fallbackDetail = res.statusText || `API error: ${res.status}`;
  const payload = await res.json().catch(() => null) as
    | { detail?: string; message?: string; code?: string }
    | null;
  const detail = payload?.detail || payload?.message || fallbackDetail;

  return new ApiError(detail, {
    status: res.status,
    code: payload?.code,
    detail,
  });
}

const MAX_RETRIES = 4;
const MAX_429_RETRIES = 1;
const RETRY_BASE_MS = 1500;

function isRetryable(status: number): boolean {
  return status >= 500 || status === 429;
}

function retryDelay(attempt: number, retryAfterHeader?: string | null): number {
  if (retryAfterHeader) {
    const seconds = Number(retryAfterHeader);
    if (Number.isFinite(seconds) && seconds > 0) {
      return Math.min(seconds * 1000, 10_000);
    }
  }
  return RETRY_BASE_MS * 2 ** attempt + Math.random() * 500;
}

/**
 * Headers for the one request path that cannot use `apiFetch`: the XHR upload,
 * which needs `upload.onprogress` and therefore cannot be a fetch at all.
 */
export function buildSecureHeaders(
  method: string,
  headers?: HeadersInit,
  includeJsonContentType: boolean = true,
): Headers {
  return buildApiHeaders(method.toUpperCase(), headers, includeJsonContentType);
}

function parseFilenameFromDisposition(contentDisposition: string | null): string | null {
  if (!contentDisposition) return null;
  const utf8Match = contentDisposition.match(/filename\*=UTF-8''([^;]+)/i);
  if (utf8Match?.[1]) {
    try {
      return decodeURIComponent(utf8Match[1]);
    } catch {
      return utf8Match[1];
    }
  }
  const simpleMatch = contentDisposition.match(/filename="?([^"]+)"?/i);
  return simpleMatch?.[1] ?? null;
}

export async function request<T>(path: string, options?: RequestInit): Promise<T> {
  let lastError: Error | undefined;

  for (let attempt = 0; attempt <= MAX_RETRIES; attempt++) {
    try {
      // Built per attempt on purpose: `apiFetch` may have refreshed the token
      // in between, and headers created once outside the loop would be stale.
      const res = await apiFetch(path, {
        ...(options ?? {}),
        includeJsonContentType: true,
      });

      if (!res.ok) {
        const err = await parseApiError(res);
        const maxAttempts = res.status === 429 ? MAX_429_RETRIES : MAX_RETRIES;
        if (attempt < maxAttempts && isRetryable(res.status)) {
          lastError = err;
          await new Promise((r) =>
            setTimeout(r, retryDelay(attempt, res.headers.get("Retry-After"))),
          );
          continue;
        }
        showApiErrorToast(err);
        throw err;
      }

      if (res.status === 204) {
        return undefined as T;
      }

      const text = await res.text();
      return text ? (JSON.parse(text) as T) : (undefined as T);
    } catch (err) {
      // Abort errors are retryable (request timed out)
      if (err instanceof DOMException && err.name === "AbortError" && attempt < MAX_RETRIES) {
        lastError = new TypeError("Request timed out");
        await new Promise((r) => setTimeout(r, retryDelay(attempt)));
        continue;
      }
      // Network errors (fetch throws TypeError for network failures).
      // Only retry genuine network errors, not JSON.parse or other TypeErrors.
      if (
        err instanceof TypeError &&
        attempt < MAX_RETRIES &&
        (err.message.includes("fetch") || err.message.includes("network") || err.message === "Failed to fetch" || err.message.includes("NetworkError"))
      ) {
        lastError = err;
        await new Promise((r) => setTimeout(r, retryDelay(attempt)));
        continue;
      }
      throw err;
    }
  }

  throw lastError!;
}

export interface BinaryResponse {
  blob: Blob;
  fileName: string | null;
  contentType: string;
}

export async function requestBlob(path: string, options?: RequestInit): Promise<BinaryResponse> {
  let lastError: Error | undefined;

  for (let attempt = 0; attempt <= MAX_RETRIES; attempt++) {
    try {
      // `apiFetch` gives this the same 401 → refresh → retry path as JSON
      // requests, which an export download needs as much as anything else.
      const res = await apiFetch(path, {
        ...(options ?? {}),
        includeJsonContentType: false,
      });

      if (!res.ok) {
        const err = await parseApiError(res);
        const maxAttempts = res.status === 429 ? MAX_429_RETRIES : MAX_RETRIES;
        if (attempt < maxAttempts && isRetryable(res.status)) {
          lastError = err;
          await new Promise((r) =>
            setTimeout(r, retryDelay(attempt, res.headers.get("Retry-After"))),
          );
          continue;
        }
        showApiErrorToast(err);
        throw err;
      }

      const blob = await res.blob();
      const fileName = parseFilenameFromDisposition(res.headers.get("Content-Disposition"));
      return {
        blob,
        fileName,
        contentType: res.headers.get("Content-Type") || "application/octet-stream",
      };
    } catch (err) {
      if (err instanceof DOMException && err.name === "AbortError" && attempt < MAX_RETRIES) {
        lastError = new TypeError("Request timed out");
        await new Promise((r) => setTimeout(r, retryDelay(attempt)));
        continue;
      }
      if (err instanceof TypeError && attempt < MAX_RETRIES) {
        lastError = err;
        await new Promise((r) => setTimeout(r, retryDelay(attempt)));
        continue;
      }
      throw err;
    }
  }

  throw lastError!;
}
