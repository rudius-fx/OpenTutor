#!/usr/bin/env node
/**
 * Verify the web app's translation coverage.
 *
 * Reports keys that the code references but the bundles lack (the failure that
 * shipped "reviewBlock.*" as raw identifiers), keys that exist in one locale but
 * not the other, and empty translations. Exit code 1 when something is missing.
 *
 * Usage: node scripts/check-i18n.mjs   (from apps/web)
 */
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const here = path.dirname(fileURLToPath(import.meta.url));
const SRC = path.resolve(here, "../src");

const en = JSON.parse(fs.readFileSync(path.join(SRC, "locales/en.json"), "utf8"));
const zh = JSON.parse(fs.readFileSync(path.join(SRC, "locales/zh.json"), "utf8"));

const files = [];
(function walk(dir) {
  for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
    const full = path.join(dir, entry.name);
    if (entry.isDirectory()) walk(full);
    else if (/\.(ts|tsx)$/.test(entry.name) && !/\.test\./.test(entry.name)) files.push(full);
  }
})(SRC);

const used = new Set();
const call = /\b(?:t|translate|tf)\("([a-zA-Z0-9_.]+)"/g;
for (const file of files) {
  const text = fs.readFileSync(file, "utf8");
  let match;
  while ((match = call.exec(text))) used.add(match[1]);
}

const missingEn = [...used].filter((key) => !(key in en)).sort();
const missingZh = [...used].filter((key) => !(key in zh)).sort();
const onlyEn = Object.keys(en).filter((key) => !(key in zh)).sort();
const onlyZh = Object.keys(zh).filter((key) => !(key in en)).sort();
const emptyZh = Object.entries(zh)
  .filter(([, value]) => typeof value === "string" && !value.trim())
  .map(([key]) => key)
  .sort();

const report = (label, list) => {
  if (list.length === 0) return false;
  console.error(`${label} (${list.length}):`);
  for (const key of list.slice(0, 40)) console.error(`  ${key}`);
  return true;
};

console.log(`keys referenced in code: ${used.size}`);
console.log(`en: ${Object.keys(en).length}  zh: ${Object.keys(zh).length}`);

const failed = [
  report("missing in en.json", missingEn),
  report("missing in zh.json", missingZh),
  report("only in en.json", onlyEn),
  report("only in zh.json", onlyZh),
  report("empty zh translations", emptyZh),
].some(Boolean);

if (failed) {
  console.error("\nTranslation coverage check failed.");
  process.exit(1);
}
console.log("translation coverage ok");
