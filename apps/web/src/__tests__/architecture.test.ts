// @vitest-environment node
import { ESLint } from "eslint";
import { beforeAll, describe, expect, it } from "vitest";

/**
 * 前端架构守卫自动化自测（加载真实 eslint.config.mjs）。
 *
 * 通过 ESLint Node API 的 lintText 在内存中验证：
 * 1. 违规写法（含静态 import 与动态 import()）必然被对应规则拦下；
 * 2. 合规写法必然放行，防止规则误杀或静默失效。
 */
const eslint = new ESLint({ cwd: process.cwd() });

async function lintAt(filePath: string, code: string) {
  const results = await eslint.lintText(code, { filePath });
  return results[0]?.messages ?? [];
}

describe("架构守卫：ESLint 分层与响应式 i18n 边界", () => {
  beforeAll(async () => {
    // 预热 ESLint Flat Config + TypeScript 解析器，避免首个用例撞上默认超时
    await lintAt("src/lib/api/probe.ts", "export const ok = 1;\n");
  }, 15_000);

  describe("opentutor/api-layer-boundary", () => {
    it("拦截 lib/api 静态导入 sonner 与反向依赖 components/hooks/store", async () => {
      const messages = await lintAt(
        "src/lib/api/probe.ts",
        [
          'import { toast } from "sonner";',
          'import { useChatStore } from "@/store/chat";',
          "export const used = [toast, useChatStore];",
        ].join("\n"),
      );

      const restricted = messages.filter((m) => m.ruleId === "no-restricted-imports");
      expect(restricted).toHaveLength(2);
    });

    it("拦截 lib/api 动态 import() sonner 与 store", async () => {
      const messages = await lintAt(
        "src/lib/api/probe.ts",
        [
          "export async function bad() {",
          '  await import("sonner");',
          '  await import("@/store/chat");',
          "}",
        ].join("\n"),
      );

      const syntaxErrors = messages.filter((m) => m.ruleId === "no-restricted-syntax");
      expect(syntaxErrors).toHaveLength(2);
    });

    it("放行 lib/api 正常导入同层 fetch 工具", async () => {
      const messages = await lintAt(
        "src/lib/api/probe.ts",
        'import { API_BASE } from "./fetch";\nexport const base = API_BASE;\n',
      );
      expect(messages.filter((m) => m.ruleId?.startsWith("no-restricted-"))).toEqual([]);
    });
  });

  describe("opentutor/store-layer-boundary", () => {
    it("拦截 store 静态导入 hooks / components / sonner", async () => {
      const messages = await lintAt(
        "src/store/probe.ts",
        [
          'import { toast } from "sonner";',
          'import { recordBlockEvent } from "@/hooks/use-block-engagement";',
          'import { showAdaptationToast } from "@/components/shared/adaptation-toast";',
          "export const used = [toast, recordBlockEvent, showAdaptationToast];",
        ].join("\n"),
      );

      const restricted = messages.filter((m) => m.ruleId === "no-restricted-imports");
      expect(restricted).toHaveLength(3);
    });

    it("拦截 store 动态 import() sonner 与 components", async () => {
      const messages = await lintAt(
        "src/store/probe.ts",
        [
          "export async function bad() {",
          '  await import("sonner");',
          '  await import("@/components/shared/adaptation-toast");',
          "}",
        ].join("\n"),
      );

      const syntaxErrors = messages.filter((m) => m.ruleId === "no-restricted-syntax");
      expect(syntaxErrors).toHaveLength(2);
    });

    it("放行 store 通过 @/lib/ui-events 与 @/lib/block-system 解耦导入", async () => {
      const messages = await lintAt(
        "src/store/probe.ts",
        [
          'import { emitWarningToast } from "@/lib/ui-events";',
          'import { recordBlockEvent } from "@/lib/block-system/engagement";',
          "export const used = [emitWarningToast, recordBlockEvent];",
        ].join("\n"),
      );

      expect(messages.filter((m) => m.ruleId?.startsWith("no-restricted-"))).toEqual([]);
    });
  });

  describe("opentutor/block-system-boundary", () => {
    it("拦截 lib/block-system 静态或动态导入 components", async () => {
      const messages = await lintAt(
        "src/lib/block-system/probe.ts",
        [
          'import { BlockWrapper } from "@/components/blocks/block-wrapper";',
          "export async function load() {",
          '  const mod = await import("@/components/blocks/blocks/quiz-block");',
          "  return [BlockWrapper, mod];",
          "}",
        ].join("\n"),
      );

      expect(messages.filter((m) => m.ruleId === "no-restricted-imports")).toHaveLength(1);
      expect(messages.filter((m) => m.ruleId === "no-restricted-syntax")).toHaveLength(1);
    });

    it("放行 lib/block-system 内部纯元数据导入", async () => {
      const messages = await lintAt(
        "src/lib/block-system/probe.ts",
        'import type { BlockType } from "./types";\nexport const sample: BlockType = "quiz";\n',
      );
      expect(messages.filter((m) => m.ruleId?.startsWith("no-restricted-"))).toEqual([]);
    });
  });

  describe("opentutor/reactive-i18n-in-ui", () => {
    it("拦截 blocks/ 与 sections/ 导入静态 t()", async () => {
      for (const path of [
        "src/components/blocks/probe.tsx",
        "src/components/sections/practice/probe.tsx",
      ]) {
        const messages = await lintAt(
          path,
          'import { t as translate } from "@/lib/i18n";\nexport const label = translate("common.ok");\n',
        );
        const restricted = messages.filter((m) => m.ruleId === "no-restricted-imports");
        expect(restricted).toHaveLength(1);
        expect(restricted[0]?.message).toContain("useT()");
      }
    });

    it("放行组件使用 useT() 及导入非 t 工具", async () => {
      const messages = await lintAt(
        "src/components/blocks/probe.tsx",
        [
          'import { useT } from "@/lib/i18n-context";',
          'import { type Locale } from "@/lib/i18n";',
          "export function Probe({ locale }: { locale: Locale }) {",
          "  const t = useT();",
          '  return `${locale}:${t("common.ok")}`;',
          "}",
        ].join("\n"),
      );

      expect(messages.filter((m) => m.ruleId === "no-restricted-imports")).toEqual([]);
    });
  });
});
