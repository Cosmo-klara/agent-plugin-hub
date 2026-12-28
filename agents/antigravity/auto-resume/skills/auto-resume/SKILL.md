---
name: auto-resume
description: >-
  Manage two core workflows for Antigravity conversations: (1) user-scheduled
  in-place conversation resume (including proactive low-quota recommendation at
  quota reset time + 3 minutes), and (2) automatic resumption of conversations
  stopped due to 5-hour quota exhaustion. Automatically excludes archived conversations.
---

# Auto Resume 续跑助手使用指南

围绕两大核心场景（始终自动跳过已归档会话）：

## 场景一：用户自己设定定时续跑（含低额度推荐「刷新后 +3 分钟」）

- **快没额度时（如剩余 3%）**：用户提到额度即将耗尽及刷新时间（如 `04:20`、`2小时15分钟后`、`剩余3% 1:40 PM刷新`），调用 `schedule_resume` 并直接传 `quota_reset_at="<刷新时间原文>"`：插件会自动识别刷新时刻并默认排程在 **刷新后 +3 分钟**（`reset_buffer_sec=180`）在原会话自动继续。
- **普通单次/重复定时**：调用 `schedule_resume`，传入 `delay_minutes`、`run_at` 或 `cron_expr`，`conversation_id` 留空即可自动绑定当前原会话。

## 场景二：5h 额度已经用完，自动安排续跑

- 插件自动捕获未归档会话的 5h 额度耗尽中断：若报错含刷新时间，自动定在 **刷新后 +3 分钟**；若不含刷新时间，按默认 15 分钟间隔温和探测，用户也可通过 `manage_quota_resume(action="reschedule", run_at=...)` 补填精准刷新时间。
- 若会话被归档或用户手动取消运行，自动取消对应续跑任务，避免打扰。
