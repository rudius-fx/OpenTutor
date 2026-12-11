# Troubleshooting

> **哪些还适用（2026-12-11 核对）**。这份是上游文档，它假设你有一套 Docker 栈；本 fork 没有 Docker
> （机器 3.6G，`docker-compose.prod.yml` 声明 5G），线上由宝塔面板托管。
>
> | 章节 | 对本机/线上 |
> |---|---|
> | `## Docker Setup Issues` | ❌ **不适用**（没有 Docker） |
> | `## Database Issues (SQLite local mode)` | ✅ 适用 |
> | `## LLM / AI Issues` | ✅ 适用（线上 provider = deepseek） |
> | `## Frontend Issues` | ⚠️ 部分：本机开发是 `3001`，线上是 `3003`（见 `docs/ops/DEPLOY.md` §0.0） |
> | `## Python / Backend Issues` | ⚠️ 部分：本机用 **3.12**（`tiktoken==0.7.0` 无 3.14 wheel），不是 3.11 |
> | `## Windows-Specific Issues` | ✅ 适用（本机开发在 Windows） |
>
> 我们真正踩过的、这份文档里没有的坑，见文末 **「本 fork 真实踩过的坑」**。

Common issues when setting up OpenTutor and how to fix them.

If your machine uses the legacy `docker-compose` binary instead of the `docker compose`
plugin, you can substitute that command in the examples below. The repo-local
`bash scripts/dev_local.sh ...` wrappers now support either form automatically.

---

## Docker Setup Issues

### `docker compose up` fails with "port already in use"

Another service is using port 6379 (Redis), 8000 (API), or 3001 (Web).

```bash
# Find what's using a port (example: 3001)
lsof -i :3001                              # macOS / Linux
# ss -tlnp | grep 3001                     # Linux alternative
# Get-NetTCPConnection -LocalPort 3001     # Windows (PowerShell)
# netstat -ano | findstr :3001             # Windows (Command Prompt)
```

### API container keeps restarting

Check the logs:

```bash
docker compose logs api --tail 50
```

**Common causes:**
- SQLite file path permission issue (container cannot write database file).
- `.env` has a non-SQLite `DATABASE_URL`, but local mode expects SQLite.

### Web container shows "ECONNREFUSED" or blank page

The web container depends on the API being healthy. Check API status first:

```bash
docker compose ps         # All services should show "healthy"
curl http://localhost:8000/api/health   # Should return JSON
```

If the API isn't healthy yet, wait 30–60 seconds. On first build, image downloads take time.

### `docker compose build` is very slow

First build downloads base images and installs dependencies. Subsequent builds use Docker cache and are much faster. If you want to force a rebuild:

```bash
docker compose build --no-cache
```

---

## Database Issues (SQLite local mode)

### API health reports database not ready

For local mode, migration state is treated as ready by design. If `GET /api/health` still
shows database problems (for example `database: unreachable`):

```bash
# 1) Ensure local mode flags are correct
bash scripts/check_local_mode.sh --env-file .env --skip-api

# 2) Restart the stack
bash scripts/dev_local.sh down
bash scripts/dev_local.sh up --build
```

If you run host mode:

```bash
bash scripts/quickstart.sh
```

### SQLite path or permission issue

Check your configured DB path:

```bash
grep '^DATABASE_URL=' .env
```

It should be empty or start with `sqlite`, for example:

```env
DATABASE_URL=sqlite+aiosqlite:///~/.opentutor/data.db
```

If using Docker, the DB file is stored in the `sqlite_data` named volume.

### Unexpected non-SQLite database error in local mode

This usually means a stale non-SQLite `DATABASE_URL` is still configured.
Set it back to SQLite in `.env`, then restart the stack.

---

## LLM / AI Issues

### AI features return "mock" or placeholder responses

No LLM provider is configured. Add at least one API key to `.env`:

```bash
OPENAI_API_KEY=sk-...
# or
ANTHROPIC_API_KEY=sk-ant-...
# or use Ollama (free): see README "Using Ollama" section
```

Then restart the API:

```bash
# Docker
docker compose restart api

# Manual
# Stop and re-run: uvicorn main:app --reload
```

### "No LLM provider configured" error in logs

Same as above — add an API key or configure Ollama. If you set `LLM_REQUIRED=true`, the API will log an error but continue running with degraded AI features.

### Ollama: "connection refused" or timeout

```bash
# Check if Ollama is running
curl http://localhost:11434/api/version

# If not running, start it
ollama serve

# Check available models
ollama list

# Docker: make sure you're using the right URL
# In .env: OLLAMA_BASE_URL=http://host.docker.internal:11434
```

### Chat responses are slow

- **Cloud LLM:** Normal for large models (GPT-4o, Claude Opus). Try switching to a smaller model (gpt-4o-mini, claude-haiku).
- **Ollama:** Depends on your hardware. 16 GB+ RAM recommended. Try smaller models like `qwen2.5:1.5b`.
- **DeepSeek:** Their API can be slow during peak hours.

---

## Frontend Issues

### Blank page at localhost:3001

```bash
# Docker — check web container
docker compose logs web --tail 20

# Manual — check if dev server is running
cd apps/web && npm run dev

# Check if API is reachable from the frontend
curl http://localhost:8000/api/health
```

### "Failed to fetch" errors in browser console

The frontend can't reach the API. Check:

1. API is running on port 8000: `curl http://localhost:8000/api/health`
2. CORS is configured: check `CORS_ORIGINS` in `.env` includes `http://localhost:3001`
3. If using different ports, update `NEXT_PUBLIC_API_URL` in your `.env`

### npm install fails

