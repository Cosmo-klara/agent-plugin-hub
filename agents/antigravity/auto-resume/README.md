# Auto Resume 续跑助手 (`auto-resume`)

- **Agent 应用 / 类型**：Google Antigravity 插件（Hooks + MCP Server + Sidecar 常驻调度器 + 左侧全页 & 右侧跟随 Web UI）
- **当前版本**：`1.3.2`
- **作者（GitHub ID）**：`@Cosmo-klara`
- **支持的操作系统与应用版本**：Windows 10/11（已实机验证，Antigravity `hub-2.43.1`）；设计兼容 macOS / Linux（采用纯跨平台标准库与官方 CLI/RPC，未在 macOS/Linux 实机回归）
- **依赖及安装来源**：
  - Python `3.12+`（官方发行版，仅使用标准库，`0` 第三方 pip 依赖）
  - Node.js `18+`（官方发行版，仅使用内置模块与 Antigravity Sidecar 运行时提供的 `sidecar_sdk`，`0` 第三方 npm 依赖）
- **许可证 / 使用范围**：MIT。原创插件代码可按 MIT 许可使用、修改、分享及商用；保留版权声明和许可文本。外部依赖适用各自原许可。详见本目录 [LICENSE](LICENSE)。
- **数据访问范围与存储位置**：
  - **状态数据库**：读写 `${PLUGIN_DATA}/auto_resume.db`（默认 `~/.gemini/antigravity/plugin_data/auto-resume/auto_resume.db`，SQLite WAL 模式，仅保存本机任务配置、会话标题/运行态缓存与执行记录）。
  - **会话读取**：通过本机 Antigravity 官方 `product.v1.ConversationService`（`GetConversation`、`ListConversations`）同步未归档会话标题与运行态；在 Sidecar 后台只读尾部（最后 64KB）本地未归档会话的 `transcript.jsonl`（带文件 `mtime_ns`/`size` 缓存），用于兜底捕获 5h 额度耗尽报错。
  - **不修改宿主全局配置**：绝不读写 `~/.gemini/config/config.json`，不访问认证凭据或环境变量中的第三方密钥。
- **可能产生的模型额度消耗**：
  - 每次定时任务到期或 5h 额度自动续跑触发时，会通过官方 `agentapi send-message --as-user` 向目标原会话发送一条用户消息，从而触发一次正常的 Agent 对话轮次并消耗对应模型额度。
  - 报错未包含刷新时间时的兜底重试（默认每 15 分钟一次，上限 24 次）在额度未恢复时会被服务端拒绝（429），恢复后将成功触发一次续跑。
- **网络、权限、异常行为、已知限制**：
  - **网络**：仅访问本机回环 `http://$ANTIGRAVITY_LS_ADDRESS`（绕过系统代理，无任何外网请求；UI 无任何外部 CDN 资源）。
  - **权限**：Sidecar 声明 `"allows_user_interactions": false`，仅调用 Antigravity 官方 `agentapi send-message --as-user` 与只读 `ConversationService`。
  - **已知限制**：
    1. Sidecar 仅在 Antigravity **全局插件目录**（`~/.gemini/config/plugins/auto-resume`）下运行，工作区级 `.agents/plugins/` 不会启动 Sidecar。
    2. Antigravity 未公开实时剩余额度百分比接口，因此“快没额度（如只剩 3%）”场景需用户在「查看用量」看到刷新时间后填入或粘贴到「定时任务」页（或在聊天中告知 Agent），插件即可自动计算并预约「刷新后 +3 分钟」。
    3. 不同设备不要对同一远程任务重复安排自动续跑；重启或休眠期间错过的单次任务默认在唤醒后补发一次。

---

## 功能

围绕两大高频场景设计，并**自动忽略已归档会话**：

