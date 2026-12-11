# Bug Triage and SLA (Public Beta)

> ⚠️ **这份 SLA 对本 fork 不适用**：它是上游**公测渠道**的承诺（响应时限、值班轮次、issue 标签），
> 而现在这台机器是**单用户自用**，没有外部用户、没有值班、没有 issue 队列。
>
> **仍然有用的部分**：下面的 `P0–P3` 严重度定义。修 bug 时按它排优先级是合理的
> （`P0` = 核心学习流程断了或丢数据；`P1` = 主要功能坏了且没有绕过办法）。
>
> 响应时限（4 小时 / 1 工作日内……）**不要当承诺**，那是一个人来维护一个公测产品时的排期，不是这台机器的约束。

This SLA is for the **local single-user public beta** channel.

## Severity Levels

| Severity | Definition | Example |
|---|---|---|
| `P0` | Core learning flow blocked or data-loss/security risk | Chat hard-crash, startup unusable, destructive data corruption |
| `P1` | Major feature broken with no clean workaround | Upload or review pipeline consistently fails |
| `P2` | Partial degradation with workaround | Intermittent UI failure or non-critical API regression |
| `P3` | Minor bug or polish issue | Copy mismatch, visual alignment, low-impact edge case |

## Response Targets

| Severity | Triage Start | First Mitigation/Plan | Resolution Target |
|---|---|---|---|
| `P0` | within 4 hours | within 8 hours | hotfix or rollback within 24 hours |
| `P1` | within 1 business day | within 2 business days | fix in current beta cycle |
| `P2` | within 3 business days | within 5 business days | prioritize by impact and cluster |
| `P3` | weekly triage batch | backlog decision in weekly review | best-effort |

## Triage Rules

1. Every issue gets a severity label (`P0`-`P3`) and one owner.
2. Reproducible steps + environment are required before severity lock.
3. `P0` opens a hotfix branch immediately; if unresolved in 2 hours, rollback decision is mandatory.
4. `P1`+ require a linked regression test or explicit contract-update note in the fix PR.
5. Reopened bugs are escalated by one severity level by default.

## Issue Labels

- `bug`
- `needs-triage`
- `P0`, `P1`, `P2`, `P3`
- `regression` (if previously working)

## Daily Beta Triage Cadence

- 1x daily async triage pass for new issues
- 1x daily update to open `P0`/`P1` threads
- Weekly backlog review for `P2`/`P3`
