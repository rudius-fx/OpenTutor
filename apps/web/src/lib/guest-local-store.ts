/**
 * 访客模式浏览器本地持久化存储（v0.35.0）。
 *
 * 将访客的题库刷题统计、进行中模拟考试、历史考试成绩单与手动调分全部保存在
 * 当前浏览器的 localStorage（前缀 `opentutor:guest:v1:`），彻底消除多访客共享
 * 服务端 `guest@opentutor.local` 账号导致的数据串号与进度覆盖。
 */

import type {
  BankAttemptStatus,
  BankPracticeOrder,
  ExamHistoryItem,
  ExamReport,
  ExamRoundActive,
  QuestionBankItem,
} from "@/lib/api";

const STORAGE_PREFIX = "opentutor:guest:v1";
const MAX_STORED_EXAM_REPORTS = 30;

export interface GuestProblemStats {
  total_attempts: number;
  correct_attempts: number;
  /** 未自动判分（manual 自评）的作答次数：计入「已答」，但不计入对错与正确率。 */
  manual_attempts?: number;
  last_user_answer: string;
  last_is_correct: boolean;
  last_answered_at: string;
}

function getStorage(): Storage | null {
  if (typeof window === "undefined") return null;
  try {
    return window.localStorage;
  } catch {
    return null;
  }
}

function practiceKey(courseId: string): string {
  return `${STORAGE_PREFIX}:practice:${courseId}`;
}

function activeExamKey(courseId: string): string {
  return `${STORAGE_PREFIX}:exam-active:${courseId}`;
}

function examHistoryKey(courseId: string): string {
  return `${STORAGE_PREFIX}:exam-history:${courseId}`;
}

function safeReadJson<T>(key: string, fallback: T): T {
  const storage = getStorage();
  if (!storage) return fallback;
  try {
    const raw = storage.getItem(key);
    if (!raw) return fallback;
    return JSON.parse(raw) as T;
  } catch {
    return fallback;
  }
}

function safeWriteJson(key: string, value: unknown): boolean {
  const storage = getStorage();
  if (!storage) return false;
  try {
    storage.setItem(key, JSON.stringify(value));
    return true;
  } catch {
    return false;
  }
}

// ── 1. 题库刷题本地统计 ──

export function getGuestPracticeStatsMap(
  courseId: string,
): Record<string, GuestProblemStats> {
  if (!courseId) return {};
  const data = safeReadJson<unknown>(practiceKey(courseId), null);
  if (!data || typeof data !== "object" || Array.isArray(data)) return {};
  return data as Record<string, GuestProblemStats>;
}

export function recordGuestPracticeAttempt(
  courseId: string,
  problemId: string,
  userAnswer: string,
  isCorrect: boolean,
  options?: { manual?: boolean },
): GuestProblemStats | null {
  if (!courseId || !problemId) return null;
  const manual = Boolean(options?.manual);
  const map = { ...getGuestPracticeStatsMap(courseId) };
  const prev = map[problemId];
  const next: GuestProblemStats = {
    total_attempts: (prev?.total_attempts ?? 0) + 1,
    correct_attempts: (prev?.correct_attempts ?? 0) + (!manual && isCorrect ? 1 : 0),
    manual_attempts: (prev?.manual_attempts ?? 0) + (manual ? 1 : 0),
    last_user_answer: userAnswer,
    last_is_correct: manual ? (prev?.last_is_correct ?? false) : isCorrect,
    last_answered_at: new Date().toISOString(),
  };
  map[problemId] = next;
  safeWriteJson(practiceKey(courseId), map);
  return next;
}

/** 已自动判分的作答次数（排除 manual 自评）。 */
function gradedAttempts(st: GuestProblemStats): number {
  return Math.max(0, st.total_attempts - (st.manual_attempts ?? 0));
}

export function overlayGuestBankItems(
  courseId: string,
  items: QuestionBankItem[],
): QuestionBankItem[] {
  const map = getGuestPracticeStatsMap(courseId);
  return items.map((item) => {
    const st = map[item.id];
    if (!st || st.total_attempts <= 0) {
      return {
        ...item,
        total_attempts: 0,
        correct_attempts: 0,
        accuracy: null,
      };
    }
    const graded = gradedAttempts(st);
    const accuracy =
      graded > 0 ? Math.round((st.correct_attempts / graded) * 10000) / 10000 : null;
    return {
      ...item,
      total_attempts: st.total_attempts,
      correct_attempts: st.correct_attempts,
      accuracy,
    };
  });
}