```bash
# Clear cache and retry
rm -rf apps/web/node_modules apps/web/.next
cd apps/web && npm install

# If you see Python/node-gyp errors, you may need:
# macOS: xcode-select --install
# Ubuntu: sudo apt install build-essential
```

---

## Python / Backend Issues

### "Python 3.11 required" error

OpenTutor requires Python 3.11 specifically (3.12+ may work but 3.14 breaks tiktoken).

```bash
# macOS
brew install python@3.11
# Use the specific version:
python3.11 -m venv apps/api/.venv

# Ubuntu
sudo apt install python3.11 python3.11-venv

# pyenv (any platform)
pyenv install 3.11
pyenv local 3.11
```

### pip install fails on dependency build

OpenTutor local mode is SQLite-only. Usually this means a system build toolchain issue:

```bash
# macOS
xcode-select --install

# Ubuntu
sudo apt install build-essential python3-dev

# Windows
# Install "Microsoft C++ Build Tools" if wheels are unavailable
```

---

## Windows-Specific Issues

### "python3" or "python3.11" not recognized

Windows uses `python` (not `python3`) and the `py` launcher:

```powershell
# Check available Python versions
py --list

# Use Python 3.11 specifically
py -3.11 --version

# Create venv with specific version
py -3.11 -m venv apps\api\.venv
```

### PowerShell execution policy blocks quickstart.ps1

```powershell
# Allow scripts for current session only
Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass

# Or run directly with bypass
powershell -ExecutionPolicy Bypass -File scripts\quickstart.ps1
```

### SQLite file is locked or not writable (Windows)

```powershell
# Check current DB URL
Select-String -Path .env -Pattern '^DATABASE_URL='

# Ensure the parent directory exists and is writable
New-Item -ItemType Directory -Force -Path "$HOME\\.opentutor" | Out-Null
```

### Docker Desktop: "docker.sock" not found

Docker Desktop on Windows uses a named pipe instead of a Unix socket. Set in `.env`:

```
DOCKER_SOCK=//./pipe/docker_engine
```

Or avoid the issue entirely by using process-based sandbox:

```
CODE_SANDBOX_BACKEND=process
```

### npm install fails with node-gyp errors

Install the Windows build tools:

```powershell
# Run PowerShell as Administrator
npm install --global windows-build-tools
# Or install Visual Studio Build Tools from https://visualstudio.microsoft.com/visual-cpp-build-tools/
```

---

## Still Stuck?

1. Check the full logs: `docker compose logs` or `docker compose logs api`
2. Run the preflight check: `bash scripts/dev_local.sh preflight`
3. Open an issue at [github.com/zijinz456/OpenTutor/issues](https://github.com/zijinz456/OpenTutor/issues)

> 本 fork 的日志不在这里：后端 `/www/wwwlogs/python/OpenTutor-API/error.log`，
> 前端 `/www/wwwlogs/nodejs/opentutor-web.log`（见 `docs/ops/DEPLOY.md` §0）。

---

## 本 fork 真实踩过的坑

上游这份文档里没有，但在这台机器上真的发生过（编号对应 `docs/handoff/HANDOFF.md` §6 的 M10 表）。

### 手动上传文件 500，但 Obsidian 同步正常

日志特征：`Unhandled error: [Errno 13] Permission denied: 'uploads/<hash>_<name>'`。

**根因**：`settings.upload_dir` 默认 `./uploads`（仓库内相对路径），每次发版 `chown -R dsh:dsh <repo>`
会把它变成 `dsh:dsh`，而 API 以 `www` 运行 → 写不进去。**markdown 推送不受影响**（只写库不落文件），
所以现象是「同步好用、手动上传必挂」。

**修法**：上传目录搬出仓库 —— 面板项目 34 的 `env_list` 加 `UPLOAD_DIR=/home/www/.opentutor/uploads`（`www:www 750`）。
**规则：任何「进程要写的路径」都不许放在仓库里**，否则必然被发版的 chown 打掉。（M10-15）

### 4 个测试在 Windows 上因 GBK 解码失败

`test_optimization_features.py::TestTeachingAgentPrompt` ×4 报 `UnicodeDecodeError: 'gbk' codec`。
根因是 `services/agent/agents/prompts.py` 用了 `md_path.read_text()` 而**没写 `encoding="utf-8"`**（M10-12）。
Linux CI 默认 UTF-8 所以上游一直没发现。会动上游文件，暂时只记录不修；判断基线时把这 4 个算作预期失败。

### `next build` 在构建期卡住 / 报 `EAI_AGAIN`

`app/layout.tsx` 用 `next/font/google` 拉 `Space_Grotesk`，**build 时会真去 `fonts.googleapis.com` 下载**，
这台机器访问不了 Google。`next dev` 只是宽限（回退系统字体），所以「dev 能跑」不能证明「能发版」。（M10-14）

### `npm run build` 报 esbuild / unrs-resolver postinstall 被拦

npm 11 的 `allowScripts` 把二进制下载的 postinstall 挡了。dev 走 Turbopack 没事，**生产构建前必须先解决**（M10-4）。
先在仓库内设 `export npm_config_cache=<repo>/.npm-cache`，否则还会撞面板 cache 的 root 权限问题（M10-6）。

### 页面能开但所有数据请求 500

`NEXT_PUBLIC_API_URL` 是**构建期烧进产物**的（`next.config.ts` 用它生成 `rewrites` 目标和 CSP `connect-src`）。
改了后端端口没重建前端，就会变成这样。见 `docs/ops/DEPLOY.md` §0.0 的警告。

### 端口对不上

本机开发：后端 `8000`、前端 `3001`。线上：后端 `8008`、前端 `3003`（面板当时因为 8000/3001 被占而跳开）。
别拿一个环境的现象去套另一个。
