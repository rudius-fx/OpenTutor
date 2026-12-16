/**
 * 纯 TS 工作区块交互与可见时长事件缓冲队列。
 *
 * 供 Store 与 React Hook 共用，避免 Store 反向导入 hooks/ 目录。
 */

import { request } from "@/lib/api/client";
import { apiFetch } from "@/lib/api/fetch";

export interface EngagementEvent {
  block_type: string;
  event_type: string;
  duration_ms: number;
  course_id: string;
}

const eventBuffer: EngagementEvent[] = [];
let flushTimer: ReturnType<typeof setInterval> | null = null;
let unloadListenerAdded = false;
let consecutiveFailures = 0;

const FLUSH_INTERVAL_MS = 30_000;
const MAX_RETRY_FAILURES = 2;

async function flushEvents(): Promise<void> {
  if (eventBuffer.length === 0) return;
  const batch = eventBuffer.splice(0);
  try {
    await request("/blocks/events", {
      method: "POST",
      body: JSON.stringify({ events: batch }),
      silent: true,
    });
    consecutiveFailures = 0;
  } catch {
    consecutiveFailures += 1;
    // 尽力而为：连续失败超过阈值直接丢弃坏批次，避免失效 course_id 造成无限重传风暴
    if (consecutiveFailures <= MAX_RETRY_FAILURES && eventBuffer.length < 100) {
      eventBuffer.push(...batch);
    }
  }
}

/** 页面隐藏时使用 keepalive fetch 上报，相比 sendBeacon 可携带鉴权头。 */
function flushEventsSync(): void {
  if (eventBuffer.length === 0) return;
  const batch = eventBuffer.splice(0);
  try {
    void apiFetch("/blocks/events", {
      method: "POST",
      includeJsonContentType: true,
      keepalive: true,
      timeoutMs: null,
      body: JSON.stringify({ events: batch }),
    }).catch(() => undefined);
  } catch {
    // Best-effort
  }
}

export function ensureEngagementFlushTimer(): void {
  if (flushTimer) return;
  flushTimer = setInterval(() => void flushEvents(), FLUSH_INTERVAL_MS);
  if (typeof window !== "undefined" && !unloadListenerAdded) {
    unloadListenerAdded = true;
    window.addEventListener("visibilitychange", () => {
      if (document.visibilityState === "hidden") flushEventsSync();
    });
  }
}

export function enqueueEngagementEvent(event: EngagementEvent): void {
  ensureEngagementFlushTimer();
  eventBuffer.push(event);
}

/** 记录离散块交互事件（批准、关闭、手动增删、有效复习）。 */
export function recordBlockEvent(
  courseId: string,
  blockType: string,
  eventType: "approve" | "dismiss" | "manual_add" | "manual_remove" | "effective_review",
): void {
  enqueueEngagementEvent({
    block_type: blockType,
    event_type: eventType,
    duration_ms: 0,
    course_id: courseId,
  });
}
