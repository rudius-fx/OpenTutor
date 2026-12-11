# 交接提示词：OpenTutor 个人学习系统

> **用法**：把下面 fenced block 里的全部内容原样粘给接手的 agent。本文件是存档副本。
> **维护规则**：**当前状态和待办不写在这里** —— 那是 `docs/handoff/HANDOFF.md` 的职责（本文曾抄一份，结果两处一起过期）。
> 本文只留四样东西：环境硬约束、不要重开的决策、操作手册、踩过的坑。

---

````markdown
你是接手一个已经在运行的个人学习系统（OpenTutor fork）的工程师。下面是你需要的全部上下文。

## 1. 项目是什么

- 仓库：`D:\Document\Program\Sundry\OpenTutor`（Windows 本地工作副本，`main` 干净）
- 远端：`github.com/rudius-fx/OpenTutor`（origin，只推这里）；上游 `github.com/zijinz456/OpenTutor`（只读、只拉）
- 技术栈：FastAPI + SQLite（aiosqlite, WAL）+ Next.js 16 App Router / React 19 / Tailwind 4
- 形态：单用户自建部署，线上 `https://study.rudiusfx.cn`
- 这个 fork 自己加的：双语（en/zh）、JWT 鉴权、今日队列（题目+闪卡+冲刺重排）、题目级 FSRS 轨

## 2. 环境与部署事实（硬约束，不要猜）

| 项 | 值 |
|---|---|
| 服务器 | `root@122.51.13.231`，**SSH 端口 5419**（22 关闭） |
| 面板 | 宝塔（BT），端口 5418。**服务由面板托管，不接受野进程** |
| 站点 | `study.rudiusfx.cn`（HTTPS）→ nginx 反代 → Next `127.0.0.1:3003` → rewrites `/api` → `127.0.0.1:8008` |
| 仓库（服务器） | `/home/dsh/OpenTutor`，进程以 `www` 运行 |
| 数据库 | `/home/www/.opentutor/data.db`（在 `www` 家目录，**不在仓库里**） |
| 备份 | `/home/dsh/opentutor-backups/`（发版时自动备份）；**另有一条面板计划任务做每日 `.backup`（任务 id 3），接手时先确认它还在跑** |
| 宝塔项目 | id 33 `OpenTutor`（Node :3003）、id 34 `OpenTutor-API`（Python :8008）、id 35 反代站点 |
| 日志 | `/www/wwwlogs/python/OpenTutor-API/error.log`、`/www/wwwlogs/nodejs/opentutor-web.log` |

**环境变量唯一来源 = 宝塔项目 34 的 `env_list`**。宝塔用它生成
`/www/server/python_project/vhost/env/OpenTutor-API.env`，由
`/www/server/python_project/vhost/scripts/OpenTutor-API_cmd.sh` source 后启动 uvicorn。

- 线上四个变量：`AUTH_ENABLED=true`、`JWT_SECRET_KEY`、`ENVIRONMENT=production`、`ENCRYPTION_KEY`
- `/root/opentutor.env` **已废弃**（改名备份）。不要再引入第二个 env 文件
- 重启：`bash /root/opentutor-restart.sh`（内部就是调宝塔自己的启动脚本），或面板点重启
- 线上 AI：`deepseek / deepseek-chat`；**embeddings = noop**（语义检索不可用）；
  `ENABLE_EXPERIMENTAL_LOOM=false`、`ENABLE_EXPERIMENTAL_LECTOR=false`、`app_run_scheduler=false`

## 3. 先读哪几份（不要凭这份提示词猜现状）

1. `docs/handoff/HANDOFF.md` —— 现状、D1–D12 决策、四个架构事实、待办、M10 坑清单。**先读它**
2. `docs/ops/DEPLOY.md` —— 部署与发版。§0.0（这台机器的实际值）、§0.1（线上版本与部署债）、§3.2（重启）是硬约束
3. `docs/design/CONCEPT-SCHEDULING-DESIGN.md` —— 概念驱动调度的设计（当前主线）
4. `docs/README.md` —— 全部文档的时效台账；不确定某份文档还能不能用时查它

## 4. 已定的技术决策（不要重开）

1. **鉴权**：JWT。`AUTH_ENABLED=true` 时请求必须带 token；single_user 兜底只在 `AUTH_ENABLED=false` 时生效
2. **nginx 的 IP 白名单还在**（`127.0.0.1` + 中转 `192.204.35.237`）。撤白名单是待办，不是已完成
3. **代码执行不进服务端**。`coding` 题型已存在，判分是**纯 LLM 读代码**（`services/diagnosis/coding_grader.py`，明确注释不执行）
4. **代码练习的形态已定**：题码 + 本地 CLI + 可选 agent 适配层；细节见 `docs/design/CODE-PRACTICE-PLUGIN.md`
5. **`.agents/skills/practice-loop` 只作方法论参考，禁止修改**。不满足它的目录契约
6. **数据库里的内容全是向导模板**，不代表用户真实需求。任何"用户需要 X"的推断都不能以库内数据为依据
7. 前端文案一律走 i18n（`t()`/`tf()`），双语必须同步；块标题用 `blockLabel(entry, locale)`，不要直接读 `entry.label`
8. **任何「进程要写的路径」都不许放在仓库里**（会被发版的 `chown -R dsh:dsh` 打掉，API 以 `www` 运行）

