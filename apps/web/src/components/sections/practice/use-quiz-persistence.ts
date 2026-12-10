/**
 * useQuizPersistence — localStorage-based quiz session persistence.
 *
 * Saves quiz progress (current index, score, answered questions) so users
 * can resume after browser close or page refresh. Auto-expires after 24h.
 */

import { useCallback } from "react";

const EXPIRY_MS = 24 * 60 * 60 * 1000; // 24 hours

export interface QuizSessionState {
  currentIdx: number;
  score: { correct: number; total: number };
  answeredMap: Record<string, string>; // problemId -> selectedOption
  answeredResults?: Record<string, boolean>; // problemId -> is_correct
  consecutiveWrong: number;
  savedAt: number;
}

interface CourseSharedAnswers {
  answeredMap: Record<string, string>;
  answeredResults: Record<string, boolean>;
  savedAt: number;
}

function storageKey(scopeKey: string): string {
  return `opentutor_quiz_${scopeKey}`;
}

function sharedAnswersKey(courseId: string): string {
  return `opentutor_quiz_answers_${courseId}`;
}

function readSharedAnswers(courseId: string): CourseSharedAnswers | null {
  try {
    const raw = localStorage.getItem(sharedAnswersKey(courseId));
    if (!raw) return null;
    const data = JSON.parse(raw) as CourseSharedAnswers;
    if (!data || typeof data.savedAt !== "number" || Date.now() - data.savedAt > EXPIRY_MS) {
      localStorage.removeItem(sharedAnswersKey(courseId));
      return null;
    }
    return {
      answeredMap: data.answeredMap && typeof data.answeredMap === "object" ? data.answeredMap : {},
      answeredResults:
        data.answeredResults && typeof data.answeredResults === "object" ? data.answeredResults : {},
      savedAt: data.savedAt,
    };
  } catch {
    return null;
  }
}

function writeSharedAnswers(courseId: string, data: CourseSharedAnswers): void {
  try {
    localStorage.setItem(sharedAnswersKey(courseId), JSON.stringify(data));
  } catch {
    // Quota exceeded or SSR — best effort
  }
}

/** 供今日队列等跨页面入口写入课程级共享作答状态，使子章节/父章节/课程题库状态无缝流转。 */
export function recordCourseQuizAnswer(
  courseId: string,
  problemId: string,
  answer: string,
  isCorrect: boolean,
): void {
  if (!courseId || !problemId) return;
  const existing = readSharedAnswers(courseId);
  writeSharedAnswers(courseId, {
    answeredMap: { ...(existing?.answeredMap ?? {}), [problemId]: answer },
    answeredResults: { ...(existing?.answeredResults ?? {}), [problemId]: isCorrect },
    savedAt: Date.now(),
  });
}

export function useQuizPersistence(scopeKey: string, sharedCourseId?: string) {
  const save = useCallback(
    (state: Omit<QuizSessionState, "savedAt">) => {
      try {
        const now = Date.now();
        const data: QuizSessionState = { ...state, savedAt: now };
        localStorage.setItem(storageKey(scopeKey), JSON.stringify(data));
        if (sharedCourseId) {
          const existing = readSharedAnswers(sharedCourseId);
          writeSharedAnswers(sharedCourseId, {
            answeredMap: { ...(existing?.answeredMap ?? {}), ...state.answeredMap },
            answeredResults: {
              ...(existing?.answeredResults ?? {}),
              ...(state.answeredResults ?? {}),
            },
            savedAt: now,
          });
        }
      } catch {
        // Quota exceeded or SSR — best effort
      }
    },
    [scopeKey, sharedCourseId],
  );

  const load = useCallback((): QuizSessionState | null => {
    try {
      let scopeData: QuizSessionState | null = null;
      const raw = localStorage.getItem(storageKey(scopeKey));
      if (raw) {
        const parsed = JSON.parse(raw) as QuizSessionState;
        if (Date.now() - parsed.savedAt > EXPIRY_MS) {
          localStorage.removeItem(storageKey(scopeKey));
        } else {
          scopeData = parsed;
        }
      }

      const shared = sharedCourseId ? readSharedAnswers(sharedCourseId) : null;
      if (!scopeData && !shared) return null;

      const mergedAnsweredMap = {
        ...(scopeData?.answeredMap ?? {}),
        ...(shared?.answeredMap ?? {}),
      };
      const mergedAnsweredResults = {
        ...(scopeData?.answeredResults ?? {}),
        ...(shared?.answeredResults ?? {}),
      };

      return {
        currentIdx: scopeData?.currentIdx ?? 0,
        score: scopeData?.score ?? { correct: 0, total: 0 },
        answeredMap: mergedAnsweredMap,
        answeredResults: mergedAnsweredResults,
        consecutiveWrong: scopeData?.consecutiveWrong ?? 0,
        savedAt: Math.max(scopeData?.savedAt ?? 0, shared?.savedAt ?? 0),
      };
    } catch {
      return null;
    }
  }, [scopeKey, sharedCourseId]);

  const clearProblemAnswers = useCallback(
    (problemIds: string[]) => {
      if (!sharedCourseId || problemIds.length === 0) return;
      const existing = readSharedAnswers(sharedCourseId);
      if (!existing) return;
      const toRemove = new Set(problemIds);
      const nextMap: Record<string, string> = {};
      for (const [key, val] of Object.entries(existing.answeredMap)) {
        if (!toRemove.has(key)) nextMap[key] = val;
      }
      const nextResults: Record<string, boolean> = {};
      for (const [key, val] of Object.entries(existing.answeredResults)) {
        if (!toRemove.has(key)) nextResults[key] = val;
      }
      writeSharedAnswers(sharedCourseId, {
        answeredMap: nextMap,
        answeredResults: nextResults,
        savedAt: Date.now(),
      });
    },
    [sharedCourseId],
  );

  const clear = useCallback(() => {
    try {
      localStorage.removeItem(storageKey(scopeKey));
    } catch {
      // best effort
    }
  }, [scopeKey]);

  return { save, load, clear, clearProblemAnswers };
}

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
