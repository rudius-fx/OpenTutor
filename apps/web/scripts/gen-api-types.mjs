#!/usr/bin/env node
/**
 * 离线导出 FastAPI OpenAPI 规范并生成前端 TypeScript 类型文件 `src/lib/api/schema.d.ts`。
 *
 * 兼容 Windows 与 Linux/macOS：自动探测 apps/api/.venv 内的 Python 解释器。
 */

import { execFileSync } from "node:child_process";
import { existsSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const scriptDir = fileURLToPath(new URL(".", import.meta.url));
const webDir = resolve(scriptDir, "..");
const repoRoot = resolve(webDir, "..", "..");
const exportScript = join(repoRoot, "scripts", "export_openapi.py");
const outputFile = join(webDir, "src", "lib", "api", "schema.d.ts");

function resolvePythonBin() {
  const candidates = [
    join(repoRoot, "apps", "api", ".venv", "Scripts", "python.exe"),
    join(repoRoot, "apps", "api", ".venv", "bin", "python"),
    "python",
    "python3",
  ];
  for (const candidate of candidates) {
    if (candidate === "python" || candidate === "python3" || existsSync(candidate)) {
      return candidate;
    }
  }
  return "python";
}

function resolveOpenapiTsBin() {
  const binName = process.platform === "win32" ? "openapi-typescript.cmd" : "openapi-typescript";
  const localBin = join(webDir, "node_modules", ".bin", binName);
  if (!existsSync(localBin)) {
    throw new Error(
      `未找到 ${localBin}，请先在 apps/web 中安装开发依赖：npm install -D openapi-typescript`,
    );
  }
  return localBin;
}

const tempDir = mkdtempSync(join(tmpdir(), "opentutor-openapi-"));
const tempSpec = join(tempDir, "openapi.json");

try {
  const pythonBin = resolvePythonBin();
  execFileSync(pythonBin, [exportScript, "--output", tempSpec], {
    cwd: repoRoot,
    stdio: ["ignore", "inherit", "inherit"],
  });

  const cliBin = resolveOpenapiTsBin();
  const isWinCmd = process.platform === "win32" && cliBin.endsWith(".cmd");
  if (isWinCmd) {
    execFileSync("cmd.exe", ["/c", cliBin, tempSpec, "-o", outputFile], {
      cwd: webDir,
      stdio: ["ignore", "inherit", "inherit"],
    });
  } else {
    execFileSync(cliBin, [tempSpec, "-o", outputFile], {
      cwd: webDir,
      stdio: ["ignore", "inherit", "inherit"],
    });
  }

  const header = [
    "/**",
    " * 此文件由 `npm run gen:api` 根据 FastAPI OpenAPI 规范自动生成，禁止手动修改。",
    " * 如后端接口 Schema 变更，请在 apps/web 下重新执行 `npm run gen:api`。",
    " */",
    "",
  ].join("\n");
  const generated = readFileSync(outputFile, "utf8");
  writeFileSync(outputFile, header + generated, "utf8");
  console.log(`Generated OpenAPI types: ${outputFile}`);
} finally {
  rmSync(tempDir, { recursive: true, force: true });
}
