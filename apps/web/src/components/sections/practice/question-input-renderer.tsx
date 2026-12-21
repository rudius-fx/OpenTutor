"use client";

import type { ChangeEvent, ReactNode } from "react";
import { Button } from "@/components/ui/button";
import { MarkdownRenderer } from "@/components/shared/markdown-renderer";
import { useT } from "@/lib/i18n-context";
import { getQuestionTypeConfig, resolveQuestionOptions } from "@/lib/question-types";
import { QuizOptions } from "./quiz-options";

export interface QuestionInputRendererProps {
  questionType: string;
  options: Record<string, string> | null | undefined;
  singleValue: string | null;
  multiValue: string[];
  textValue: string;
  result: { correct_answer?: string | null; is_correct: boolean } | null;
  submitting: boolean;
  locked: boolean;
  onSingleSubmit: (answer: string) => void;
  onMultiToggle: (key: string) => void;
  onMultiSubmit: (answer: string) => void;
  onTextChange: (value: string) => void;
  onTextSubmit: (answer: string) => void;
  /** 可选覆盖：输入框 placeholder（默认按题型使用 quiz.*.placeholder） */
  textPlaceholder?: string;
  /** 可选覆盖：提交按钮文案（默认按题型区分 quiz.coding.submit / quiz.text.submit） */
  submitLabel?: string;
  /** 可选覆盖：提交中文案（默认按题型区分 quiz.coding.submitting... / quiz.text.submitting...） */
  submittingLabel?: string;
  /** 多选题顶部是否展示提示语 */
  showMultiSelectHint?: boolean;
  /** free_response 自定义渲染槽（例如 quiz-view 的参考答案展开框） */
  renderFreeResponse?: () => ReactNode;
  /** 无选项/未知题型的降级模式：quiz-view 显示不支持提示，题库练习器降级为多行输入 */
  fallbackMode?: "unsupported_hint" | "multiline";
  /** 考场模式下隐藏单题提交按钮并禁用单行输入框 Enter 提交，点选/输入即暂存草稿 */
  hideSubmitButton?: boolean;
}

