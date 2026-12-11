# 交接提示词：OpenTutor 个人学习系统

> 用法：把下面 fenced block 里的全部内容原样粘贴给接手的 agent。
> 本文件是那份提示词的存档副本（仓库内可读，便于以后复用/更新）。

---

````markdown
你是接手一个已经在运行的个人学习系统（OpenTutor fork）的工程师。下面是你需要的全部上下文。
阅读顺序：先读完这一整段，再按第 1 节列的文件顺序读文档，最后才开始动手。

## 1. 项目是什么

- 仓库：`D:\Document\Program\Sundry\OpenTutor`（Windows 本地工作副本；`main` 干净）
- 远端：`github.com/rudius-fx/OpenTutor`；上游：`jam01/OpenTutor`（当前 0 落后，`v0.3.0` 时合并过）
- 技术栈：FastAPI + SQLite（aiosqlite, WAL）+ Next.js 16 App Router / React 19 / Tailwind 4
- 形态：单用户自建部署，线上 `https://study.rudiusfx.cn`
- 特色（这个 fork 自己加的）：双语（en/zh）、JWT 鉴权、今日队列（题目+闪卡+冲刺重排）、题目级 FSRS 轨

**必读文档（按顺序）**：

1. `docs/handoff/HANDOFF.md` —— 总目录：现状、决策、路线、坑。最长，但先读它
2. `docs/ops/DEPLOY.md` —— 部署与运维。第 3.2 / 7.1 节是硬约束
3. `docs/design/CODE-PRACTICE-PLUGIN.md` —— 代码练习插件的设计讨论（只有结论，无实现）

## 2. 环境与部署事实（硬约束，不要猜）

| 项 | 值 |
|---|---|
| 服务器 | `root@122.51.13.231`，**SSH 端口 5419**（22 端口关闭） |
| 面板 | 宝塔（BT），端口 5418。**服务由面板托管**，不接受野进程 |
| 站点 | `study.rudiusfx.cn`（HTTPS）→ nginx 反代 → Next `127.0.0.1:3003` → rewrites `/api` → `127.0.0.1:8008` |
| 仓库（服务器） | `/home/dsh/OpenTutor`，进程以 `www` 运行 |
| 数据库 | `/home/www/.opentutor/data.db`（注意在 `www` 家目录，不在 `dsh` 下） |
| 备份 | `/home/dsh/opentutor-backups/`（**仅发版时自动备份**，没有每日任务） |
| 宝塔项目 | id 33 `OpenTutor`（Node :3003）、id 34 `OpenTutor-API`（Python :8008）、id 35 反代站点 |
| 日志 | `/www/wwwlogs/python/OpenTutor-API/error.log`、`/www/wwwlogs/nodejs/opentutor-web.log` |

**环境变量唯一来源 = 宝塔项目 34 的 `env_list`**。宝塔用它生成
`/www/server/python_project/vhost/env/OpenTutor-API.env`，由
`/www/server/python_project/vhost/scripts/OpenTutor-API_cmd.sh` source 后启动 uvicorn。

- 线上四个变量：`AUTH_ENABLED=true`、`JWT_SECRET_KEY`、`ENVIRONMENT=production`、`ENCRYPTION_KEY`
- `/root/opentutor.env` **已废弃**（已改名备份）。不要重新引入第二个 env 文件
- 重启：`bash /root/opentutor-restart.sh`（内部就是调宝塔自己的启动脚本），或面板点重启

## 3. 当前状态（核对时间 2026-12-09）

```
tag       : v0.3.2（commit 2b6c030）
build id  : vt7etITvYb699g-JnpNSe
auth      : {"auth_enabled":true,"has_accounts":true,"needs_bootstrap":false}
health    : ok | mode: single_user | auth: True | llm: ready
pids      : web=1590688 api=1590560（与面板 pid 文件一致）
db        : 504K，1 门课程（向导模板）/ 9 道选择题 / 1 个闪卡批次
```

- 测试基线：前端 **318 passed / 50 files**；后端 **1412 passed** + **7 个环境性失败**
  （4 个 Windows GBK `UnicodeDecodeError`、3 个 DNS，改前就有，不要当回归）
- 质量门：`npx tsc --noEmit` 0、`npx eslint src` 0、`node scripts/check-i18n.mjs` 0 缺失
- 线上 AI 配置：`deepseek / deepseek-chat`；**embeddings = noop**（语义检索不可用）；
  `ENABLE_EXPERIMENTAL_LECTOR=false`、`ENABLE_EXPERIMENTAL_LOOM=false`、`app_run_scheduler=false`
