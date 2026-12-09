"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const { _helpers } = require("./main.js");

test("normalizeBaseUrl strips trailing slash and validates scheme", () => {
  assert.equal(_helpers.normalizeBaseUrl("https://example.com///"), "https://example.com");
  assert.equal(_helpers.normalizeBaseUrl("http://127.0.0.1:8008/"), "http://127.0.0.1:8008");
  assert.equal(_helpers.normalizeBaseUrl("ftp://example.com"), "");
  assert.equal(_helpers.normalizeBaseUrl(""), "");
});

test("resolveCourseMapping matches longest folder prefix and ignores non-md", () => {
  const mappings = [
    { folder: "", courseId: "root-course" },
    { folder: "408", courseId: "c-408" },
    { folder: "408/OS", courseId: "c-os" },
  ];

  assert.equal(_helpers.resolveCourseMapping("408/OS/ch1.md", mappings).courseId, "c-os");
  assert.equal(_helpers.resolveCourseMapping("408/Net/tcp.md", mappings).courseId, "c-408");
  assert.equal(_helpers.resolveCourseMapping("Misc/note.md", mappings).courseId, "root-course");
  assert.equal(_helpers.resolveCourseMapping("408/OS/diagram.png", mappings), null);
  // 防止前导子串误匹配（如 408-extra 不应命中 408）
  assert.equal(_helpers.resolveCourseMapping("408-extra/a.md", [
    { folder: "408", courseId: "c-408" },
  ]), null);
});

test("createDebouncedScheduler coalesces repeated edits to the same path", async () => {
  const flushed = [];
  const scheduler = _helpers.createDebouncedScheduler(
    (p) => flushed.push(p),
    () => 30,
  );

  scheduler.schedule("Python/ch1.md");
  scheduler.schedule("Python/ch1.md");
  scheduler.schedule("Python/ch2.md");
  assert.equal(scheduler.pendingCount(), 2);

  await new Promise((r) => setTimeout(r, 80));
  assert.deepEqual(flushed.sort(), ["Python/ch1.md", "Python/ch2.md"]);
  assert.equal(scheduler.pendingCount(), 0);
});

test("createSerialQueue runs sequentially and stops remaining tasks on abortPending", async () => {
  const q = _helpers.createSerialQueue();
  const events = [];

  const p1 = q.enqueue(async () => {
    events.push("start-1");
    await new Promise((r) => setTimeout(r, 20));
    events.push("end-1");
    q.abortPending();
    return { outcome: "unauthorized" };
  });
  const p2 = q.enqueue(async () => {
    events.push("start-2");
    return { outcome: "ok" };
  });

  const [r1, r2] = await Promise.all([p1, p2]);
  assert.equal(r1.outcome, "unauthorized");
  assert.equal(r2.skipped, true);
  assert.deepEqual(events, ["start-1", "end-1"]);
});
