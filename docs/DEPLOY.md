# 部署与发版

> 目标形态：宝塔 Nginx（80/443，HTTPS）→ `127.0.0.1:3001`（`next start`）
> → rewrites `/api/*` → `127.0.0.1:8000`（uvicorn）。
> **只有 3001 需要反代**，8000 永不出现在浏览器侧。

## 0. 一次性准备

| 项 | 值 |
|---|---|
| 代码 | `/home/dsh/OpenTutor` |
| Python | `apps/api/.venv`（Python 3.12） |
| Node | 系统 node（v24） |
| 数据库 | `~/.opentutor/data.db`（**不在仓库里**） |
| 备份 | `~/opentutor-backups/` |

## 1. 宝塔里建两个项目

**Python 项目** → 目录 `/home/dsh/OpenTutor/apps/api`

```
启动方式：自定义命令
命令：.venv/bin/python -m uvicorn main:app --host 127.0.0.1 --port 8000
```

**Node 项目** → 目录 `/home/dsh/OpenTutor/apps/web`

```
启动命令：npm start -- --port 3001 --hostname 127.0.0.1
```

依赖安装那一步如果面板要跑 `npm install`，先设置：

```bash
export npm_config_cache=/home/dsh/OpenTutor/.npm-cache
```

否则会撞上 `/www/server/nodejs/cache` 的 root 权限问题。

**注意顺序**：Node 项目依赖 `next build` 的产物。第一次建项目前先手动跑一次
`cd apps/web && npm run build`，否则 `next start` 找不到 `.next` 会直接退出。

## 2. 配置重启钩子

```bash
cp deploy/selfhost/services.env.example deploy/selfhost/services.env
# 编辑：填入在 dsh 用户下能直接执行的重启命令
bash deploy/selfhost/restart.sh check
```

**如果宝塔的项目是 root 的 systemd 单元**，普通用户 `systemctl restart` 会要密码。
那就把命令留空 —— 发版时脚本会停下来等你在面板点「重启」，然后继续做健康检查：

```
── 需要手动重启 ──
宝塔面板 → 网站 → Python项目 / Node项目 → 分别点「重启」
完成后按回车…
```

`services.env` 已在 `.gitignore` 里，每台机器一份。

## 3. 发版

```bash
scripts/release.sh v0.1.1
```

它依次做：

1. 预检（工作区干净、tag 存在）
2. **备份数据库**（`sqlite3 .backup`，WAL 下不能用 `cp`）
3. `git switch --detach <tag>`
4. 依赖清单有变化才装
5. **构建到 `.next-new`**，正在服务的 `.next` 不受影响
6. 原子切换 `.next-new` → `.next`
7. 调 `restart.sh` 重启
8. 健康检查 `/api/health`、`/`、`/api/today`（401 也算通过——证明代理通到后端且鉴权开着）
9. 任一步失败 → 自动回到发版前的提交、重建、重启

先看计划不动手：

```bash
scripts/release.sh v0.1.1 --dry-run
```

## 4. 回滚

回滚和发版是同一条命令：

```bash
scripts/release.sh v0.1.0
```

**数据库不会回滚**。原因：schema 升级是前向的（`services/sqlite_migrations.py`），
而每次升级前应用自己会先备份到库文件旁的 `backups/`。真要连数据一起回退，
用 `~/opentutor-backups/data-<时间>-pre-<tag>.db` 覆盖回去，再重启。

## 5. GitHub 不通的时候发版

这台机器出网会断（`SSL_ERROR_SYSCALL`）。本地有网时打一个 bundle：

```bash
# 本地
git bundle create /tmp/opentutor-v0.1.1.bundle v0.1.1
# 传到服务器 /home/dsh/

# 服务器
scripts/release.sh v0.1.1 --bundle /home/dsh/opentutor-v0.1.1.bundle
```

bundle 里带着 tag，所以断网时回滚同样可用。

## 6. 打 tag 的规矩

- 只有**验证过能跑**的提交才打 tag，`v主.次.修订`
- 打之前跑一遍：`pytest tests -q --no-cov --deselect <那 5 个具名 nodecase>`
  和 `cd apps/web && npx tsc --noEmit && npx vitest run`
- 打完 `git push origin <tag>`（否则服务器上 `git fetch --tags` 取不到）

## 7. 已知限制

| 限制 | 说明 |
|---|---|
| 无零停机 | 切换 + 重启期间约 3–10 秒访问中断 |
| 数据库不回滚 | 见第 4 节 |
| 前端首次构建慢 | 2 核机器约 1–3 分钟，期间旧站点正常服务 |
| 进程存活依赖宝塔 | 面板里的项目必须开机自启，否则重启机器后站点 502 |
| 无 Docker | 上游 compose 声明 5G 内存，这台机器 3.6G 跑不起来 |
