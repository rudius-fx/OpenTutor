# 部署与发版

> 目标形态：宝塔 Nginx（80/443，HTTPS）→ 前端端口（`next start`）
> → rewrites `/api/*` → 后端端口（uvicorn）。
> 浏览器只碰前端端口，后端端口永不出现在浏览器侧。

## 0.0 这台机器的实际值（2026-12-08 起）

| 项 | 值 | 备注 |
|---|---|---|
| 后端端口 | **8008** | 面板当时因为 8000 被占，自动跳到了 8008 |
| 前端端口 | **3003** | 同上 |
| 进程运行用户 | **`www`** | 宝塔默认站点用户；改成 `dsh` 起不来 |
| `/home/dsh` 权限 | **`drwx-----x`（711）** | **必须是 711**。`www` 靠「可穿越不可列目录」读代码；chmod 成 700 站点立刻挂，报错只有 `Permission denied` |
| `NEXT_PUBLIC_API_URL` | `http://127.0.0.1:8008/api` | **构建时烧进产物**，端口变了必须重建前端 |
| 域名 | **`study.rudiusfx.cn`** → `122.51.13.231` | 已备案，80 → 443 301 |
| 证书 | TrustAsia LiteSSL RSA CA 2025，**90 天自动续签** | 续期走 **80 端口**的 `/.well-known`，不受 443 白名单影响 |
| 访问控制 | 应用层鉴权**已打开**（`AUTH_ENABLED=true`）；nginx IP 白名单**已注释撤除** | 2026-12-19 实查 `study.rudiusfx.cn.conf`：`allow`/`deny` 已注释；由登录鉴权与访客总开关控制访问 |
| SSH | **端口 5419**，只有 `root` 能用密钥登录 | `dsh` 没有装密钥；22 端口是关的 |
| 服务重启 | `bash /root/opentutor-restart.sh`（root） | 面板守护进程重启**不会**带起这两个项目，见 §3.2 |

> ⚠️ **端口是构建期耦合的。** `next.config.ts` 用 `NEXT_PUBLIC_API_URL` 生成 `rewrites` 目标和 CSP
> `connect-src`，两处都在 `next build` 时写死。所以：
> 改后端端口 → 前端必须带新的 `NEXT_PUBLIC_API_URL` 重新构建，否则页面能开、**所有数据请求 500**。
> 想彻底解耦就改成 nginx 直接转 `/api/`，见第 8 节。

所有端口都可以用环境变量覆盖（`release.sh` 和健康检查会跟着走）：

```bash
export OPENTUTOR_API_PORT=8008
export OPENTUTOR_WEB_PORT=3003
```

## 0.1 线上现状与部署债（2026-12-22 核对）

> 这一节原来在 `docs/handoff/HANDOFF.md` §11，2026-12-11 拆出来并合并了两段重复的「部署债」。

| 项 | 值 |
|---|---|
| 线上代码 | **`v0.42.0`**（多用户核心底座、三档注册与邀请码、三档课程可见性、公开课零污染独立云端进度、用户级闪卡 FSRS 与个人私有章节笔记已上线；`main` 与线上保持同步） |
| 数据库 Schema | SQLite revision **`sqlite_20261222_01`**（`migration_required=false`；新增 `users.role`、`courses.visibility`、`problem_srs.review_suspended` 及 `system_settings`、`invite_codes`、`user_flashcard_srs` 三张表，部署前已手工备份至 `/root/backups/`） |
| 判定依据 | 线上 `/api/health`：`schema=ready`、`migration_current_revisions=["sqlite_20261222_01"]`、`auth_enabled=true`、`llm_status=ready`（deepseek）、`local_beta_ready=true` |
| ⚠️ 版本号陷阱 | `/api/health` 里的 `version: 0.1.0` 是代码里的常量，**不代表发版 tag**，别拿它对版本 |
| 进程托管 | 宝塔项目 33（Node :3003）/ 34（Python :8008），运行用户 **`www`**；重启见 §3.2 |
| 代码目录属主 | **`dsh:dsh`**，`/home/dsh` 是 **711**，`apps/api/.env` 必须保持 **`www:www 600`**。构建前如有目录属主漂移需先 `chown -R dsh:dsh`（不可递归覆盖 `.env`） |
| 数据库 | `/home/www/.opentutor/data.db`（在 `www` 家目录下，**不在仓库里**；动 schema 发版前必须先备份至 `/root/backups/`） |
| 已知事故 | 宝塔曾用 **pnpm** 装过依赖：旧 `bt-pnpm-drift-*` 已收起且 2026-12-22 临时 `partial-pull-v0400` stash 已清理，面板已切回 **npm** |

