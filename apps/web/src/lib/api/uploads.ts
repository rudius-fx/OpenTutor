import { apiFetch } from "./fetch";
import { parseApiError, request } from "./client";

export interface UploadedSourcePdfInfo {
  page_count: number;
  is_scanned: boolean;
  sample_chars_per_page: number;
}

export interface UploadedSourceInfo {
  source_id: string;
  course_id: string | null;
  filename: string;
  ext: string;
  size_bytes: number;
  sha256: string;
  pdf_info?: UploadedSourcePdfInfo | null;
  created_at?: string | null;
}

export interface UploadSessionInfo {
  session_id: string;
  chunk_size: number;
  total_chunks: number;
  max_file_bytes: number;
}

export interface ChunkedUploadProgress {
  percent: number;
  uploadedChunks: number;
  totalChunks: number;
}

export async function listUploadedSources(
  courseId?: string | null,
  limit = 30,
): Promise<UploadedSourceInfo[]> {
  const params = new URLSearchParams({ limit: String(limit) });
  if (courseId) {
    params.set("course_id", courseId);
  }
  return request(`/uploads/sources?${params.toString()}`);
}

export async function deleteUploadSession(
  sessionId: string,
): Promise<{ session_id: string; aborted: boolean }> {
  return request(`/uploads/sessions/${sessionId}`, { method: "DELETE" });
}

/**
 * 4MB 分片上传大文件：规避反代 413 限制，支持单片重试与实时进度回调。
 */
export async function uploadFileChunked(
  courseId: string | null,
  file: File,
  options?: {
    onProgress?: (progress: ChunkedUploadProgress) => void;
    signal?: AbortSignal;
  },
): Promise<UploadedSourceInfo> {
  const initRes = await apiFetch("/uploads/sessions", {
    method: "POST",
    body: JSON.stringify({
      course_id: courseId ?? null,
      filename: file.name,
      total_size: file.size,
      content_type: file.type || null,
    }),
    timeoutMs: 30_000,
    signal: options?.signal,
  });
  if (!initRes.ok) {
    throw await parseApiError(initRes);
  }
  const session: UploadSessionInfo = await initRes.json();
  const { session_id: sessionId, chunk_size: chunkSize, total_chunks: totalChunks } = session;

  try {
    for (let idx = 0; idx < totalChunks; idx += 1) {
      if (options?.signal?.aborted) {
        throw new DOMException("Upload aborted", "AbortError");
      }
      const start = idx * chunkSize;
      const end = Math.min(file.size, start + chunkSize);
      const blob = file.slice(start, end);

      let lastErr: unknown = null;
      for (let attempt = 0; attempt < 3; attempt += 1) {
        try {
          const form = new FormData();
          form.append("file", blob, `${file.name}.part${idx}`);
          const putRes = await apiFetch(`/uploads/sessions/${sessionId}/chunks/${idx}`, {
            method: "PUT",
            body: form,
            includeJsonContentType: false,
            timeoutMs: 60_000,
            signal: options?.signal,
          });
          if (!putRes.ok) {
            throw await parseApiError(putRes);
          }
          lastErr = null;
          break;
        } catch (err) {
          lastErr = err;
          if (options?.signal?.aborted) {
            throw err;
          }
          if (attempt < 2) {
            await new Promise((resolve) => setTimeout(resolve, 600 * (attempt + 1)));
          }
        }
      }
      if (lastErr) {
        throw lastErr;
      }

      const uploadedChunks = idx + 1;
      const percent = Math.min(95, Math.round((uploadedChunks / Math.max(1, totalChunks)) * 95));
      options?.onProgress?.({ percent, uploadedChunks, totalChunks });
    }

    const completeRes = await apiFetch(`/uploads/sessions/${sessionId}/complete`, {
      method: "POST",
      body: JSON.stringify({}),
      timeoutMs: 120_000,
      signal: options?.signal,
    });
    if (!completeRes.ok) {
      throw await parseApiError(completeRes);
    }
    options?.onProgress?.({ percent: 100, uploadedChunks: totalChunks, totalChunks });
    return await completeRes.json();
  } catch (err) {
    // 失败或取消时尽力清理服务端临时分片目录
    try {
      await apiFetch(`/uploads/sessions/${sessionId}`, {
        method: "DELETE",
        timeoutMs: 10_000,
      });
    } catch {
      // ignore cleanup failure
    }
    throw err;
  }
}
