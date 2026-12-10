import { defineConfig, globalIgnores } from "eslint/config";
import nextVitals from "eslint-config-next/core-web-vitals";
import nextTs from "eslint-config-next/typescript";

/**
 * 架构守卫（参考 Junction ESLint 边界规则）：
 * 1. lib/api 保持纯传输层，不得依赖 UI（sonner / components）、hooks 或 store；
 * 2. store 层不得反向依赖 UI（sonner / components）或 hooks；
 * 3. blocks/ 与 sections/ 组件必须通过 useT() 获取响应式文案，禁止导入静态 t()。
 */
const apiDynamicImportGuards = [
  {
    selector: "ImportExpression[source.value=/^sonner(?:\\/|$)/]",
    message: "lib/api 不得动态导入 sonner，请通过 setApiErrorNotifier 回调解耦",
  },
  {
    selector: "ImportExpression[source.value=/^@\\/(?:components|hooks|store)(?:\\/|$)/]",
    message: "lib/api 不得反向依赖 components / hooks / store",
  },
];

const storeDynamicImportGuards = [
  {
    selector: "ImportExpression[source.value=/^sonner(?:\\/|$)/]",
    message: "store 不得动态导入 sonner，请通过 @/lib/ui-events 事件总线解耦",
  },
  {
    selector: "ImportExpression[source.value=/^@\\/(?:components|hooks)(?:\\/|$)/]",
    message: "store 不得反向依赖 components 或 hooks，请将共享逻辑下沉至 @/lib",
  },
];

const blockSystemDynamicImportGuards = [
  {
    selector: "ImportExpression[source.value=/^@\\/components(?:\\/|$)/]",
    message: "lib/block-system 保持纯元数据与逻辑，不得反向导入 components（组件懒加载放 components/blocks/block-components.ts）",
  },
];

const eslintConfig = defineConfig([
  ...nextVitals,
  ...nextTs,
  // Override default ignores of eslint-config-next.
  globalIgnores([
    // Default ignores of eslint-config-next:
    ".next/**",
    "out/**",
    "build/**",
    "next-env.d.ts",
    // OpenAPI 自动生成的类型声明文件（由 tsc 校验，无需 lint）
    "src/lib/api/schema.d.ts",
  ]),
  {
    files: ["**/*.{js,jsx,ts,tsx}"],
    rules: {
      "@typescript-eslint/no-unused-vars": "error",
      "jsx-a11y/alt-text": "error",
      "jsx-a11y/role-has-required-aria-props": "error",
    },
  },
  {
    name: "opentutor/api-layer-boundary",
    files: ["src/lib/api/**/*.{ts,tsx}"],
    ignores: ["**/*.test.*", "**/*.spec.*"],
    rules: {
      "no-restricted-imports": [
        "error",
        {
          paths: [
            {
              name: "sonner",
              message: "lib/api 不得导入 sonner，请通过 setApiErrorNotifier 回调解耦",
            },
          ],
          patterns: [
            {
              group: ["@/components", "@/components/**", "@/hooks", "@/hooks/**", "@/store", "@/store/**"],
              message: "lib/api 不得反向依赖 components / hooks / store",
            },
          ],
        },
      ],
      "no-restricted-syntax": ["error", ...apiDynamicImportGuards],
    },
  },
  {
    name: "opentutor/store-layer-boundary",
    files: ["src/store/**/*.{ts,tsx}"],
    ignores: ["**/*.test.*", "**/*.spec.*"],
    rules: {
      "no-restricted-imports": [
        "error",
        {
          paths: [
            {
              name: "sonner",
              message: "store 不得导入 sonner，请通过 @/lib/ui-events 事件总线解耦",
            },
          ],
          patterns: [
            {
              group: ["@/components", "@/components/**", "@/hooks", "@/hooks/**"],
              message: "store 不得反向依赖 components 或 hooks，请将共享逻辑下沉至 @/lib",
            },
          ],
        },
      ],
      "no-restricted-syntax": ["error", ...storeDynamicImportGuards],
    },
  },
  {
    name: "opentutor/block-system-boundary",
    files: ["src/lib/block-system/**/*.{ts,tsx}"],
    ignores: ["**/*.test.*", "**/*.spec.*"],
    rules: {
      "no-restricted-imports": [
        "error",
        {
          patterns: [
            {
              group: ["@/components", "@/components/**"],
              message: "lib/block-system 保持纯元数据与逻辑，不得反向导入 components（组件懒加载放 components/blocks/block-components.ts）",
            },
          ],
        },
      ],
      "no-restricted-syntax": ["error", ...blockSystemDynamicImportGuards],
    },
  },
  {
    name: "opentutor/reactive-i18n-in-ui",
    files: ["src/components/blocks/**/*.{ts,tsx}", "src/components/sections/**/*.{ts,tsx}"],
    ignores: ["**/*.test.*", "**/*.spec.*"],
    rules: {
      "no-restricted-imports": [
        "error",
        {
          paths: [
            {
              name: "@/lib/i18n",
              importNames: ["t"],
              message: "UI 组件请使用 useT() 获取响应式翻译，禁止导入静态 t()",
            },
          ],
        },
      ],
    },
  },
]);

export default eslintConfig;
