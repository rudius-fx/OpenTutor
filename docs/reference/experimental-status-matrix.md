# 实验集成状态矩阵

> **2026-12-11 重写。** 上一版（v2026-03-10）把 `loom` / `lector` 标成 `active`，与代码和线上实际**相反**。
> 现在这份以**运行时取值**为准，并说明状态是算出来的。

## 状态是算出来的，不是写死的

`apps/api/services/experiments/status_matrix.py::get_integration_status_matrix()` 直接读 `settings`：
对应开关为真 → `active`，否则 `dormant`。**同一份代码在不同环境变量下结论不同**，所以任何"快照式"状态表都会过期。

## 本 fork 的实际取值（2026-12-19 核对）

| 集成 | 开关（`apps/api/config.py`） | 源码默认 | 线上 `/api/features` |
|---|---|---|---|
| `loom`（知识图谱 / 遗忘预测） | `ENABLE_EXPERIMENTAL_LOOM`（**v0.14.0 已与 M1b/M1c 合并转正**） | `True` | `true`（正式功能，不再门控） |
| `lector` | `ENABLE_EXPERIMENTAL_LECTOR` | `False` | `false` |
| `cat_pretest` | `ENABLE_EXPERIMENTAL_CAT` | `False` | `false` |
| `browser` | `ENABLE_EXPERIMENTAL_BROWSER` | `False` | `false` |
| `vision` | `ENABLE_EXPERIMENTAL_VISION` | `False` | `false` |
| `notion_export` | `ENABLE_EXPERIMENTAL_NOTION_EXPORT` | `False` | `false` |

**结论：除 `loom` 已于 `v0.14.0` 合并转正为正式功能（默认 `True`）外，其余 5 个实验开关均保持 `dormant`（默认 `False`）。**

- 核实命令（唯一的运行时真话）：`curl -s https://study.rudiusfx.cn/api/features`
- 要启用：给 API 项目（宝塔 id 34）的 `env_list` 加 `ENABLE_EXPERIMENTAL_<NAME>=true`，重启后端，再用上面那条 curl 核对
- `/api/health` 的 `features` 字段**只暴露** `voice_enabled`，别拿它当实验开关的状态

## 这些开关**不代表功能可用**

开关打开只等于"模块被注册进来"。这个上游仓库的普遍现象是**覆盖率高于可用性** ——
有大量「看起来实现了、实际跑不通」的模块（见 `docs/handoff/HANDOFF.md` §10）。
要判断某个实验功能能不能用，只有一条路：**打开开关，真跑一次**，别读表下结论。

## 上游原文（v2026-03-10，仅作对照，**不要照抄**）

| 集成 | 上游标注 | 上游写的 runtime 行为 | Owner |
|---|---|---|---|
| `loom` | `active` | mastery graph + cross-course linking scheduler jobs | learning_science |
| `lector` | `active` | heartbeat review reminders | learning_science |
| `notion_export` | `dormant` | 有工具，但被 `ENABLE_EXPERIMENTAL_NOTION_EXPORT` 挡住 | integrations |
| `cat_pretest` | `active` / `dormant` | CAT 自适应诊断前测 | diagnosis |
| `browser` | `active` / `dormant` | web_search agent 工具的浏览器自动化 | agent_tools |
| `vision` | `active` / `dormant` | 视觉 / LaTeX OCR | agent_tools |

上游那版的"软删除策略"仍然有效：

1. `dormant` 的集成保持接线，只由显式设置项门控。
2. `active` 的集成必须有一个真实的运行时入口（scheduler / tool 注册）。
3. 已移除的集成应当从矩阵里删掉，不要留占位。