export function filterAndOrderGuestPracticeItems(
  courseId: string,
  items: QuestionBankItem[],
  options: {
    attemptStatus: BankAttemptStatus;
    accuracyThreshold: number;
    order: BankPracticeOrder;
    limit: number;
  },
): { totalMatched: number; items: QuestionBankItem[] } {
  const overlaid = overlayGuestBankItems(courseId, items);

  const filtered = overlaid.filter((item) => {
    const total = item.total_attempts ?? 0;
    const acc = item.accuracy;
    switch (options.attemptStatus) {
      case "unanswered":
        return total === 0;
      case "attempted":
        return total > 0;
      // 曾答错：至少有一次自动判分且存在错误（accuracy 仅基于已判分作答，manual 自评不计入）
      case "wrong_ever":
        return total > 0 && acc !== null && acc < 1;
      case "low_accuracy":
        return total > 0 && acc !== null && acc < options.accuracyThreshold;
      case "all":
      default:
        return true;
    }
  });

  const sorted = [...filtered];
  if (options.order === "lowest_accuracy") {
    sorted.sort((a, b) => {
      const aNull = a.accuracy === null ? 1 : 0;
      const bNull = b.accuracy === null ? 1 : 0;
      if (aNull !== bNull) return aNull - bNull;
      const aAcc = a.accuracy ?? 2;
      const bAcc = b.accuracy ?? 2;
      if (aAcc !== bAcc) return aAcc - bAcc;
      return a.id.localeCompare(b.id);
    });
  } else if (options.order === "difficulty_asc") {
    sorted.sort((a, b) => (a.difficulty_layer ?? 2) - (b.difficulty_layer ?? 2));
  } else if (options.order === "difficulty_desc") {
    sorted.sort((a, b) => (b.difficulty_layer ?? 2) - (a.difficulty_layer ?? 2));
  } else if (options.order === "random") {
    for (let i = sorted.length - 1; i > 0; i -= 1) {
      const j = Math.floor(Math.random() * (i + 1));
      [sorted[i], sorted[j]] = [sorted[j], sorted[i]];
    }
  }

  const safeLimit = Math.max(1, options.limit);
  return {
    totalMatched: filtered.length,
    items: sorted.slice(0, safeLimit),
  };
}

// ── 2. 模拟考试本地持久化 ──

export function getGuestActiveExam(courseId: string): ExamRoundActive | null {
  if (!courseId) return null;
  const raw = safeReadJson<ExamRoundActive | null>(activeExamKey(courseId), null);
  if (!raw || typeof raw !== "object" || !raw.id || !Array.isArray(raw.items)) {
    return null;
  }
  if (!raw.expires_at) {
    return {
      ...raw,
      remaining_seconds: null,
      is_overtime: false,
    };
  }
  const expiresMs = new Date(raw.expires_at).getTime();
  if (!Number.isFinite(expiresMs)) {
    return {
      ...raw,
      remaining_seconds: null,
      is_overtime: false,
    };
  }
  const deltaSec = Math.floor((expiresMs - Date.now()) / 1000);
  return {
    ...raw,
    remaining_seconds: Math.max(0, deltaSec),
    is_overtime: deltaSec <= 0,
  };
}

export function saveGuestActiveExam(courseId: string, exam: ExamRoundActive): void {
  if (!courseId) return;
  safeWriteJson(activeExamKey(courseId), exam);
}

export function clearGuestActiveExam(courseId: string): void {
  const storage = getStorage();
  if (!storage || !courseId) return;
  try {
    storage.removeItem(activeExamKey(courseId));
  } catch {
    // ignore
  }
}

export function isProblemInGuestActiveExam(
  courseId: string,
  problemId: string,
): boolean {
  const active = getGuestActiveExam(courseId);
  if (!active) return false;
  return active.items.some((it) => it.problem_id === problemId);
}

function readGuestExamReports(courseId: string): ExamReport[] {
  if (!courseId) return [];
  const raw = safeReadJson<unknown>(examHistoryKey(courseId), []);
  if (!Array.isArray(raw)) return [];
  return raw.filter(
    (item): item is ExamReport =>
      Boolean(item && typeof item === "object" && typeof (item as ExamReport).id === "string"),
  );
}

function writeGuestExamReports(courseId: string, reports: ExamReport[]): void {
  const key = examHistoryKey(courseId);
  let trimmed = [...reports]
    .sort((a, b) => new Date(b.created_at).getTime() - new Date(a.created_at).getTime())
    .slice(0, MAX_STORED_EXAM_REPORTS);

  // 配额不足时逐步淘汰最旧历史报告后重试
  while (trimmed.length > 0) {
    if (safeWriteJson(key, trimmed)) return;
    trimmed = trimmed.slice(0, trimmed.length - 1);
  }
}

export function saveGuestExamReport(courseId: string, report: ExamReport): void {
  if (!courseId) return;
  const existing = readGuestExamReports(courseId).filter((r) => r.id !== report.id);
  writeGuestExamReports(courseId, [report, ...existing]);
}