1. **定时任务（主动预约 — 额度快用完时 / 任意原会话计划继续）**
   - **按额度刷新时间（+3 分钟，默认）**：输入或粘贴刷新时间（如 `04:20`、`2小时15分钟后`、`剩余 3%，04:20 刷新`），实时预览并默认定在 **刷新后 3 分钟** 回到原会话继续。
   - **自定义定时**：支持单次延迟/定点（`30分钟后`、`1小时后`、`09:30`）以及每天/工作日重复；在聊天中通过 MCP 工具 `schedule_resume` 还支持完整 5 段 Cron 表达式。
   - **安全调度**：SQLite 持久化跨重启不丢失；到点时若原会话正在运行（`RUN_STATE_RUNNING`）自动顺延至空闲后再投递；会话一旦归档自动暂停其定时任务。

2. **用完自动续跑（被动兜底 — 5h 额度已耗尽中断后自动接管）**
   - `Stop` 生命周期 Hook + 后台常驻 Sidecar 增量日志双保险捕获 `HTTP 429` / `RESOURCE_EXHAUSTED` / 5h 额度耗尽中断。
   - 报错含刷新时间时默认定在 **刷新后 +3 分钟**；不含时间时按进阶选项中的兜底试探间隔（默认 15 分钟）温和重试，也可随时点卡片「填刷新时间」改为精准定时。
   - 支持全局三档策略（全部自动续跑 / 仅勾选会话 / 暂时关闭）与单会话开关（跟随 / 开启 / 不续跑）；自动跳过已归档会话与临时子任务会话，尊重用户主动取消（`USER_CANCELED`），支持可选免打扰时段。

3. **双端主题自适应 UI + 常驻单进程架构**
   - **左侧边栏全局管理页**（MCP App `global` 入口）与 **右侧辅助栏跟随面板**（Sidecar `AUX_PANE` 入口），去重无重复入口。
   - 自动继承 Antigravity 明暗色及自定义主题变量（含 Rhine Lab、Obsidian Prism 等）。
   - Sidecar 采用单一常驻 Python Worker（JSON-Lines IPC），消除周期进程冷启动开销。

4. **不支持的功能**
   - 不读取或绕过 Antigravity 未公开的内部额度接口，不修改账号配额或客户端主程序。
   - 不会对已归档会话发起续跑或创建定时任务。

---

## 安装

下载本仓库后，复制 `agents/antigravity/auto-resume` 目录并安装到 Antigravity **全局插件目录**：

### 方式一：跨平台 Python 安装脚本（Windows / macOS / Linux，推荐）
```bash
python agents/antigravity/auto-resume/scripts/install.py
```

### 方式二：Windows PowerShell 一键安装脚本
```powershell
powershell -ExecutionPolicy Bypass -File .\agents\antigravity\auto-resume\scripts\install.ps1
```

### 方式三：手动复制
将 `agents/antigravity/auto-resume/` 下的源码文件（排除 `tests/` 与 `__pycache__/`）复制到：
- Windows：`%USERPROFILE%\.gemini\config\plugins\auto-resume\`
- macOS / Linux：`~/.gemini/config/plugins/auto-resume/`

### 安装成功标志
1. 在 Antigravity 的 **Plugins / Customizations** 页面可以看到 **`auto-resume`（Auto Resume 续跑调度）** 且处于启用状态（如首次安装未自动启用或界面未刷新缓存，点击启用并刷新/重启一次桌面端）。
2. 左侧边栏出现 **Auto Resume 续跑调度** 全页入口，右侧辅助栏 `+` 菜单出现 **Auto Resume 续跑调度** 跟随面板，页面右上角状态显示 **`后台运行正常`**。
3. 对话中可直接向 Agent 下达如 *“我 5h 限额只剩 3%，04:20 刷新，帮我定在刷新后 3 分钟继续当前会话”*。

---

## 使用

- **场景一（额度快用完 / 主动定时）**：打开左侧或右侧面板 → 默认停留在 **`定时任务`** 页 → 选择目标会话 → 填入刷新时间（默认自动 `+3 分钟`）或切到 `自定义定时` → 点击 **`创建定时任务`**。
- **场景二（额度已用完自动续跑）**：切换到 **`用完自动续跑`** 页 → 确认全局策略为「全部自动续跑」或按需单独开关会话 → 中断的未归档会话会自动进入等待队列并在刷新后 +3 分钟续跑。
- **偏好与记录**：在 **`记录与偏好`** 页调整默认续跑话术、刷新后等待分钟数（默认 3 分钟）、免打扰时段，并查看所有中文状态执行记录。
- **无破坏性数据删除**：删除定时任务或清空历史记录仅作用于插件自身的 SQLite 状态表，不会删除任何 Antigravity 会话或工作区文件。

---

## 更新和卸载

### 更新
在 Git 仓库拉取最新代码后，重新执行安装脚本即可**就地覆写**插件代码（即使 Sidecar 正在运行也可安全覆盖，不会清空 SQLite 历史与任务数据）：
```bash
git pull --ff-only
python agents/antigravity/auto-resume/scripts/install.py
```
更新后如需立即切换到新版后台常驻进程或 MCP 工具，可在 Antigravity 插件页关闭再重新启用 `auto-resume`（或重启客户端）。

### 卸载
1. **先在 Antigravity 的 Plugins 页面停用/卸载 `auto-resume`**，以确保后台 Sidecar 进程与 MCP 进程已停止释放文件句柄。
2. 如需彻底清理磁盘文件，再执行：
```bash
# 仅移除插件代码，保留任务与历史数据（位于 ~/.gemini/antigravity/plugin_data/auto-resume）
python agents/antigravity/auto-resume/scripts/install.py --uninstall

