# OpenTutor 本地代码练习 CLI (`otp`)

零第三方依赖（仅需 Python 3.10+ 标准库），用于将 OpenTutor 网页端的编程题拉取到本地 IDE 编写与运行，并将代码与本地执行证据回填至错题本、FSRS 与概念掌握度。

> 前置要求：服务端需开启 `AUTH_ENABLED=true`（生产环境默认开启）。

## 3 步上手

### 1. 设备配对（一次性，不存密码）
打开 OpenTutor 网页端 **设置 → 设备配对与长期令牌**，点击「生成配对码」，然后在终端运行：

```bash
python tools/otp_cli/otp.py pair https://study.rudiusfx.cn <你的配对码> --name my-laptop
```

长期设备令牌（`ot_dev_...`）将保存到 `~/.opentutor/cli.json`（可在设置页随时吊销）。

### 2. 按题码拉题到本地
在网页端编程题卡片点击「获取题码 / 复制命令」，在终端运行：

```bash
python tools/otp_cli/otp.py do CD-7K3M9X
```

会在当前目录生成 `otp_CD-7K3M9X/`，包含 `PROBLEM.md`、`solution.<ext>`、`README.md` 与 `.otp.json`。

### 3. 本地运行并回填结果
```bash
# 方式 A：自动运行本地测试命令并回填执行证据（判分阶段零 LLM 消耗）
python tools/otp_cli/otp.py submit CD-7K3M9X --test "pytest -q"

# 方式 B：手动填写本地测试通过数
python tools/otp_cli/otp.py submit CD-7K3M9X --passed 3 --total 3

# 方式 C：仅提交代码，由服务端 LLM 判分
python tools/otp_cli/otp.py submit CD-7K3M9X
```