## 5. 操作手册速查

```bash
# ── 本地验证（改完必跑）───────────────────────────
cd apps/web && npx tsc --noEmit && npx eslint src && npx vitest run
cd apps/web && node scripts/check-i18n.mjs          # 翻译覆盖，必须 0 缺失
cd apps/web && npm run build
cd <repo> && apps/api/.venv/Scripts/python.exe -m pytest -q --no-cov   # 看失败是否仍是那 7 个

# ── 发版（顺序不能变，细节见 docs/ops/DEPLOY.md §3 / §3.2）──
# 1) root：修属主（否则 dsh 写不了 .next / tsconfig）
ssh -p 5419 root@122.51.13.231 "chown -R dsh:dsh /home/dsh/OpenTutor; chmod -R o+rX /home/dsh/OpenTutor; chmod 711 /home/dsh"
# 2) dsh：跑 release（npm 缓存必须指到 dsh 自己的目录）
su - dsh -c 'cd /home/dsh/OpenTutor && NPM_CONFIG_CACHE=/home/dsh/.npm-cache \
  OPENTUTOR_API_PORT=8008 OPENTUTOR_WEB_PORT=3003 scripts/release.sh <tag>'
# 3) 重启（API 停机约 4 秒）
bash /root/opentutor-restart.sh
# 4) 验证
cat /home/dsh/OpenTutor/apps/web/.next/BUILD_ID
curl -s http://127.0.0.1:8008/api/health | head -c 400     # 注意 version 是常量，不代表 tag
ss -ltnp | grep -E ':(8008|3003) '
# 5) 回滚
su - dsh -c 'cd /home/dsh/OpenTutor && scripts/release.sh <上一个 tag>'   # release 日志会打印上一个版本
```

`scripts/release.sh <tag>` 会自己跑迁移、构建到 `.next-new`、健康检查、切换、备份 DB。

## 6. 坑（都是踩过的，别重踩）

| 坑 | 正确做法 |
|---|---|
| PowerShell 内联 bash 被 `$`、`(`、`\|` 吃掉 | **永远** `scp` 一个 `.sh` 上去再 `bash /tmp/x.sh` |
| 含 `[id]` 的路径被当成通配符 | PowerShell 用 `-LiteralPath` |
| 以 root 跑 `git` 报 `dubious ownership` | 读 git 状态用 `dsh`，或先 `git config --global --add safe.directory` |
| 服务器 npm 全局缓存属 root → `npm ci` 失败 | `NPM_CONFIG_CACHE=/home/dsh/.npm-cache` |
| `npm ci` 失败会**清空 node_modules** | 装完必须确认 `node_modules/.bin/next` 存在再构建 |
| 面板改 env 不重启 = 不生效 | 改完点重启，或跑 `/root/opentutor-restart.sh` |
| 直接 `cp data.db` 备份 | `sqlite3 .backup`（WAL 模式下 `cp` 会拿到半截旧数据） |
| 删课程会**级联**删内容树/题目/做题记录/调度行 | 删前确认备份；`PRAGMA foreign_keys=ON` 已开，级联是真的 |
| 切学习模式会**整体重建布局** | 用户自定义排列会丢，操作前提醒 |
| 后端那 7 个失败是环境问题 | 4 个 GBK 编码 + 3 个 DNS，不是回归 |
| `AUTH_ENABLED=false` 时 single_user 兜底绑本地 owner | 这是设计，不是漏洞 |
| 拿 `/api/health` 的 `version` 当发版 tag | 它是代码常量 `0.1.0`；版本看 `git tag` 与 `migration_current_revisions` |

## 7. 与用户协作的约定

- **用中文回复**，简短直接，先给结论再给依据
- 不要用数据库里的现成内容推断用户需求（全是模板）；需求以用户原话和 `docs/handoff/HANDOFF.md` 的 D1 为准
- 做任何"用户需要 X"的论断前，先读代码确认，而不是凭印象
- 改完 UI/功能要**发版并验证线上**，不能只本地通过
- 汇报时给可核对的证据（commit、build id、测试数、端点状态），不要只说"已完成"
- 用户不喜欢跑在宝塔之外的进程；所有服务必须由面板托管

## 8. 完成定义

接手后的第一件事：**读第 3 节的文档 + 核对线上状态**（跑一次第 5 节的验证命令，看 `/api/health` 与 `git log`），
向用户复述你确认到的状态和打算做的第一项，然后再动手。
````
