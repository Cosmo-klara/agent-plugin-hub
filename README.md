# Agent Plugin Hub

一个供大家共享、维护、安装各种 Agent 应用插件与独立辅助工具的公开仓库。插件按所属应用归类，每个插件保留独立的版本、说明、依赖与安全边界。

## 许可

原创插件和仓库自有代码采用 [MIT](LICENSE)，AutoDL 等第三方转载代码不适用该许可。详见 [许可范围](LICENSE_SCOPE.md)。

## 插件目录

| Agent 应用 | 插件 | 版本 | 功能 | 安装 |
|---|---|---|---|---|
| Codex | [归档会话管理](agents/codex/marketplaces/codex-archive-manager-marketplace) | 0.1.3 | 搜索、整理、恢复归档会话 | [指南](agents/codex/) |
| Codex | [自动续跑](agents/codex/marketplaces/codex-auto-resume-marketplace) | 0.5.4 | 额度刷新后继续原会话 | [指南](agents/codex/) |
| Codex | [中间产物管理](agents/codex/marketplaces/codex-artifact-manager-marketplace) | 0.2.1 | 扫描、去重、可恢复隔离 | [指南](agents/codex/) |
| Antigravity | [自动续跑助手](agents/antigravity/auto-resume) | 1.3.2 | 额度刷新+3分钟定时任务与 5h 用完原会话自动续跑 | [指南](agents/antigravity/) |

其他 Agent 应用可按相同结构新增，不要求所有插件都有统一运行方式。

## 独立工具

| 分类 | 工具 | 版本 | 功能 | 安装 |
|---|---|---|---|---|
| 浏览器油猴脚本 | [AutoDL 抢卡脚本](tools/userscripts/autodl-gpu-catcher/) | 1.1.0 | 多任务抢开机、抢新实例、定时及通知 | [指南](tools/userscripts/autodl-gpu-catcher/) |

[浏览全部油猴脚本](tools/userscripts/)。独立工具无需安装进 Agent 宿主。

## 获取插件

1. 本仓库公开可查看和下载，无需协作者邀请。
2. 点击 **Code → Download ZIP** 后完整解压，或用 Git 克隆以便以后获取更新：

   ```powershell
   git clone https://github.com/Cosmo-klara/agent-plugin-hub.git
   cd agent-plugin-hub
   ```
3. 打开目标 Agent 应用或辅助工具的安装指南，例如 [Codex](agents/codex/)、[Antigravity](agents/antigravity/) 或 [油猴脚本](tools/userscripts/)。
4. 更新时保留源码路径，在 Git 仓库中运行 `git pull --ff-only`，然后按对应应用说明重新安装所需版本。

## 如何贡献

请先阅读 [CONTRIBUTING.md](CONTRIBUTING.md) 和 [插件提交模板](docs/PLUGIN-TEMPLATE.md)。推荐使用分支 + Pull Request，方便朋友审查依赖、权限以及版本变更。公众可下载并通过 Fork + PR 提交贡献；直接推送需要协作者权限。管理员可在 Settings → Collaborators 中邀请具体 GitHub 账号。不要将认证文件、真实会话、密钥、用户数据或项目产物放入仓库。

> 仓库代码是共享的，本地会话与任务数据不是。不要同时在不同设备重复安排同一个自动续跑任务。

目录索引：[catalog.json](catalog.json)。原创代码采用 [MIT License](LICENSE)，允许商用、修改和再分发，并须保留版权声明及许可文本。**第三方转载 AutoDL 脚本不适用 MIT**，不同组件的例外和授权说明见 [许可范围](LICENSE_SCOPE.md)。
