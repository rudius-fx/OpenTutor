/**
 * useBlockEngagement — IntersectionObserver-based tracking of block visibility.
 *
 * Tracks how long a block is visible (>5s threshold) and batches
 * engagement events to the backend every 30 seconds.
 */

import { useEffect, useRef } from "react";
import {
  enqueueEngagementEvent,
  ensureEngagementFlushTimer,
  recordBlockEvent,
} from "@/lib/block-system/engagement";

export { recordBlockEvent };

const VISIBILITY_THRESHOLD_MS = 5_000;
const STUDY_TIME_THRESHOLD_MS = 60_000; // 60s of focused time → study_time event

export function useBlockEngagement(
  blockId: string,
  blockType: string,
  courseId: string,
): React.RefObject<HTMLDivElement | null> {
  const ref = useRef<HTMLDivElement | null>(null);
  const visibleSince = useRef<number | null>(null);

  useEffect(() => {
    ensureEngagementFlushTimer();
    const el = ref.current;
    if (!el) return;

    const recordDuration = (duration: number) => {
      if (duration < VISIBILITY_THRESHOLD_MS) return;
      enqueueEngagementEvent({
        block_type: blockType,
        event_type: "view",
        duration_ms: duration,
        course_id: courseId,
      });
      if (duration >= STUDY_TIME_THRESHOLD_MS) {
        enqueueEngagementEvent({
          block_type: blockType,
          event_type: "study_time",
          duration_ms: duration,
          course_id: courseId,
        });
      }
    };

    const observer = new IntersectionObserver(
      ([entry]) => {
        if (entry.isIntersecting) {
          visibleSince.current = Date.now();
        } else if (visibleSince.current) {
          const duration = Date.now() - visibleSince.current;
          visibleSince.current = null;
          recordDuration(duration);
        }
      },
      { threshold: 0.5 },
    );

    observer.observe(el);
    return () => {
      observer.disconnect();
      if (visibleSince.current) {
        const duration = Date.now() - visibleSince.current;
        recordDuration(duration);
        visibleSince.current = null;
      }
    };
  }, [blockId, blockType, courseId]);

  return ref;
}
