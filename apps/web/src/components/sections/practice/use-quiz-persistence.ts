/**
 * 闪卡浏览位置持久化（M1d / D19：已彻底移除测验 24h localStorage 已答锁，测验轮次状态唯一真相在后端数据库）。
 */

import { useCallback } from "react";

const EXPIRY_MS = 24 * 60 * 60 * 1000; // 24 hours

/** Flashcard-specific persistence (simpler shape). */
export interface FlashcardSessionState {
  index: number;
  reviewedCount: number;
  savedAt: number;
}

function flashcardKey(courseId: string): string {
  return `opentutor_flashcard_${courseId}`;
}

export function useFlashcardPersistence(courseId: string) {
  const save = useCallback(
    (state: Omit<FlashcardSessionState, "savedAt">) => {
      try {
        const data: FlashcardSessionState = { ...state, savedAt: Date.now() };
        localStorage.setItem(flashcardKey(courseId), JSON.stringify(data));
      } catch {
        // best effort
      }
    },
    [courseId],
  );

  const load = useCallback((): FlashcardSessionState | null => {
    try {
      const raw = localStorage.getItem(flashcardKey(courseId));
      if (!raw) return null;
      const data: FlashcardSessionState = JSON.parse(raw);
      if (Date.now() - data.savedAt > EXPIRY_MS) {
        localStorage.removeItem(flashcardKey(courseId));
        return null;
      }
      return data;
    } catch {
      return null;
    }
  }, [courseId]);

  const clear = useCallback(() => {
    try {
      localStorage.removeItem(flashcardKey(courseId));
    } catch {
      // best effort
    }
  }, [courseId]);

  return { save, load, clear };
}