> ℹ️ 当前 `main` 的 `REVISION`（`sqlite_20261222_01`）已与线上对齐，常规发版不触发 schema 迁移。后续若推进新 revision（如 `v0.43.0` BYOK），部署前务必先备份 `/home/www/.opentutor/data.db`。

**下次推服务器的顺序**

1. 拉代码，`git log --oneline -3` 对上要发的 tag
2. 依赖没变就不用重装（看 `requirements-core.txt` / `package.json`）
3. `OPENTUTOR_API_PORT=8008 OPENTUTOR_WEB_PORT=3003 scripts/release.sh <tag>`
4. `bash /root/opentutor-restart.sh`（root 身份，见 §3.2）
5. 验证：`/api/health` 200、`migration_required=false`、`/api/today` 200
6. 动过 schema 的版本额外确认 `migration_current_revisions` 已前进，再核对表行数没少

**部署债（2026-12-19 线上实查更新）**

- [x] Nginx 直接反代 `/api/` 至 `127.0.0.1:8008`（实查 `study.rudiusfx.cn.conf` L92–93 已配置完成）
- [x] 两个宝塔项目的开机自启均已开启（实查 `site.db` 与 `project_daemon.py`：`OpenTutor-API` `auto_run=True`，`OpenTutor` Node 项目 `is_power_on=1`）
- [x] Nginx IP 白名单已注释撤除（实查 `study.rudiusfx.cn.conf` L114–116），由应用层鉴权与访客开关控制访问
- [ ] `.next` 覆盖构建与重启之间有 3–10 秒 500/502（见 §7 已知限制；单人自用可接受，暂不做蓝绿双端口改造）

## 0. 一次性准备

| 项 | 值 |
|---|---|
| 代码 | `/home/dsh/OpenTutor` |
| Python | `apps/api/.venv`（Python 3.12） |
| Node | 系统 node（v24） |
| 数据库 | `~/.opentutor/data.db`（**不在仓库里**） |
| 备份 | `~/opentutor-backups/` |

## 1. 宝塔里建两个项目

**Python 项目** → 目录 `/home/dsh/OpenTutor/apps/api`，运行用户 `www`

```
启动方式：自定义命令
命令：.venv/bin/python -m uvicorn main:app --host 127.0.0.1 --port 8008
```

**Node 项目** → 目录 `/home/dsh/OpenTutor/apps/web`，运行用户 `www`

```
启动命令：npm start -- --port 3003 --hostname 127.0.0.1
```

环境变量（面板的「环境变量」框里填）：

```
NEXT_PUBLIC_API_URL=http://127.0.0.1:8008/api
NODE_OPTIONS=--max-old-space-size=1024
npm_config_cache=/home/dsh/OpenTutor/.npm-cache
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

## 3.1 v0.2.0 上线清单（登录页 + i18n）

标签：`v0.2.0`（`a5da3b6`）。代码来自 GitHub，不必打 bundle。

**0. 先看不动手**

```bash
cd /home/dsh/OpenTutor
git fetch origin --tags
git tag -l 'v0.2.*'                                  # 应能看到 v0.2.0
git merge-base --is-ancestor HEAD v0.2.0 && echo OK   # OK = 可以快进
OPENTUTOR_API_PORT=8008 OPENTUTOR_WEB_PORT=3003 scripts/release.sh v0.2.0 --dry-run
```

**1. 发版**（非交互环境先写占位 `services.env`，见 §3.2）

```bash
cd /home/dsh/OpenTutor
OPENTUTOR_API_PORT=8008 OPENTUTOR_WEB_PORT=3003 scripts/release.sh v0.2.0
bash /root/opentutor-restart.sh          # root 身份，真正让新代码跑起来
```

**2. 自检**（都在服务器上跑）

```bash
curl -s -o /dev/null -w 'health   %{http_code}\n' http://127.0.0.1:8008/api/health
curl -s -o /dev/null -w 'web      %{http_code}\n' http://127.0.0.1:3003/
curl -s -o /dev/null -w 'auth     %{http_code}\n' http://127.0.0.1:8008/api/auth/status
curl -s -o /dev/null -w 'login503 %{http_code}\n' -X POST http://127.0.0.1:8008/api/auth/login \
  -H 'Content-Type: application/json' -d '{"email":"a@b.co","password":"x"}'
