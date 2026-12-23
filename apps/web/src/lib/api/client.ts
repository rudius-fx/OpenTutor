/**
 * Core API client for OpenTutor backend.
 *
 * 保持纯传输层职责：不直接依赖任何 UI 组件库（如 sonner），
 * 由应用根组件通过 `setApiErrorNotifier` 注入错误提示回调。
 */

import { apiFetch, API_BASE, buildApiHeaders } from "./fetch";

export { API_BASE };

export type ApiErrorNotifier = (err: ApiError) => void;

let apiErrorNotifier: ApiErrorNotifier | null = null;

/**
 * 注册全局 API 错误通知回调，返回注销函数。
 * 注销时按引用比对，安全兼容 React StrictMode 双次挂载/卸载。
 */
export function setApiErrorNotifier(fn: ApiErrorNotifier | null): () => void {
  apiErrorNotifier = fn;
  return () => {
    if (apiErrorNotifier === fn) {
      apiErrorNotifier = null;
    }
  };
}

function notifyApiError(err: ApiError, silent?: boolean): void {
  if (silent || typeof window === "undefined") return;
  apiErrorNotifier?.(err);
}

export type JsonObject = Record<string, unknown>;
export type NullableDateTime = string | null;

export interface ApiRequestOptions extends RequestInit {
  /** 为 true 时跳过全局错误提示回调，由调用方自行处理错误。 */
  silent?: boolean;
  /** 为 false 时遇到 401 不触发刷新或跳转登录页（用于静默探测）。 */
  recoverAuth?: boolean;
}

export class ApiError extends Error {
  status: number;
  code?: string;
  detail?: string;
  details?: Record<string, unknown>;

  constructor(
    message: string,
    options: { status: number; code?: string; detail?: string; details?: Record<string, unknown> },
  ) {
    super(message);
    this.name = "ApiError";
    this.status = options.status;
    this.code = options.code;
    this.detail = options.detail;
    this.details = options.details;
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
    | { detail?: string; message?: string; code?: string; details?: Record<string, unknown> }
    | null;
  const detail = payload?.detail || payload?.message || fallbackDetail;

  return new ApiError(detail, {
    status: res.status,
    code: payload?.code,
    detail,
    details: payload?.details && typeof payload.details === "object" ? payload.details : undefined,
  });
}

const MAX_RETRIES = 4;
const MAX_429_RETRIES = 1;
const RETRY_BASE_MS = 1500;
const IDEMPOTENT_METHODS = new Set(["GET", "HEAD"]);

function isRetryable(status: number): boolean {
  return status >= 500 || status === 429;
}

function requestMethod(options?: RequestInit): string {
  return (options?.method ?? "GET").toUpperCase();
}

function isIdempotentMethod(method: string): boolean {
  return IDEMPOTENT_METHODS.has(method);
}

function isNetworkTypeError(err: TypeError): boolean {
  return (
    err.message.includes("fetch") ||
    err.message.includes("network") ||
    err.message === "Failed to fetch" ||
    err.message.includes("NetworkError")
  );
}

function callerAbortError(): DOMException {
  return new DOMException("The operation was aborted.", "AbortError");
}

async function sleep(ms: number, signal?: AbortSignal | null): Promise<void> {
  if (signal?.aborted) throw callerAbortError();
  await new Promise<void>((resolve, reject) => {
    const timer = setTimeout(() => {
      signal?.removeEventListener("abort", onAbort);
      resolve();
    }, ms);
    const onAbort = () => {
      clearTimeout(timer);
      reject(callerAbortError());
    };
    signal?.addEventListener("abort", onAbort, { once: true });
  });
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

async function fetchWithRetry(
  path: string,
  options: ApiRequestOptions | undefined,
  includeJsonContentType: boolean,
): Promise<Response> {
  const { silent, ...fetchOptions } = options ?? {};
  const retryable = isIdempotentMethod(requestMethod(fetchOptions));
  const callerSignal = fetchOptions.signal;
  let lastError: Error | undefined;

  for (let attempt = 0; attempt <= MAX_RETRIES; attempt++) {
    if (callerSignal?.aborted) throw callerAbortError();
    try {
      // Built per attempt on purpose: `apiFetch` may have refreshed the token
      // in between, and headers created once outside the loop would be stale.
      const res = await apiFetch(path, {
        ...fetchOptions,
        includeJsonContentType,
      });

      if (!res.ok) {
        const err = await parseApiError(res);
        const maxAttempts = res.status === 429 ? MAX_429_RETRIES : MAX_RETRIES;
        if (retryable && attempt < maxAttempts && isRetryable(res.status)) {
          lastError = err;
          await sleep(retryDelay(attempt, res.headers.get("Retry-After")), callerSignal);
          continue;
        }
        notifyApiError(err, silent);
        throw err;
      }

      return res;
    } catch (err) {
      if (callerSignal?.aborted) {
        throw err instanceof Error ? err : callerAbortError();
      }
      // Abort errors from apiFetch's own timeout are retryable on idempotent methods
      if (retryable && err instanceof DOMException && err.name === "AbortError" && attempt < MAX_RETRIES) {
        lastError = new TypeError("Request timed out");
        await sleep(retryDelay(attempt), callerSignal);
        continue;
      }
      // Network errors (fetch throws TypeError for network failures).
      // Only retry genuine network errors, not JSON.parse or other TypeErrors.
      if (retryable && err instanceof TypeError && attempt < MAX_RETRIES && isNetworkTypeError(err)) {
        lastError = err;
        await sleep(retryDelay(attempt), callerSignal);
        continue;
      }
      throw err;
    }
  }

  throw lastError ?? new TypeError("Request failed");
}

export async function request<T>(path: string, options?: ApiRequestOptions): Promise<T> {
  const res = await fetchWithRetry(path, options, true);

  if (res.status === 204) {
    return undefined as T;
  }

  const text = await res.text();
  return text ? (JSON.parse(text) as T) : (undefined as T);
}

export interface BinaryResponse {
  blob: Blob;
  fileName: string | null;
  contentType: string;
}

export async function requestBlob(
  path: string,
  options?: ApiRequestOptions,
): Promise<BinaryResponse> {
  const res = await fetchWithRetry(path, options, false);
  const blob = await res.blob();
  const fileName = parseFilenameFromDisposition(res.headers.get("Content-Disposition"));
  return {
    blob,
    fileName,
    contentType: res.headers.get("Content-Type") || "application/octet-stream",
  };
}
