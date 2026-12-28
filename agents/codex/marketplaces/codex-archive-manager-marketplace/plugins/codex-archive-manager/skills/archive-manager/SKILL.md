---
name: archive-manager
description: Open the private archive management UI for archived local Codex chats when the user wants to browse, search, label, or restore them.
---
Call open_archive_manager to render the interface. Do not inspect or modify archives automatically. The UI handles search, selected previews and explicit confirmation for restoring a chat. Do not substitute new chat creation, sending messages, or direct filesystem edits. All data stays on the local MCP server; never forward private chat content elsewhere.