# 同时删除本地 SQLite 状态数据（不可逆）
python agents/antigravity/auto-resume/scripts/install.py --uninstall --purge-data
```

---

## 测试与变更记录

### 验证范围
- **自动化单元与集成测试（100% 使用临时目录与虚构模拟数据，无真实会话/凭据）**：
  ```bash
  python -W error::ResourceWarning -m unittest discover -s agents/antigravity/auto-resume/tests -v
  ```
  - 覆盖 18 项用例：5 段 Cron 解析、多格式时间解析、5h 额度报错与 `剩余 3%，04:20 刷新 -> 04:23` (+3min) 解析、`Stop` Hook 自动入队/恢复/用户取消撤单、归档会话自动排除与停用、免打扰时段顺延、忙碌顺延、MCP JSON-RPC 协议、常驻 Worker IPC 往返，并在 `-W error::ResourceWarning` 下零 SQLite 句柄泄漏。
- **静态校验**：`node --check sidecars/daemon/main.mjs`、面板内联 JS 语法与全部 55 个 DOM ID 完整性校验通过。
- **宿主实机验证**：Windows 11 + Antigravity `hub-2.43.1` + Python `3.13.5` + Node `v24.10.0`：`GetAllPlugins`、`GetSidecars`（`SIDECAR_STATUS_RUNNING`）、`ConversationService` 实时同步与归档过滤、左侧 `global` 页面与右侧 `AUX_PANE` 主题自适应均已实测通过。

### 变更记录
- `v1.3.2`：极简重构「定时任务」创建表单（保留「按额度刷新 +3 分钟」与「自定义定时」两种模式）；将「无刷新时间试探间隔」移入进阶选项并补充白话说明；新增跨平台 `scripts/install.py`。
- `v1.3.1`：彻底解耦「定时任务（主动预约）」与「用完自动续跑（被动兜底）」，消除重复入口。
- `v1.3.0`：默认刷新缓冲调整为 `+3 分钟`；新增刷新时间 + 剩余比例智能解析与顶部一键预约推荐；全面去术语化与状态中文化。
- `v1.2.0`：新增归档会话权威校验与双层拦截；Sidecar 升级为单一常驻 Python Worker（零高频冷启动）+ Transcript `stat()` 缓存；移除全部原生 `window.prompt()`；新增免打扰时段与定时任务原位编辑。
- `v1.1.0`：消除右侧辅助栏重复入口，新增左侧边栏全页管理入口（MCP App `global`）与深度主题自适应。
- `v1.0.0`：首个完整可用版本（Hooks + Sidecar + MCP Server + SQLite WAL + Web UI）。