- 用户已注册唯一账号，注册入口已关闭（有账号即拒绝新注册）

## 4. 已定的技术决策（不要重开）

1. **鉴权**：JWT。`AUTH_ENABLED=true` 时请求必须带 token；single_user 兜底只在 `AUTH_ENABLED=false` 时生效
2. **nginx 的 IP 白名单还在**（`127.0.0.1` + 中转 `192.204.35.237`）。撤白名单是待办，不是已完成
3. **代码执行不进服务端**。`coding` 题型已存在，判分是**纯 LLM 读代码**（`services/diagnosis/coding_grader.py`，明确注释不执行）
4. **代码练习的形态已定**：题码（`PY-7K3M`）为协议主干 + 本地 CLI + 可选 agent 适配层；
   A/B/C（本地 HTTP / URL scheme / 轮询队列）只是可选的"送码方式"。细节见 `docs/design/CODE-PRACTICE-PLUGIN.md`
5. **`.agents/skills/practice-loop` 只作方法论参考，禁止修改**。不满足它的目录契约（`CLAUDE.md`/`设定表.md`/`domains/<id>/`）
6. **数据库里的内容全是向导模板，不代表用户真实需求**。任何"用户需要 X"的推断都不能以库内数据为依据
7. 前端文案一律走 i18n（`t()`/`tf()`），双语必须同步；块标题用 `blockLabel(entry, locale)`，不要直接读 `entry.label`

## 5. 待办（按优先级，带验收）

### P0 —— 会真丢数据/真被锁在外面

1. **每日数据库备份**（现有只在发版时备份）
   ```bash
   sqlite3 /home/www/.opentutor/data.db ".backup '/home/dsh/opentutor-backups/data-$(date +%F).db'"
   find /home/dsh/opentutor-backups -name 'data-20*.db' -mtime +14 -delete
   ```
   面板计划任务、每天一次、root 跑。验收：连续两天有 `data-YYYY-MM-DD.db`，14 天前的被清掉。
   **禁止用 `cp`**（WAL 模式下会拿到半截旧数据）。

2. **撤 nginx IP 白名单**。先让用户用手机流量打开 `https://study.rudiusfx.cn/login` 确认能出登录页，
   再删 `location ^~ /` 里的 `allow/deny`（`/.well-known` 那段保留），重载 nginx。
   验收：任意网络能开登录页，无密码进不去。

3. **重启机器后自启验证**（宝塔不会自动拉起 Node 项目，这是预判，未验证）。
   验收：重启后两个端口都监听；若没起，点面板"启动"能起。

### P1 —— 用户已提出的需求，已排好顺序

4. **`POST /api/content/markdown`（JSON 推送）** —— 约 30 行
   ```
   { "course_id": "...", "path": "Python/第3章.md", "content": "...", "replace": true }
   ```
   `path` 作为 `source_file` → 复用现有"同名替换"语义（`services/ingestion/dispatch.py` 已按 `source_file` 去重）。
   同一接口顺带加**替换时把旧节点的题 `is_archived=True`**（否则每天覆盖同名笔记会让题库累积重复题）。
   验收：连续推两次同一 path → 内容树节点数不变、题目数不增长。

5. **设备配对 + 长期令牌**。现在只有 30 分钟 access + 7 天 refresh，脚本/插件拿密码换 token 很难看。
   设计：设置页生成一次性配对码（5 分钟有效）→ 客户端换长期 token → 可单独吊销。
   验收：吊销后该 token 立刻 401，其它 token 不受影响。

6. **Obsidian 插件**（`integrations/obsidian/`，无打包，`require("obsidian")`）
   设置：服务地址、配对令牌、`文件夹 → 课程` 映射、是否归档旧题。
   行为：`vault.on("create"/"modify")` + 180 秒合并，只推 md，状态栏显示同步结果。
   **前置是 4 和 5**。验收：改一个 md，10 秒内内容树更新；LiveSync 链路不受影响。

### P2 —— 结构性需求，需要先设计

7. **题库导入器**：用户有些课自带题目（docx/txt/pdf/xlsx/csv/图片），现在**只能当资料喂进去让系统重新出题**，
   没有"原样入库"的路径（全仓库搜不到 `import_quiz`/`question_bank`）。xlsx/csv/图片目前**连上传都不支持**
   （`services/ingestion/pipeline.py` 的 `supported_exts` 只有 pdf/pptx/ppt/docx/doc/html/htm/txt/md）。
   先出设计：题源字段、难度、答案格式、去重口径，再动手。

8. **"自动抓取"是个空转开关**：`auto_scrape` 只写进课程 metadata，**没有任何调度器读它**（且 scheduler 默认关）。
   要么接上调度，要么从新建页摘掉——现在它在误导用户。