export function QuestionInputRenderer({
  questionType,
  options,
  singleValue,
  multiValue,
  textValue,
  result,
  submitting,
  locked,
  onSingleSubmit,
  onMultiToggle,
  onMultiSubmit,
  onTextChange,
  onTextSubmit,
  textPlaceholder,
  submitLabel,
  submittingLabel,
  showMultiSelectHint = false,
  renderFreeResponse,
  fallbackMode = "unsupported_hint",
  hideSubmitButton = false,
}: QuestionInputRendererProps) {
  const t = useT();
  const cfg = getQuestionTypeConfig(questionType);
  const resolved = resolveQuestionOptions(questionType, options, t);
  const disabled = locked || Boolean(result) || submitting;

  const isCode = cfg.inputKind === "code";
  const isSingleLine = cfg.inputKind === "single_line";
  const effectiveSubmitText = submitting
    ? (submittingLabel ?? `${t(isCode ? "quiz.coding.submitting" : "quiz.text.submitting")}...`)
    : (submitLabel ?? t(isCode ? "quiz.coding.submit" : "quiz.text.submit"));

  const renderTextAreaBlock = (singleLine: boolean, referenceOptions?: typeof resolved) => {
    const placeholder =
      textPlaceholder ??
      t(
        isCode
          ? "quiz.coding.placeholder"
          : singleLine
            ? "quiz.fillBlank.placeholder"
            : "quiz.text.placeholder",
      );
    const ariaLabel = t(
      isCode
        ? "quiz.coding.ariaLabel"
        : singleLine
          ? "quiz.fillBlank.ariaLabel"
          : "quiz.text.ariaLabel",
    );
    const commonProps = {
      placeholder,
      value: textValue,
      onChange: (event: ChangeEvent<HTMLInputElement | HTMLTextAreaElement>) =>
        onTextChange(event.target.value),
      disabled,
      "aria-label": ariaLabel,
      "aria-describedby": "quiz-question-text",
      className: `w-full rounded-lg border border-border bg-muted/30 text-sm p-3 focus:outline-none focus:ring-2 focus:ring-ring disabled:opacity-50 ${
        isCode ? "font-mono min-h-[140px] resize-y" : singleLine ? "" : "min-h-[100px] resize-y"
      }`,
    };

    const trimmed = textValue.trim();

    return (
      <div className="space-y-2">
        {referenceOptions && (
          <div className="rounded-xl border border-border/70 bg-muted/20 p-3 space-y-1.5 text-xs">
            {referenceOptions.optionKeys.map((k) => (
              <div key={k} className="flex gap-2">
                <span className="font-semibold text-foreground shrink-0">{k}.</span>
                <MarkdownRenderer
                  content={referenceOptions.options[k]}
                  inline
                  className="text-muted-foreground min-w-0 flex-1"
                />
              </div>
            ))}
          </div>
        )}
        {singleLine ? (
          <input
            type="text"
            {...commonProps}
            onKeyDown={(e) => {
              if (!hideSubmitButton && e.key === "Enter" && !disabled && trimmed.length > 0) {
                e.preventDefault();
                onTextSubmit(trimmed);
              }
            }}
          />
        ) : (
          <textarea {...commonProps} spellCheck={!isCode} />
        )}
        {!hideSubmitButton && !result && !locked && (
          <Button
            type="button"
            size="sm"
            className="max-sm:min-h-[44px] max-sm:min-w-[44px]"
            disabled={submitting || trimmed.length === 0}
            onClick={() => onTextSubmit(trimmed)}
          >
            {effectiveSubmitText}
          </Button>
        )}
      </div>
    );
  };

  if (cfg.inputKind === "free_response") {
    if (renderFreeResponse) return <>{renderFreeResponse()}</>;
    return fallbackMode === "multiline" ? (
      renderTextAreaBlock(false)
    ) : (
      <div className="rounded-lg border border-border/60 bg-muted/30 p-3 text-xs text-muted-foreground">
        {t("quiz.unsupportedTypeHint")}
      </div>
    );
  }

  if (cfg.inputKind === "single_line" || cfg.inputKind === "multiline" || cfg.inputKind === "code") {
    // 兼容历史 matching / ordering 题归并到 fill_blank 后仍保留参考配对项与多行输入
    if (resolved && resolved.optionKeys.length > 0) {
      return renderTextAreaBlock(false, resolved);
    }
    return renderTextAreaBlock(isSingleLine);
  }

  if (cfg.inputKind === "matching_text") {
    return renderTextAreaBlock(false, resolved);
  }

  if (cfg.inputKind === "multi_choice" && resolved) {
    return (
      <div className="space-y-3">
        {showMultiSelectHint && (
          <p className="text-xs text-muted-foreground">{t("quiz.multiSelectHint")}</p>
        )}
        <QuizOptions
          optionKeys={resolved.optionKeys}
          options={resolved.options}
          selectedOption={null}
          multiple
          selectedOptions={multiValue}
          disabled={locked}
          result={result}
          submitting={submitting}
          onOptionClick={(key) => {
            if (disabled) return;
            onMultiToggle(key);
          }}
        />
        {!hideSubmitButton && !result && !locked && (
          <Button
            type="button"
            size="sm"
            className="max-sm:min-h-[44px] max-sm:min-w-[44px]"
            disabled={submitting || multiValue.length === 0}
            onClick={() =>
              onMultiSubmit(resolved.optionKeys.filter((k) => multiValue.includes(k)).join(","))
            }
          >
            {effectiveSubmitText}
          </Button>
        )}
      </div>
    );
  }

  if (cfg.inputKind === "single_choice" && resolved) {
    return (
      <QuizOptions
        optionKeys={resolved.optionKeys}
        options={resolved.options}
        selectedOption={singleValue}
        disabled={locked}
        result={result}
        submitting={submitting}
        onOptionClick={onSingleSubmit}
      />
    );
  }

  return fallbackMode === "multiline" ? (
    renderTextAreaBlock(false)
  ) : (
    <div className="rounded-lg border border-border/60 bg-muted/30 p-3 text-xs text-muted-foreground">
      {t("quiz.unsupportedTypeHint")}
    </div>
  );
}
