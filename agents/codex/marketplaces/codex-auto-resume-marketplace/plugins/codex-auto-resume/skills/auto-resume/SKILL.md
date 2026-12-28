---
name: auto-resume
description: Arrange safe one-shot automatic continuation in the existing Codex chat after the five-hour usage allowance renews. Use for quota reset, waiting overnight, resuming an interrupted task or when explicitly invoked.
---

# Auto Resume

In the target original Codex chat, read its exact thread identity, live model, reasoning effort, latest task status, account usage (both five-hour and weekly windows) and local time with available native tools. Don't infer quota from historical messages. Persistent is only one example: preserve whichever model, effort, service tier, permissions, and other settings the selected chat already uses. Do not force Persistent, High, or any particular model. Omit configuration overrides when scheduling or sending. If the live configuration has changed unexpectedly since authorization, stop and report rather than changing it back. Do not change the model, Persistent mode, workspace or permissions.

With the user's permission, create or update a native one-shot heartbeat in the CURRENT original chat at the confirmed natural reset time plus three minutes or the user's explicit time. Do not use a standalone cron, a separate conversation, manually edit an automation database, redeem resets, buy credit or switch providers. If weekly allowance is exhausted, do not schedule a premature resume. If single-run scheduling isn't available, explain and stop rather than creating perpetual repeats. Verify the saved schedule and target. Keep the local host and Codex app running.

Save a durable prompt containing the outstanding work, exact context and constraints: continue only if not already completed or advanced and the user hasn't cancelled; preserve model, effort (particularly Persistent), sandbox and existing requirements; report verified outcomes and stop after this run. If still quota-blocked, don't consume paid credit or schedule unlimited retries. Never claim starting work merely because the schedule was created.

If the target is not the current chat or the desktop scheduler is unavailable, do not send via an invented interface. The Windows standalone panel and scripts/desktop_resume.py offer an independent fallback after a hard quota stop. Its short-lived App Server observer is read-only; it must never load, resume, or start a thread. After validating the exact failed turn and both usage windows, the background worker uses the official codex queue command with no model or configuration override, optionally opens the exact original chat via a native deep link, and checks for the marked user input in a new turn. An accepted queue is not proof of start. Use this only with explicit user permission; never silently substitute the old proxy-only script or an unverified endpoint. If quota is already completely exhausted, the skill itself may not run; use an already-armed timer or an authorized external observer such as Clara, rather than attempting to bypass limits.

On uncertain delivery, inspect the original conversation before making any further attempt. Do not resend if a new turn exists.