curl -s http://127.0.0.1:8008/api/today | head -c 120; echo
```

期望：`200 / 200 / 200 / 503`，`/api/today` 有 JSON。
`login503` 是**对的** —— 还没开鉴权，登录端点明确回 503 而不是 404。

**3. 外侧确认**（浏览器 / 你自己的机器）

- `https://study.rudiusfx.cn/` 正常
- `https://study.rudiusfx.cn/login` 会**跳回首页**（鉴权关着，没有可登录的东西）

到这里就等于旧功能 + 登录页代码上线了，行为与发版前一致；
真正开始用登录页，走 §7.1。

## 3.2 重启服务（这部分以前写错了，以这节为准）

**`systemctl restart bt` 不会重启这两个项目。** 2026-12-08 实测：面板守护进程重启了，
两个进程的 PID 和运行时长都没变。原因在面板的库里写着：

| 项目 | 关键字段 | 含义 |
|---|---|---|
| `OpenTutor`（Node，`site.db:33`） | `project_script: npm start -- --port 3003 --hostname 127.0.0.1`、`run_user: www` | 端口/用户/命令 |
| `OpenTutor-API`（Python，`site.db:34`） | `auto_run: false`、`start_sh: .venv/bin/python -m uvicorn main:app --host 127.0.0.1 --port 8008` | **不会跟着面板起来** |

`bt.service` 的 `KillMode=process` 只杀主进程，项目进程不是它的子进程管理者，
所以面板重启对它们等于没发生。

**可靠的重启方式：服务器上有一条现成脚本**（2026-12-08 装好并验证过）：

```bash
bash /root/opentutor-restart.sh    # 以 root 执行，停 8008/3003 再按面板的方式起回来
```

它会按上面表格里的命令、以 `www` 身份重启，并等到两个端口都返回 200 才结束。
发版流程因此变成：

```bash
# 1) 发版（dsh 身份，构建+切换产物）
cd /home/dsh/OpenTutor && OPENTUTOR_API_PORT=8008 OPENTUTOR_WEB_PORT=3003 scripts/release.sh v0.2.0
# 2) 重启（root 身份）
bash /root/opentutor-restart.sh
# 3) 自检
curl -s -o /dev/null -w '%{http_code}\n' http://127.0.0.1:8008/api/health
curl -s -o /dev/null -w '%{http_code}\n' http://127.0.0.1:3003/
```

`release.sh` 末尾的「按回车继续」那一步在没有 `services.env` 时会直接失败退出（非交互环境），
所以非交互发版时给 `deploy/selfhost/services.env` 写两行 `API_RESTART="true"` / `WEB_RESTART="true"`
占位，发完再删掉 —— 真正的重启交给第 2 步。

## 4. 回滚

回滚和发版是同一条命令，**之后同样要跑重启脚本**：

```bash
cd /home/dsh/OpenTutor
OPENTUTOR_API_PORT=8008 OPENTUTOR_WEB_PORT=3003 scripts/release.sh <旧tag>
bash /root/opentutor-restart.sh
```

