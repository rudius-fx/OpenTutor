"use strict";

/**
 * OpenTutor Sync — Obsidian 无打包插件（纯 CommonJS，直接拷贝到 .obsidian/plugins/opentutor-sync/ 即可启用）。
 *
 * 约束：
 * - 仅使用 vault.cachedRead() 读取本地正文，绝不修改任何本地 .md 或 frontmatter，避免与 LiveSync 冲突；
 * - 仅在 workspace.onLayoutReady 后注册 create/modify 监听，避免启动索引期误推全库；
 * - 不监听 delete 去删除远端节点，避免误伤课程题库与 FSRS 进度；
 * - 所有 HTTP 请求统一使用 requestUrl({ throw: false }) 规避 Electron CORS 并精确处理状态码。
 */

let obsidian = null;
try {
  obsidian = require("obsidian");
} catch (_err) {
  // 允许在纯 Node 单元测试环境中加载 _helpers
  obsidian = null;
}

const DEFAULT_SETTINGS = {
  baseUrl: "",
  deviceToken: "",
  deviceName: "Obsidian",
  debounceSeconds: 180,
  archiveOldProblems: false,
  mappings: [],
};

/** 规范化服务地址：去末尾斜杠，仅允许 http/https。 */
function normalizeBaseUrl(raw) {
  const trimmed = String(raw || "").trim().replace(/\/+$/, "");
  if (!trimmed) return "";
  if (!/^https?:\/\/[^/\s]+/i.test(trimmed)) {
    return "";
  }
  return trimmed;
}

/** 规范化文件夹前缀（统一为 /，去首尾 /）。 */
function normalizeFolderPath(raw) {
  return String(raw || "")
    .trim()
    .replace(/\\/g, "/")
    .replace(/^\/+|\/+$/g, "");
}

/** 规范化笔记逻辑路径。 */
function normalizeNotePath(raw) {
  return String(raw || "")
    .trim()
    .replace(/\\/g, "/")
    .replace(/^\/+/, "");
}

/**
 * 按最长文件夹前缀优先，将 vault 内笔记路径解析到对应的课程映射。
 * 仅接受 .md 文件；folder 为空字符串视为匹配整个 vault（优先级最低）。
 */
function resolveCourseMapping(filePath, mappings) {
  const normFile = normalizeNotePath(filePath);
  if (!normFile || !normFile.toLowerCase().endsWith(".md")) {
    return null;
  }
  if (!Array.isArray(mappings) || mappings.length === 0) {
    return null;
  }

  let best = null;
  let bestLen = -1;

  for (const entry of mappings) {
    if (!entry || !entry.courseId) continue;
    const folder = normalizeFolderPath(entry.folder);
    const matched =
      folder === "" ||
      normFile === folder ||
      normFile.startsWith(`${folder}/`);
    if (matched && folder.length > bestLen) {
      best = {
        folder,
        courseId: String(entry.courseId).trim(),
        courseName: entry.courseName || "",
      };
      bestLen = folder.length;
    }
  }
  return best;
}

/** 按路径独立防抖调度器（默认 180 秒合并同一文件的多次修改）。 */
function createDebouncedScheduler(onFlush, getDelayMs) {
  const timers = new Map();

  function schedule(key) {
    const existing = timers.get(key);
    if (existing) clearTimeout(existing);
    const delayMs = Math.max(0, Number(getDelayMs()) || 0);
    const handle = setTimeout(() => {
      timers.delete(key);
      void onFlush(key);
    }, delayMs);
    timers.set(key, handle);
  }

  function cancel(key) {
    const existing = timers.get(key);
    if (existing) {
      clearTimeout(existing);
      timers.delete(key);
    }
  }

  function clearAll() {
    for (const handle of timers.values()) {
      clearTimeout(handle);
    }
    timers.clear();
  }

  function pendingCount() {
    return timers.size;
  }

  return { schedule, cancel, clearAll, pendingCount };
}

/** 串行任务队列（并发度 1，避免并发写 SQLite 锁争用；支持 401 熔断清空剩余任务）。 */
function createSerialQueue() {
  let chain = Promise.resolve();
  let aborted = false;

  function enqueue(fn) {
    aborted = false;
    const next = chain.then(async () => {
      if (aborted) return { skipped: true };
      return await fn();
    });
    chain = next.catch(() => undefined);
    return next;
  }

  function abortPending() {
    aborted = true;
  }

  return { enqueue, abortPending };
}

