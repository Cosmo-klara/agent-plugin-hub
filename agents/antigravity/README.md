# Antigravity 插件

本目录收录适用于 Google Antigravity（Desktop App / IDE）的插件。每个插件独立成目录，遵循官方插件规范，不假定所有插件采用同一种安装机制。

## 已收录插件

| 插件 | 版本 | 支持平台 | 功能简介 | 安装与说明 |
|---|---|---|---|---|
| [自动续跑助手 (auto-resume)](auto-resume/) | 1.3.2 | Windows（已实测）；macOS / Linux（兼容设计） | 额度快用完时按刷新时间默认 +3 分钟预约定时任务；5h 额度用完中断后自动在原会话续跑（自动忽略已归档会话） | [README](auto-resume/README.md) |

## 快速安装示例（以 `auto-resume` 为例）

Antigravity 含 Sidecar 的插件需安装在全局插件目录（`~/.gemini/config/plugins/<插件名>`）：

```bash
python agents/antigravity/auto-resume/scripts/install.py
```

Windows 也可直接运行：

```powershell
powershell -ExecutionPolicy Bypass -File .\agents\antigravity\auto-resume\scripts\install.ps1
```

安装后在 Antigravity 的 **Plugins / Customizations** 页面启用插件即可。详细权限、数据范围、更新与卸载方式请务必阅读各插件目录下的 `README.md`。

---

## 投稿说明

贡献新插件时，请在 `agents/antigravity/` 下新建独立插件目录，包含源码/安装包、版本、支持的 Antigravity 版本、依赖、数据和权限说明、完整安装/更新/卸载步骤以及验证方法。请勿上传整个用户配置目录、访问令牌、会话或个人规则。

参考 [贡献规范](../../CONTRIBUTING.md) 和 [插件提交模板](../../docs/PLUGIN-TEMPLATE.md)。