`release.sh` 每次都会打印上一个版本，例如 v0.2.0 的日志里写着
`previous: v0.1.3-1-g1efa9c7 (1efa9c7)`，直接拿它回滚。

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
| 进程存活与开机自启 | 2026-12-19 实查：`OpenTutor-API`（`auto_run=True`）与 `OpenTutor`（`is_power_on=1`）均已纳入宝塔 `project_daemon.py` 开机自启；日常手动重启仍使用 `/root/opentutor-restart.sh` |
| 无 Docker | 上游 compose 声明 5G 内存，这台机器 3.6G 跑不起来 |
| 鉴权 | **已开启**（`AUTH_ENABLED=true`，`ENVIRONMENT=production`），登录页 `/login` 可用；nginx IP 白名单已注释撤除 |

## 7.1 开鉴权（登录页已经有了，随时可以切）

代码侧不需要再改，只需要给 **API 项目**加三个环境变量并重启：

```
AUTH_ENABLED=true
JWT_SECRET_KEY=<至少 32 字符，随机>          # 变了 = 所有人重新登录
ENCRYPTION_KEY=<Fernet key>                  # ENVIRONMENT 非 development 时必需
```

生成两个值：

```bash
python3 -c "import secrets; print(secrets.token_urlsafe(48))"
python3 -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
```

顺序不能反：

1. **先在 `ENVIRONMENT=development` + `AUTH_ENABLED=true` 下重启**，浏览器打开
   `https://study.rudiusfx.cn/login`，用你要用的邮箱注册。
   这一步会**收养**线上那个 `Local User`（id 不变，课程全在），不会多出第二个用户。
2. 确认登录后能看到原有课程，再把 `ENVIRONMENT` 改成 `production` 并加 `ENCRYPTION_KEY`。
3. 确认登录链路通了，**再**撤 nginx 的 IP 白名单 —— 那之后随便什么网络都能打开登录页，
   但没有密码进不去。

> ✅ **环境变量的唯一来源是宝塔项目记录（`OpenTutor-API` → 环境变量 / `env_list`）。**
>
> 宝塔启动这个项目时走的是自己生成的脚本：
>
> ```
> /www/server/python_project/vhost/scripts/OpenTutor-API_cmd.sh
>   → source /www/server/python_project/vhost/env/OpenTutor-API.env   ← 由 env_list 生成
>   → cd apps/api && nohup .venv/bin/python -m uvicorn main:app --host 127.0.0.1 --port 8008
>   → echo $! > /www/server/python_project/vhost/pids/OpenTutor-API.pid
> ```
>
> 所以在面板里改环境变量 = 生效，面板点重启 = 生效。**不要再写第二个 env 文件**
> （曾经有过 `/root/opentutor.env`，已废弃），否则两处不一致时会出现
> “面板重启后鉴权悄悄关了 / 所有人被登出”。

当前线上这五条（2026-12-11）：

```
AUTH_ENABLED=true
JWT_SECRET_KEY=<≥32 字符，改了等于踢掉所有会话>
ENVIRONMENT=production
ENCRYPTION_KEY=<Fernet key，44 字符>
UPLOAD_DIR=/home/www/.opentutor/uploads      # 必须！见下方说明
```

> ⚠️ **`UPLOAD_DIR` 必须在仓库之外。** 应用默认 `./uploads`（仓库内），而每次发版都会
> `chown -R dsh:dsh <repo>`（否则 dsh 无法构建）——于是上传目录变成 `dsh:755`，而 API 以
> `www` 运行，**文件上传必然 500**（日志里是 `[Errno 13] Permission denied: 'uploads/...'`）。
> markdown 推送不受影响，因为它只写数据库，所以故障表现是「Obsidian 同步正常、手动上传必挂」。
> 目录属主 `www:www`、权限 `750`。同类规则：**凡是进程要写的路径，都不要放在仓库里**。

生成 `ENCRYPTION_KEY` 必须用**项目 venv 的 python**，宿主机自带的 python3 没装 cryptography：

```bash
/home/dsh/OpenTutor/apps/api/.venv/bin/python \
  -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
```

改完 env 后的正确重启姿势（不要用面板的「重启」以外的野办法）：

```bash
# 面板点重启，或者：
bash /root/opentutor-restart.sh     # 它内部调的就是面板自己的启动脚本
```