export function listGuestExamHistory(courseId: string): ExamHistoryItem[] {
  return readGuestExamReports(courseId).map((r) => ({
    id: r.id,
    course_id: r.course_id,
    status: r.status,
    paper_title: r.paper_title ?? null,
    total_points: r.total_points ?? null,
    earned_points: r.earned_points ?? null,
    created_at: r.created_at,
    completed_at: r.completed_at,
    time_limit_minutes: r.time_limit_minutes,
    elapsed_seconds: r.elapsed_seconds,
    total_count: r.total_count,
    answered_count: r.answered_count,
    correct_count: r.correct_count,
    accuracy: r.accuracy,
  }));
}

export function getGuestExamReport(
  courseId: string,
  roundId: string,
): ExamReport | null {
  return readGuestExamReports(courseId).find((r) => r.id === roundId) ?? null;
}

export function abandonGuestActiveExam(courseId: string): ExamReport | null {
  const active = getGuestActiveExam(courseId);
  if (!active) return null;

  const nowIso = new Date().toISOString();
  const createdMs = new Date(active.created_at).getTime();
  const elapsedSeconds = Number.isFinite(createdMs)
    ? Math.max(0, Math.floor((Date.now() - createdMs) / 1000))
    : null;

  const bySection = (active.sections ?? []).map((sec) => ({
    section_id: sec.id,
    title: sec.title,
    question_type: sec.question_type,
    total_questions: sec.problem_ids.length,
    max_points: Math.round(sec.problem_ids.length * sec.points_per_question * 100) / 100,
    earned_points: 0,
  }));

  const report: ExamReport = {
    id: active.id,
    course_id: active.course_id,
    kind: "exam",
    status: "abandoned",
    paper_title: active.paper_title ?? null,
    total_points: active.total_points ?? null,
    earned_points: active.total_points != null ? 0 : null,
    by_section: bySection,
    created_at: active.created_at,
    completed_at: nowIso,
    expires_at: active.expires_at,
    time_limit_minutes: active.time_limit_minutes,
    elapsed_seconds: elapsedSeconds,
    timed_out: false,
    total_count: active.total_count,
    answered_count: 0,
    correct_count: 0,
    accuracy: 0,
    by_question_type: [],
    by_difficulty: [],
    by_source_priority: [],
    by_concept: [],
    items: active.items.map((it) => ({
      problem_id: it.problem_id,
      order_index: it.order_index,
      question_type: it.question_type,
      question: it.question,
      options: it.options,
      difficulty_layer: it.difficulty_layer,
      source_priority: it.source_priority,
      source_label: it.source_label ?? null,
      knowledge_points: it.knowledge_points,
      section_id: it.section_id ?? null,
      section_title: it.section_title ?? null,
      max_points: it.max_points ?? 1,
      earned_points: 0,
      is_score_overridden: false,
      needs_manual_grading: false,
      user_answer: null,
      is_correct: null,
      answered_at: null,
      correct_answer: null,
      explanation: null,
    })),
    warnings: [],
  };

  saveGuestExamReport(courseId, report);
  clearGuestActiveExam(courseId);
  return report;
}

export function overrideGuestExamScores(
  courseId: string,
  roundId: string,
  overrides: { problem_id: string; earned_points: number }[],
): ExamReport | null {
  const reports = readGuestExamReports(courseId);
  const idx = reports.findIndex((r) => r.id === roundId);
  if (idx < 0) return null;

  const target = reports[idx];
  const overrideMap = new Map<string, number>();
  for (const entry of overrides) {
    overrideMap.set(entry.problem_id, entry.earned_points);
  }

  let totalEarned = 0;
  const sectionEarnedById = new Map<string, number>();
  const sectionEarnedByTitle = new Map<string, number>();

  const nextItems = target.items.map((item) => {
    const maxPts = item.max_points ?? 1;
    let earned = item.earned_points ?? 0;
    let isOverridden = Boolean(item.is_score_overridden);
    let needsManual = Boolean(item.needs_manual_grading);

    if (overrideMap.has(item.problem_id)) {
      const rawVal = overrideMap.get(item.problem_id)!;
      const clamped = Math.max(0, Math.min(maxPts, Math.round(rawVal * 100) / 100));
      earned = clamped;
      isOverridden = true;
      needsManual = false;
    }

    totalEarned = Math.round((totalEarned + earned) * 100) / 100;
    if (item.section_id) {
      sectionEarnedById.set(
        item.section_id,
        Math.round(((sectionEarnedById.get(item.section_id) ?? 0) + earned) * 100) / 100,
      );
    } else if (item.section_title) {
      sectionEarnedByTitle.set(
        item.section_title,
        Math.round(((sectionEarnedByTitle.get(item.section_title) ?? 0) + earned) * 100) / 100,
      );
    }

    return {
      ...item,
      earned_points: earned,
      is_score_overridden: isOverridden,
      needs_manual_grading: needsManual,
    };
  });

  const nextBySection = (target.by_section ?? []).map((sec) => {
    const nextEarned = sectionEarnedById.has(sec.section_id)
      ? sectionEarnedById.get(sec.section_id)!
      : (sectionEarnedByTitle.get(sec.title) ?? sec.earned_points);
    return {
      ...sec,
      earned_points: nextEarned,
    };
  });

  const updated: ExamReport = {
    ...target,
    earned_points: target.total_points != null ? totalEarned : target.earned_points,
    by_section: nextBySection,
    items: nextItems,
  };

  const nextReports = [...reports];
  nextReports[idx] = updated;
  writeGuestExamReports(courseId, nextReports);
  return updated;
}

