import { describe, expect, it } from "vitest";
import {
  getQuestionTypeConfig,
  getQuestionTypeLabel,
  normalizeQuestionType,
  PRACTICE_QUESTION_TYPE_ORDER,
  resolveQuestionOptions,
} from "./question-types";

const t = (key: string) => key;

describe("question-types registry", () => {
  it("normalizes canonical names and legacy aliases", () => {
    expect(normalizeQuestionType("true_false")).toBe("tf");
    expect(normalizeQuestionType("TRUE_FALSE")).toBe("tf");
    expect(normalizeQuestionType("code_external")).toBe("coding");
    expect(normalizeQuestionType("calc")).toBe("short_answer");
    expect(normalizeQuestionType("CALC")).toBe("short_answer");
    expect(normalizeQuestionType("calculation")).toBe("short_answer");
    expect(normalizeQuestionType("free_response")).toBe("short_answer");
    expect(normalizeQuestionType("matching")).toBe("fill_blank");
    expect(normalizeQuestionType("ordering")).toBe("fill_blank");
    expect(normalizeQuestionType("mc")).toBe("mc");
    expect(normalizeQuestionType("")).toBe("unknown");
    expect(normalizeQuestionType("custom_type")).toBe("custom_type");
  });

  it("returns localized labels and guest practice eligibility", () => {
    expect(getQuestionTypeLabel("code_external", t)).toBe("questionType.coding");
    expect(getQuestionTypeLabel("calc", t)).toBe("questionType.short_answer");
    expect(getQuestionTypeLabel("free_response", t)).toBe("questionType.short_answer");
    expect(getQuestionTypeLabel("matching", t)).toBe("questionType.fill_blank");
    expect(getQuestionTypeLabel("true_false", t)).toBe("questionType.tf");
    expect(getQuestionTypeLabel(null, t)).toBe("questionType.unknown");

    expect(getQuestionTypeConfig("mc").guestPracticeAllowed).toBe(true);
    expect(getQuestionTypeConfig("calculation").guestPracticeAllowed).toBe(true);
    expect(getQuestionTypeConfig("calculation").inputKind).toBe("multiline");
    expect(getQuestionTypeConfig("free_response").guestPracticeAllowed).toBe(true);
    expect(getQuestionTypeConfig("free_response").inputKind).toBe("multiline");
    expect(getQuestionTypeConfig("coding").guestPracticeAllowed).toBe(false);
    expect(getQuestionTypeConfig("code_external").guestPracticeAllowed).toBe(false);
    expect(PRACTICE_QUESTION_TYPE_ORDER).toEqual([
      "mc",
      "select_all",
      "tf",
      "fill_blank",
      "short_answer",
      "coding",
    ]);
  });

  it("resolves tf fallback options with True before False and sorts standard options", () => {
    const tfFallback = resolveQuestionOptions("true_false", null, t);
    expect(tfFallback).toEqual({
      optionKeys: ["True", "False"],
      options: { True: "quiz.trueOption", False: "quiz.falseOption" },
    });

    const tfReversed = resolveQuestionOptions("tf", { False: "错", True: "对" }, t);
    expect(tfReversed?.optionKeys).toEqual(["True", "False"]);

    const mcSorted = resolveQuestionOptions("mc", { B: "Two", A: "One" }, t);
    expect(mcSorted?.optionKeys).toEqual(["A", "B"]);

    expect(resolveQuestionOptions("mc", {}, t)).toBeNull();
  });
});