`production` 打开后有两个可见效果：CSRF cookie 带 `Secure`（必须 HTTPS），
以及缺 `ENCRYPTION_KEY` 时进程直接启动失败（不会半开）→ 日志在
`/www/wwwlogs/python/OpenTutor-API/error.log`。

失败时的表现：页面能开、数据全空、控制台 401 —— 说明 token 没存住或
`JWT_SECRET_KEY` 在两次重启之间变了。清掉站点 localStorage 再登录一次。


## 8. 想解掉「改端口就要重建前端」的话

现在 `/api/*` 由 Next 的 rewrites 转发，目标在构建时写死。更干净的做法是让 nginx 直接分流：

```nginx
location /api/ {
    proxy_pass http://127.0.0.1:8008;
    proxy_set_header Host $host;
    proxy_set_header X-Real-IP $remote_addr;
    proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
    proxy_set_header X-Forwarded-Proto $scheme;
}

location / {
    proxy_pass http://127.0.0.1:3003;
    proxy_http_version 1.1;
    proxy_set_header Host $host;
    proxy_set_header X-Real-IP $remote_addr;
    proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
    proxy_set_header X-Forwarded-Proto $scheme;
}
```

这样前端产物**完全不需要知道后端端口**，后端换端口、重启、迁移都不用重建前端。
代价是 nginx 要配两条 location，并且 `next.config.ts` 里的 rewrites 会变成死代码（留着无害）。

改之前先确认：`NEXT_PUBLIC_API_URL` 那套已经不再被依赖（CSP 的 `connect-src` 里还残留着旧端口也无妨，
因为浏览器只发同源请求）。

## 9. 权限模型（决定：代码归 dsh，www 只读运行）

**为什么重要**：宝塔建项目时会把应用目录 `chown` 成 `www`。那一刻起 `dsh` 就**失去了写权限**，
`npm run build` 直接 `Permission denied` —— 发版能力被锁死，而且报错藏在构建日志里，看起来像"构建成功"。

约定：

| 对象 | 属主 | 权限 | 原因 |
|---|---|---|---|
| `/home/dsh` | dsh | **711** | `www` 能穿越、不能列目录。改成 700 站点立刻挂 |
| `/home/dsh/OpenTutor` 及子树 | **dsh:dsh** | 目录 755 / 文件 644，其他位至少 `rX` | dsh 能构建，www 能读 |
| `apps/api/.venv/bin/*` | dsh | 保持可执行 | 被 `chown` 覆盖时容易丢执行位 |

### 一次性修复

```bash
sudo chown -R dsh:dsh /home/dsh/OpenTutor
# o+rX：给其他人读权限；X 只对目录和"本来就可执行"的文件加执行位，
# 不会破坏 .venv/bin 里的可执行文件，也不会给普通文件乱加 +x
sudo chmod -R o+rX /home/dsh/OpenTutor
chmod 711 /home/dsh
# apps/api/.env 由运行用户 www 在设置页保存 LLM 配置时写入，必须归 www 且仅本人可读写
if [ -f /home/dsh/OpenTutor/apps/api/.env ]; then
  sudo chown www:www /home/dsh/OpenTutor/apps/api/.env
  sudo chmod 600 /home/dsh/OpenTutor/apps/api/.env
fi
```

### 验证

```bash
ls -ld /home/dsh                       # 期望 drwx--x--x
test -w /home/dsh/OpenTutor/apps/web && echo 'dsh can build'
sudo -u www test -r /home/dsh/OpenTutor/apps/web/.next/BUILD_ID && echo 'www can read'
```

### 已知会反复发生的事

**在宝塔面板里编辑那个项目，可能又把属主改回 `www`。** 每次改完面板项目后，如果
`test -w /home/dsh/OpenTutor/apps/web` 失败，就重跑一次上面的 `chown -R`。

长期解法（如果冲突频繁）：建一个共享组，仓库 `chgrp` 到该组 + `chmod -R g+w`，
把 `dsh` 和 `www` 都加进去。代价是要动 `/etc/group`，而且宝塔仍可能改属组。