export function clearGuestCourseData(courseId: string): void {
  const storage = getStorage();
  if (!storage || !courseId) return;
  try {
    storage.removeItem(practiceKey(courseId));
    storage.removeItem(activeExamKey(courseId));
    storage.removeItem(examHistoryKey(courseId));
  } catch {
    // ignore
  }
}


// ── 4. v0.47.0 访客模考保护本地覆盖与上次收藏专题集记忆 ──

const PAPER_SHIELD_KEY = `${STORAGE_PREFIX}:paper-shield-overrides`;
const LAST_COLLECT_SET_KEY = "opentutor:ui:v1:last-collect-set-id";

export interface GuestPaperShieldOverrideEntry {
  override: "lock" | "unlock";
  updated_at: string;
}

export function getGuestPaperShieldOverrides(): Record<string, GuestPaperShieldOverrideEntry> {
  const data = safeReadJson<unknown>(PAPER_SHIELD_KEY, null);
  if (!data || typeof data !== "object" || Array.isArray(data)) return {};
  return data as Record<string, GuestPaperShieldOverrideEntry>;
}

export function setGuestPaperShieldOverride(
  paperId: string,
  override: "lock" | "unlock" | null,
): Record<string, GuestPaperShieldOverrideEntry> {
  const next = { ...getGuestPaperShieldOverrides() };
  if (override === null) {
    delete next[paperId];
  } else {
    next[paperId] = { override, updated_at: new Date().toISOString() };
  }
  safeWriteJson(PAPER_SHIELD_KEY, next);
  return next;
}

/**
 * 汇总当前上下文相关套卷 ID 的访客模考保护透传参数（仅传当前集合相关 ID 防 URL 过长）。
 * 遵循与后端 resolve_effective_paper_shield 相同的时间戳优先规则：
 * - 若有手动覆盖且晚于（或等于）本地最近交卷时间 → 按手动覆盖；
 * - 否则若有本地已交卷记录 → 自动加入 unlocked_paper_ids。
 */
export function getGuestShieldQueryParams(
  scopeKey: string,
  relevantPaperIds: string[],
): { unlockedPaperIds: string[]; lockedPaperIds: string[] } {
  const relSet = new Set(relevantPaperIds.filter(Boolean));
  if (relSet.size === 0) return { unlockedPaperIds: [], lockedPaperIds: [] };

  const overrides = getGuestPaperShieldOverrides();
  const completedAtByPaper: Record<string, string> = {};
  for (const h of listGuestExamHistory(scopeKey)) {
    const pid = (h as unknown as { paper_id?: string | null; section_id?: string | null }).paper_id
      || (h as unknown as { section_id?: string | null }).section_id;
    const ts = h.completed_at || h.created_at;
    if (pid && relSet.has(pid) && ts && h.status === "completed" && h.answered_count > 0) {
      if (!completedAtByPaper[pid] || ts > completedAtByPaper[pid]) {
        completedAtByPaper[pid] = ts;
      }
    }
  }

  const unlockedPaperIds: string[] = [];
  const lockedPaperIds: string[] = [];
  for (const pid of relSet) {
    const ov = overrides[pid];
    const doneAt = completedAtByPaper[pid];
    if (ov && (!doneAt || ov.updated_at >= doneAt)) {
      if (ov.override === "lock") lockedPaperIds.push(pid);
      else unlockedPaperIds.push(pid);
    } else if (doneAt) {
      unlockedPaperIds.push(pid);
    }
  }
  return { unlockedPaperIds, lockedPaperIds };
}

export function getLastCollectSetId(): string | null {
  const storage = getStorage();
  if (!storage) return null;
  try {
    return storage.getItem(LAST_COLLECT_SET_KEY) || null;
  } catch {
    return null;
  }
}

export function setLastCollectSetId(setId: string | null): void {
  const storage = getStorage();
  if (!storage) return;
  try {
    if (setId) storage.setItem(LAST_COLLECT_SET_KEY, setId);
    else storage.removeItem(LAST_COLLECT_SET_KEY);
  } catch {
    // ignore storage quota errors
  }
}