### P3 —— 明确延后，别现在做

- 多用户（账号体系、数据隔离审计、调度器改造、换 Postgres）。`config.py` 现在**显式拒绝**非 SQLite 的
  `DATABASE_URL`，换库是代码项目不是配置
- 题库/共享题库
- 语义层：`embeddings = noop`，所以语义查重、LECTOR、LOOM 都不可用。要开先解决 embedding provider

## 6. 操作手册速查

```bash
# ── 本地验证（改完必跑）───────────────────────────
cd apps/web && npx tsc --noEmit && npx eslint src && npx vitest run
cd apps/web && node scripts/check-i18n.mjs          # 翻译覆盖，必须 0 缺失
cd apps/web && npm run build
cd <repo> && apps/api/.venv/Scripts/python.exe -m pytest -q --no-cov   # 看"7 failed"是否还是那 7 个

# ── 发版（顺序不能变）─────────────────────────────
# 1) root：修属主（否则 dsh 写不了 .next / tsconfig）
ssh -p 5419 root@122.51.13.231 "chown -R dsh:dsh /home/dsh/OpenTutor; chmod -R o+rX /home/dsh/OpenTutor; chmod 711 /home/dsh"
# 2) dsh：跑 release（npm 缓存必须指到 dsh 自己的目录）
su - dsh -c 'cd /home/dsh/OpenTutor && NPM_CONFIG_CACHE=/home/dsh/.npm-cache \
  OPENTUTOR_API_PORT=8008 OPENTUTOR_WEB_PORT=3003 scripts/release.sh <tag>'
# 3) 重启（面板脚本；API 停机约 4 秒）
bash /root/opentutor-restart.sh
# 4) 验证
cat /home/dsh/OpenTutor/apps/web/.next/BUILD_ID
curl -s http://127.0.0.1:8008/api/auth/status
ss -ltnp | grep -E ':(8008|3003) '
# 5) 回滚
su - dsh -c 'cd /home/dsh/OpenTutor && scripts/release.sh <上一个 tag>'   # release 日志会打印上一个版本
```

**发布流程已封装**：`scripts/release.sh <tag>` 会自己跑迁移、构建到 `.next-new`、健康检查、切换、备份 DB。

## 7. 坑（都是踩过的，别重踩）

| 坑 | 正确做法 |
|---|---|
| PowerShell 内联 bash 被 `$`、`(`、`\|` 吃掉 | **永远** `scp` 一个 `.sh` 上去再 `bash /tmp/x.sh` |
| 含 `[id]` 的路径被当成通配符 | PowerShell 用 `-LiteralPath` |
| 以 root 跑 `git` 报 `dubious ownership` | 读 git 状态用 `dsh`，或先 `git config --global --add safe.directory` |
| 服务器 npm 全局缓存属 root → `npm ci` 失败 | `NPM_CONFIG_CACHE=/home/dsh/.npm-cache` |
| `npm ci` 失败会**清空 node_modules** | 装完必须确认 `node_modules/.bin/next` 存在再构建 |
| 面板改 env 不重启 = 不生效 | 改完点重启，或跑 `/root/opentutor-restart.sh` |
| 直接 `cp data.db` 备份 | `sqlite3 .backup`（WAL） |
| 删课程会**级联**删内容树/题目/做题记录/调度行 | 删前确认备份；`PRAGMA foreign_keys=ON` 已开，级联是真的 |
| 切学习模式会**整体重建布局** | 用户自定义排列会丢，操作前提醒 |
| 后端 7 个失败是环境问题 | GBK 编码 / DNS，不是回归 |
| `AUTH_ENABLED=false` 时 single_user 兜底绑本地 owner | 这是设计，不是漏洞 |

## 8. 与用户协作的约定

- **用中文回复**，简短直接，先给结论再给依据
- 不要用数据库里的现成内容推断用户需求（全是模板）；需求以用户原话和 `docs/handoff/HANDOFF.md` 的 D1 为准
- 做任何"用户需要 X"的论断前，先读代码确认，而不是凭印象
- 改完 UI/功能要**发版并验证线上**，不能只本地通过
- 汇报时给可核对的证据（commit、build id、测试数、端点状态），不要只说"已完成"
- 用户不喜欢跑在宝塔之外的进程；所有服务必须由面板托管

## 9. 完成定义

接手后的第一件事：**读文档 + 核对第 3 节的线上状态**（跑一次第 6 节的验证命令），
向用户复述你确认到的状态和打算做的第一项，然后再动手。
````
