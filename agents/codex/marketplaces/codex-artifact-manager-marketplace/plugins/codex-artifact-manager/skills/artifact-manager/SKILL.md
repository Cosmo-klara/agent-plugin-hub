---
name: artifact-manager
description: Open the local artifact management UI to inspect candidate temporary project files, duplicate artifacts, and recoverable quarantine when the user requests artifact review or cleanup.
---

# 中间产物管理

Call only open_artifact_manager to open the private user interface. Let the user explicitly select the project and scan. Never infer that a file is safe to delete from age, naming, Git untracked status, or duplicate status alone. No automatic selection or cleanup. Inspection and mutations are app-only and bound to explicit project scope, selection, and confirmation. Protected files cannot be moved. Quarantine retains the file and supports restore without overwrite; permanent cleanup is restricted to journal-verified isolated records and typed user confirmation. Do not bypass these safeguards with a different tool or command.
