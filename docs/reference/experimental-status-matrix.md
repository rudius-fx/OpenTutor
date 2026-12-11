# Experimental Integration Status Matrix (v2026-03-10)

> **本 fork 的实际取值（2026-12-11 核对）**：`apps/api/config.py` 中
> `enable_experimental_loom` 与 `enable_experimental_lector` **默认均为 `false`**，
> 且本仓库的 `loom_mastery` 是一次性抽取器（skip-if-exists），不能当长期图构建器用。
> 下表里的 `active` 描述的是上游默认形态，不是本机部署现状。

## Current States

| Integration | State | Runtime Behavior | Owner |
|---|---|---|---|
| `loom` | `active` | Used by mastery graph + cross-course linking scheduler jobs | learning_science |
| `lector` | `active` | Used by heartbeat review reminders | learning_science |
| `notion_export` | `dormant` | Tool exists but is gated by `ENABLE_EXPERIMENTAL_NOTION_EXPORT` | integrations |
| `cat_pretest` | `active` / `dormant` | CAT adaptive diagnostic pretest behind `ENABLE_EXPERIMENTAL_CAT` | diagnosis |
| `browser` | `active` / `dormant` | Browser automation tool behind `ENABLE_EXPERIMENTAL_BROWSER` | agent_tools |
| `vision` | `active` / `dormant` | Vision / LaTeX OCR service behind `ENABLE_EXPERIMENTAL_VISION` | agent_tools |

## Soft-Delete Policy

1. `dormant` integrations stay wired but feature-gated behind explicit settings.
2. Active integrations must have a live runtime entrypoint or scheduler/tool registration.
3. Removed integrations should be deleted from this matrix instead of left as placeholders.
