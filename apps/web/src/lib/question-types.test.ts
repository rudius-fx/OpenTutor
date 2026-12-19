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
    expect(normalizeQuestionType("calc")).toBe("calculation");
    expect(normalizeQuestionType("CALC")).toBe("calculation");
    expect(normalizeQuestionType("mc")).toBe("mc");
    expect(normalizeQuestionType("")).toBe("unknown");
    expect(normalizeQuestionType("custom_type")).toBe("custom_type");
  });

  it("returns localized labels and guest practice eligibility", () => {
    expect(getQuestionTypeLabel("code_external", t)).toBe("questionType.coding");
    expect(getQuestionTypeLabel("calc", t)).toBe("questionType.calculation");
    expect(getQuestionTypeLabel("true_false", t)).toBe("questionType.tf");
    expect(getQuestionTypeLabel(null, t)).toBe("questionType.unknown");

    expect(getQuestionTypeConfig("mc").guestPracticeAllowed).toBe(true);
    expect(getQuestionTypeConfig("calculation").guestPracticeAllowed).toBe(false);
    expect(getQuestionTypeConfig("calculation").inputKind).toBe("multiline");
    expect(getQuestionTypeConfig("coding").guestPracticeAllowed).toBe(false);
    expect(getQuestionTypeConfig("code_external").guestPracticeAllowed).toBe(false);
    expect(getQuestionTypeConfig("free_response").guestPracticeAllowed).toBe(false);
    expect(PRACTICE_QUESTION_TYPE_ORDER).not.toContain("free_response");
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