function formatClock(date) {
  const d = date instanceof Date ? date : new Date();
  const hh = String(d.getHours()).padStart(2, "0");
  const mm = String(d.getMinutes()).padStart(2, "0");
  return `${hh}:${mm}`;
}

function extractErrorDetail(res) {
  if (res && res.json && typeof res.json === "object") {
    return res.json.detail || res.json.message || `HTTP ${res.status}`;
  }
  if (res && typeof res.text === "string" && res.text.trim()) {
    return res.text.trim().slice(0, 160);
  }
  return `HTTP ${res ? res.status : "unknown"}`;
}

const _helpers = {
  DEFAULT_SETTINGS,
  normalizeBaseUrl,
  normalizeFolderPath,
  normalizeNotePath,
  resolveCourseMapping,
  createDebouncedScheduler,
  createSerialQueue,
  formatClock,
  extractErrorDetail,
};

if (!obsidian) {
  module.exports = { _helpers };
} else {
  const { Plugin, PluginSettingTab, Setting, Notice, TFile, requestUrl } = obsidian;

  class OpenTutorSyncPlugin extends Plugin {
    async onload() {
      this.settings = Object.assign({}, DEFAULT_SETTINGS, await this.loadData());
      if (!Array.isArray(this.settings.mappings)) {
        this.settings.mappings = [];
      }

      this.statusBarEl = this.addStatusBarItem ? this.addStatusBarItem() : null;
      if (this.statusBarEl) {
        this.statusBarEl.addClass("opentutor-sync-status");
        this.setStatus("OpenTutor: 就绪");
      }

      this.serialQueue = createSerialQueue();
      this.scheduler = createDebouncedScheduler(
        (filePath) => this.syncFileByPath(filePath, { silentUnchanged: true }),
        () => Math.max(1, Number(this.settings.debounceSeconds) || 180) * 1000,
      );

      this.addSettingTab(new OpenTutorSyncSettingTab(this.app, this));

      this.addCommand({
        id: "opentutor-sync-current-note",
        name: "立即同步当前笔记",
        callback: () => {
          const activeFile = this.app.workspace.getActiveFile();
          if (!activeFile || !(activeFile instanceof TFile)) {
            new Notice("OpenTutor: 当前没有打开的 Markdown 笔记");
            return;
          }
          this.scheduler.cancel(activeFile.path);
          void this.syncFileByPath(activeFile.path, { notifyResult: true });
        },
      });

      this.addCommand({
        id: "opentutor-sync-all-mapped",
        name: "同步所有已映射课程笔记",
        callback: () => {
          void this.syncAllMappedNotes();
        },
      });

      // 等待工作区布局就绪后再挂监听，避免 Obsidian 启动索引期触发整库 create 事件
      this.app.workspace.onLayoutReady(() => {
        this.registerEvent(
          this.app.vault.on("create", (file) => this.handleVaultChange(file)),
        );
        this.registerEvent(
          this.app.vault.on("modify", (file) => this.handleVaultChange(file)),
        );
      });
    }

    onunload() {
      if (this.scheduler) this.scheduler.clearAll();
      if (this.serialQueue) this.serialQueue.abortPending();
    }

    async saveSettings() {
      await this.saveData(this.settings);
    }

    setStatus(text) {
      if (this.statusBarEl) {
        this.statusBarEl.setText(text);
      }
    }

    handleVaultChange(file) {
      if (!file || !(file instanceof TFile)) return;
      if (file.extension !== "md") return;
      if (!normalizeBaseUrl(this.settings.baseUrl) || !this.settings.deviceToken) return;
      const mapping = resolveCourseMapping(file.path, this.settings.mappings);
      if (!mapping) return;
      this.scheduler.schedule(file.path);
      const pending = this.scheduler.pendingCount();
      this.setStatus(`OpenTutor: 待同步 ${pending} 篇…`);
    }

    async apiRequest(method, path, body) {
      const baseUrl = normalizeBaseUrl(this.settings.baseUrl);
      if (!baseUrl) {
        throw new Error("未配置有效的 OpenTutor 服务地址");
      }
      const headers = {
        Accept: "application/json",
      };
      if (this.settings.deviceToken) {
        headers.Authorization = `Bearer ${this.settings.deviceToken}`;
      }
      if (body !== undefined) {
        headers["Content-Type"] = "application/json";
      }
      return await requestUrl({
        url: `${baseUrl}${path}`,
        method,
        headers,
        body: body !== undefined ? JSON.stringify(body) : undefined,
        throw: false,
      });
    }

    async exchangePairingCode(code, deviceName) {
      const baseUrl = normalizeBaseUrl(this.settings.baseUrl);
      if (!baseUrl) {
        throw new Error("请先填写有效的服务地址（http:// 或 https://）");
      }
      const res = await requestUrl({
        url: `${baseUrl}/api/auth/device-pairing/exchange`,
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          Accept: "application/json",
        },
        body: JSON.stringify({
          code: String(code || "").trim(),
          device_name: String(deviceName || "Obsidian").trim() || "Obsidian",
        }),
        throw: false,
      });
      if (res.status < 200 || res.status >= 300 || !res.json || !res.json.token) {
        throw new Error(extractErrorDetail(res));
      }
      this.settings.deviceToken = res.json.token;
      await this.saveSettings();
      return res.json;
    }

    async testConnection() {
      const res = await this.apiRequest("GET", "/api/auth/me");
      if (res.status === 401) {
        throw new Error("设备令牌无效或已被吊销，请重新配对");
      }
      if (res.status < 200 || res.status >= 300) {
        throw new Error(extractErrorDetail(res));
      }
      return res.json;
    }

    async fetchCourses() {
      // 使用无尾斜杠的 /api/courses/overview，彻底避开 Next.js rewrite 剥离尾斜杠后触发 FastAPI 307 泄露内网地址
      const res = await this.apiRequest("GET", "/api/courses/overview");
      if (res.status === 401) {
        throw new Error("设备令牌无效或已被吊销，请重新配对");
      }
      if (res.status < 200 || res.status >= 300 || !Array.isArray(res.json)) {
        throw new Error(extractErrorDetail(res));
      }
      return res.json;
    }

    async syncFileByPath(filePath, options = {}) {
      const { notifyResult = false, silentUnchanged = false } = options;
      const mapping = resolveCourseMapping(filePath, this.settings.mappings);
      if (!mapping) {
        if (notifyResult) {
          new Notice(`OpenTutor: 路径「${filePath}」未命中任何文件夹映射`);
        }
        return { outcome: "unmapped" };
      }
      if (!normalizeBaseUrl(this.settings.baseUrl) || !this.settings.deviceToken) {
        if (notifyResult) {
          new Notice("OpenTutor: 请先在插件设置中配置服务地址并完成设备配对");
        }
        return { outcome: "unconfigured" };
      }

      const abstractFile = this.app.vault.getAbstractFileByPath(filePath);
      if (!abstractFile || !(abstractFile instanceof TFile)) {
        return { outcome: "missing" };
      }

      return await this.serialQueue.enqueue(async () => {
        // 只读不写，绝不触发本地文件写事件，保证与 LiveSync 零干扰
        const content = await this.app.vault.cachedRead(abstractFile);
        if (!content || !content.trim()) {
          if (notifyResult) {
            new Notice(`OpenTutor: 跳过空文件 ${filePath}`);
          }
          return { outcome: "empty" };
        }

        const res = await this.apiRequest("POST", "/api/content/markdown", {
          course_id: mapping.courseId,
          path: normalizeNotePath(filePath),
          content,
          replace: true,
          archive_old_problems: Boolean(this.settings.archiveOldProblems),
          auto_generate: false,
        });

        if (res.status === 401) {
          this.serialQueue.abortPending();
          this.setStatus("OpenTutor: 令牌失效（401）");
          new Notice("OpenTutor: 设备令牌已失效或被吊销，请前往设置页重新配对");
          return { outcome: "unauthorized" };
        }

        if (res.status < 200 || res.status >= 300) {
          const detail = extractErrorDetail(res);
          this.setStatus(`OpenTutor: 同步失败 (${res.status})`);
          new Notice(`OpenTutor 同步失败 (${filePath}): ${detail}`);
          return { outcome: "failed", status: res.status, detail };
        }

        const status = res.json && res.json.status ? res.json.status : "ok";
        const clock = formatClock(new Date());
        if (status === "unchanged") {
          this.setStatus(`OpenTutor: 无变化 (${clock})`);
          if (notifyResult && !silentUnchanged) {
            new Notice(`OpenTutor: ${filePath} 内容无变化`);
          }
          return { outcome: "unchanged" };
        }

        this.setStatus(`OpenTutor: 已同步 (${clock})`);
        if (notifyResult) {
          const nodes = res.json && res.json.nodes_created ? res.json.nodes_created : 0;
          new Notice(`OpenTutor: 已同步 ${filePath}（${nodes} 个节点）`);
        }
        return { outcome: "ok", data: res.json };
      });
    }

    async syncAllMappedNotes() {
      if (!normalizeBaseUrl(this.settings.baseUrl) || !this.settings.deviceToken) {
        new Notice("OpenTutor: 请先在插件设置中配置服务地址并完成设备配对");
        return;
      }
      const files = this.app.vault
        .getMarkdownFiles()
        .filter((f) => resolveCourseMapping(f.path, this.settings.mappings) !== null);

      if (files.length === 0) {
        new Notice("OpenTutor: 没有匹配任何课程映射的 Markdown 文件");
        return;
      }

      new Notice(`OpenTutor: 开始同步 ${files.length} 篇笔记…`);
      let synced = 0;
      let unchanged = 0;
      let failed = 0;

      for (const file of files) {
        this.scheduler.cancel(file.path);
        const res = await this.syncFileByPath(file.path, { silentUnchanged: true });
        if (!res || res.skipped) break;
        if (res.outcome === "unauthorized") {
          return;
        }
        if (res.outcome === "ok") synced += 1;
        else if (res.outcome === "unchanged") unchanged += 1;
        else if (res.outcome === "failed") failed += 1;
      }

      const clock = formatClock(new Date());
      this.setStatus(`OpenTutor: 同步 ${synced} / 无变 ${unchanged} (${clock})`);
      new Notice(`OpenTutor 批量同步完成：更新 ${synced} 篇，无变化 ${unchanged} 篇，失败 ${failed} 篇`);
    }
  }

  class OpenTutorSyncSettingTab extends PluginSettingTab {
    constructor(app, plugin) {
      super(app, plugin);
      this.plugin = plugin;
      this.pairingCodeInput = "";
      this.coursesCache = [];
    }

    display() {
      const { containerEl } = this;
      containerEl.empty();

      containerEl.createEl("h2", { text: "OpenTutor Sync 设置" });

      new Setting(containerEl)
        .setName("服务地址")
        .setDesc("OpenTutor 服务端地址（例如 https://your-opentutor-host，不要带 /api）")
        .addText((text) =>
          text
            .setPlaceholder("https://your-opentutor-host")
            .setValue(this.plugin.settings.baseUrl)
            .onChange(async (value) => {
              this.plugin.settings.baseUrl = value.trim().replace(/\/+$/, "");
              await this.plugin.saveSettings();
            }),
        );

      new Setting(containerEl)
        .setName("设备名称")
        .setDesc("配对后显示在 OpenTutor 设置页的设备名称")
        .addText((text) =>
          text
            .setPlaceholder("Obsidian")
            .setValue(this.plugin.settings.deviceName)
            .onChange(async (value) => {
              this.plugin.settings.deviceName = value.trim() || "Obsidian";
              await this.plugin.saveSettings();
            }),
        );

      const tokenStatusText = this.plugin.settings.deviceToken
        ? `已配对（令牌前缀：${this.plugin.settings.deviceToken.slice(0, 14)}...）`
        : "尚未配对。请在 OpenTutor 网页「设置 → 设备配对与长期令牌」生成 5 分钟一次性配对码。";

      const pairingSetting = new Setting(containerEl)
        .setName("设备配对")
        .setDesc(tokenStatusText)
        .addText((text) =>
          text
            .setPlaceholder("XXXX-XXXX")
            .setValue(this.pairingCodeInput)
            .onChange((value) => {
              this.pairingCodeInput = value;
            }),
        )
        .addButton((btn) =>
          btn
            .setButtonText("配对设备")
            .setCta()
            .onClick(async () => {
              if (!this.pairingCodeInput.trim()) {
                new Notice("请先输入 8 位配对码");
                return;
              }
              btn.setDisabled(true);
              try {
                await this.plugin.exchangePairingCode(
                  this.pairingCodeInput,
                  this.plugin.settings.deviceName,
                );
                this.pairingCodeInput = "";
                new Notice("OpenTutor: 设备配对成功");
                this.display();
              } catch (err) {
                new Notice(`OpenTutor 配对失败: ${err.message || err}`);
              } finally {
                btn.setDisabled(false);
              }
            }),
        );

      if (this.plugin.settings.deviceToken) {
        pairingSetting
          .addButton((btn) =>
            btn.setButtonText("测试连接").onClick(async () => {
              try {
                const me = await this.plugin.testConnection();
                new Notice(`OpenTutor 连接正常：${me.email || me.name || me.id}`);
              } catch (err) {
                new Notice(`OpenTutor 连接失败: ${err.message || err}`);
              }
            }),
          )
          .addButton((btn) =>
            btn.setButtonText("清除令牌").onClick(async () => {
              this.plugin.settings.deviceToken = "";
              await this.plugin.saveSettings();
              new Notice("OpenTutor: 已清除本地设备令牌");
              this.display();
            }),
          );
      }

      new Setting(containerEl)
        .setName("自动同步防抖延迟（秒）")
        .setDesc("同一篇笔记连续修改时合并为一次推送，默认 180 秒")
        .addText((text) =>
          text
            .setValue(String(this.plugin.settings.debounceSeconds))
            .onChange(async (value) => {
              const parsed = parseInt(value, 10);
              if (!Number.isNaN(parsed) && parsed >= 5) {
                this.plugin.settings.debounceSeconds = parsed;
                await this.plugin.saveSettings();
              }
            }),
        );

      new Setting(containerEl)
        .setName("替换笔记时归档旧题")
        .setDesc("默认关闭以保留已有题目与 FSRS 进度；开启后每次更新正文都会把该笔记原有关联题归档")
        .addToggle((toggle) =>
          toggle
            .setValue(Boolean(this.plugin.settings.archiveOldProblems))
            .onChange(async (value) => {
              this.plugin.settings.archiveOldProblems = value;
              await this.plugin.saveSettings();
            }),
        );

      // 文件夹 → 课程映射区
      new Setting(containerEl)
        .setName("文件夹 → 课程映射")
        .setDesc("只有命中以下文件夹的 .md 笔记才会同步（支持最长前缀优先）")
        .addButton((btn) =>
          btn.setButtonText("拉取课程列表").onClick(async () => {
            try {
              this.coursesCache = await this.plugin.fetchCourses();
              new Notice(`OpenTutor: 已拉取 ${this.coursesCache.length} 门课程`);
              this.display();
            } catch (err) {
              new Notice(`OpenTutor 拉取课程失败: ${err.message || err}`);
            }
          }),
        )
        .addButton((btn) =>
          btn.setButtonText("+ 新增映射").onClick(async () => {
            this.plugin.settings.mappings.push({
              folder: "",
              courseId: this.coursesCache[0] ? this.coursesCache[0].id : "",
              courseName: this.coursesCache[0] ? this.coursesCache[0].name : "",
            });
            await this.plugin.saveSettings();
            this.display();
          }),
        );

      const listEl = containerEl.createDiv();
      this.plugin.settings.mappings.forEach((mapping, index) => {
        const row = listEl.createDiv({ cls: "opentutor-sync-mapping-row" });

        const folderInput = row.createEl("input", {
          type: "text",
          placeholder: "文件夹路径（如 Python 或 408/OS）",
          value: mapping.folder || "",
        });
        folderInput.addEventListener("change", async () => {
          this.plugin.settings.mappings[index].folder = normalizeFolderPath(folderInput.value);
          await this.plugin.saveSettings();
        });

        if (this.coursesCache.length > 0) {
          const selectEl = row.createEl("select");
          const emptyOpt = selectEl.createEl("option", { value: "", text: "-- 选择课程 --" });
          if (!mapping.courseId) emptyOpt.selected = true;
          for (const course of this.coursesCache) {
            const opt = selectEl.createEl("option", {
              value: course.id,
              text: course.name,
            });
            if (course.id === mapping.courseId) opt.selected = true;
          }
          selectEl.addEventListener("change", async () => {
            const chosen = this.coursesCache.find((c) => c.id === selectEl.value);
            this.plugin.settings.mappings[index].courseId = selectEl.value;
            this.plugin.settings.mappings[index].courseName = chosen ? chosen.name : "";
            await this.plugin.saveSettings();
          });
        } else {
          const courseIdInput = row.createEl("input", {
            type: "text",
            placeholder: "课程 UUID（或先点上方拉取课程列表）",
            value: mapping.courseId || "",
          });
          courseIdInput.addEventListener("change", async () => {
            this.plugin.settings.mappings[index].courseId = courseIdInput.value.trim();
            await this.plugin.saveSettings();
          });
        }

        const delBtn = row.createEl("button", { text: "删除" });
        delBtn.addEventListener("click", async () => {
          this.plugin.settings.mappings.splice(index, 1);
          await this.plugin.saveSettings();
          this.display();
        });
      });

      containerEl.createEl("p", {
        cls: "opentutor-sync-hint",
        text: "提示：插件仅读取本地笔记正文，不会写入本地文件或修改 frontmatter，也不会因删除本地文件自动删除远端节点。",
      });
    }
  }

  OpenTutorSyncPlugin._helpers = _helpers;
  module.exports = OpenTutorSyncPlugin;
}
