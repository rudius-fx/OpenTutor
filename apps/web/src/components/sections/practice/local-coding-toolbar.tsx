"use client";

import { useState } from "react";
import { Copy, Terminal } from "lucide-react";
import { toast } from "sonner";
import { getProblemCode, type ExecutionEvidencePayload } from "@/lib/api";
import { useT } from "@/lib/i18n-context";
import { Button } from "@/components/ui/button";

export interface LocalCodingToolbarProps {
  problemId: string;
  initialCode?: string | null;
  answerText: string;
  locked: boolean;
  submitting: boolean;
  onSubmitWithEvidence: (
    answer: string,
    evidence: ExecutionEvidencePayload,
  ) => Promise<boolean | void> | void;
}

export function LocalCodingToolbar({
  problemId,
  initialCode = null,
  answerText,
  locked,
  submitting,
  onSubmitWithEvidence,
}: LocalCodingToolbarProps) {
  const t = useT();
  const [codesById, setCodesById] = useState<Record<string, string>>({});
  const [loadingCodeId, setLoadingCodeId] = useState<string | null>(null);
  const [pasteDraft, setPasteDraft] = useState<{
    problemId: string | null;
    open: boolean;
    passed: string;
    total: string;
    stdout: string;
  }>({ problemId: null, open: false, passed: "", total: "", stdout: "" });

  const problemCode = codesById[problemId] ?? initialCode ?? null;
  const currentPaste =
    pasteDraft.problemId === problemId
      ? pasteDraft
      : { problemId, open: false, passed: "", total: "", stdout: "" };

  const parsedPassed = Number.parseInt(currentPaste.passed, 10);
  const parsedTotal = Number.parseInt(currentPaste.total, 10);
  const isPasteEvidenceValid =
    Number.isInteger(parsedPassed) &&
    Number.isInteger(parsedTotal) &&
    parsedTotal >= 1 &&
    parsedPassed >= 0 &&
    parsedPassed <= parsedTotal;

  const handleCopyOrFetchCode = async () => {
    if (loadingCodeId) return;
    if (problemCode) {
      const cmd = `otp do ${problemCode}`;
      try {
        await navigator.clipboard?.writeText(cmd);
      } catch {
        // Clipboard API may be unavailable in non-HTTPS / test environments
      }
      toast.success(t("quiz.localCoding.copied").replace("{cmd}", cmd));
      return;
    }

    setLoadingCodeId(problemId);
    try {
      const res = await getProblemCode(problemId);
      setCodesById((prev) => ({ ...prev, [problemId]: res.code }));
      const cmd = `otp do ${res.code}`;
      try {
        await navigator.clipboard?.writeText(cmd);
      } catch {
        // Best-effort clipboard copy
      }
      toast.success(t("quiz.localCoding.copied").replace("{cmd}", cmd));
    } catch (error) {
      toast.error((error as Error).message || t("quiz.localCoding.codeFailed"));
    } finally {
      setLoadingCodeId(null);
    }
  };

  const handleSubmitEvidence = async () => {
    const cleanedAnswer = answerText.trim();
    if (!isPasteEvidenceValid || !cleanedAnswer || submitting || locked) return;
    const ok = await onSubmitWithEvidence(cleanedAnswer, {
      source: "web_paste",
      runner: "manual",
      passed: parsedPassed,
      total: parsedTotal,
      exit_code: parsedPassed === parsedTotal ? 0 : 1,
      stdout: currentPaste.stdout.trim() || undefined,
    });
    if (ok !== false) {
      setPasteDraft({ problemId, open: false, passed: "", total: "", stdout: "" });
    }
  };

  return (
    <div
      className="rounded-lg border border-border/70 bg-muted/20 px-3 py-2 space-y-2"
      data-testid="quiz-local-coding-bar"
    >
      <div className="flex flex-wrap items-center gap-2 text-xs">
        <span className="inline-flex items-center gap-1 font-medium text-foreground">
          <Terminal className="size-3.5 text-muted-foreground" />
          {t("quiz.localCoding.title")}
        </span>
        {problemCode ? (
          <code
            className="rounded bg-muted px-1.5 py-0.5 text-[11px] font-mono text-foreground"
            data-testid="quiz-problem-code-badge"
          >
            otp do {problemCode}
          </code>
        ) : null}
        <Button
          type="button"
          variant="outline"
          size="sm"
          className="h-6 px-2 text-[11px]"
          disabled={loadingCodeId === problemId || submitting}
          data-testid="quiz-copy-problem-code-btn"
          onClick={() => void handleCopyOrFetchCode()}
        >
          <Copy className="size-3 mr-1" />
          {loadingCodeId === problemId
            ? t("quiz.localCoding.fetchingCode")
            : problemCode
              ? t("quiz.localCoding.copyCmd")
              : t("quiz.localCoding.getCode")}
        </Button>
        {!locked ? (
          <Button
            type="button"
            variant="ghost"
            size="sm"
            className="h-6 px-2 text-[11px] ml-auto"
            data-testid="quiz-toggle-paste-evidence-btn"
            onClick={() =>
              setPasteDraft({ ...currentPaste, problemId, open: !currentPaste.open })
            }
          >
            {currentPaste.open
              ? t("quiz.localCoding.hidePaste")
              : t("quiz.localCoding.pasteResults")}
          </Button>
        ) : null}
      </div>

      {currentPaste.open && !locked ? (
        <div
          className="pt-2 border-t border-border/50 space-y-2"
          data-testid="quiz-paste-evidence-panel"
        >
          <p className="text-[11px] text-muted-foreground">{t("quiz.localCoding.pasteHint")}</p>
          <div className="flex flex-wrap items-center gap-2">
            <label className="flex items-center gap-1.5 text-xs">
              <span className="text-muted-foreground">{t("quiz.localCoding.passedLabel")}</span>
              <input
                type="number"
                min={0}
                value={currentPaste.passed}
                onChange={(e) =>
                  setPasteDraft({ ...currentPaste, problemId, passed: e.target.value })
                }
                placeholder="3"
                data-testid="quiz-evidence-passed-input"
                className="w-16 rounded-md border border-border bg-background px-2 py-1 text-xs"
              />
            </label>
            <label className="flex items-center gap-1.5 text-xs">
              <span className="text-muted-foreground">{t("quiz.localCoding.totalLabel")}</span>
              <input
                type="number"
                min={1}
                value={currentPaste.total}
                onChange={(e) =>
                  setPasteDraft({ ...currentPaste, problemId, total: e.target.value })
                }
                placeholder="3"
                data-testid="quiz-evidence-total-input"
                className="w-16 rounded-md border border-border bg-background px-2 py-1 text-xs"
              />
            </label>
          </div>
          <textarea
            rows={2}
            value={currentPaste.stdout}
            onChange={(e) =>
              setPasteDraft({ ...currentPaste, problemId, stdout: e.target.value })
            }
            placeholder={t("quiz.localCoding.stdoutPlaceholder")}
            data-testid="quiz-evidence-stdout-input"
            className="w-full rounded-md border border-border bg-background px-2 py-1.5 text-xs font-mono"
          />
          <div className="flex items-center justify-end">
            <Button
              type="button"
              size="sm"
              className="h-7 text-xs"
              disabled={submitting || !answerText.trim() || !isPasteEvidenceValid}
              data-testid="quiz-submit-with-evidence-btn"
              onClick={() => void handleSubmitEvidence()}
            >
              {t("quiz.localCoding.submitWithEvidence")}
            </Button>
          </div>
        </div>
      ) : null}
    </div>
  );
}
