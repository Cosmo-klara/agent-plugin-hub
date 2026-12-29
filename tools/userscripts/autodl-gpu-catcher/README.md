# AutoDL 抢卡脚本 v1.1.0

独立浏览器用户脚本（Tampermonkey / 油猴），不依赖 Codex 或 Antigravity，也不消耗 Agent 模型额度。

## 功能

- 多任务抢开机、按条件抢新实例，支持地区、GPU、镜像、价格等筛选。
- 定时开始、任务状态与日志、刷新后恢复；同一浏览器内用 Web Locks 协调多个标签页。
- 桌面通知、可选提示音和 Server 酱通知。
- 支持原实例及克隆模式。无卡模式可能先关机；克隆模式可能先关闭源实例，再创建按量计费的新实例并复制系统盘和数据盘。

## 安装与更新

1. 在 Chrome / Edge 等浏览器安装官方 [Tampermonkey](https://www.tampermonkey.net/) 扩展，按扩展说明启用用户脚本。
2. [查看并安装 v1.1.0 脚本](https://raw.githubusercontent.com/Cosmo-klara/agent-plugin-hub/main/tools/userscripts/autodl-gpu-catcher/autodl-helper.user.js)，审阅代码和权限，在 Tampermonkey 确认安装。若浏览器只显示源码，可复制全部代码到 Tampermonkey 新建脚本并保存。
3. 登录 [AutoDL 控制台](https://www.autodl.com/)，刷新页面，寻找右下角「AutoDL 抢卡」面板。
4. 先检查「任务」和「设置」，配置 GPU、卡数、价格及开始时间。仅当明确接受实例操作和费用时主动启动任务；保持页面打开、浏览器运行、电脑不休眠。
5. 脚本原始元数据为 `@updateURL none`，不会从本仓库自动更新。新版本应审阅源码后手动更新原油猴条目；不要同时启用多个同类脚本。

## 费用、数据与安全

- 启动任务可能关闭已有实例、新建实例或进行按量计费操作。**抢到卡后仍可能持续计费，取消任务不会撤回已提交的创建请求，也不会自动关闭已经创建的实例。** 请在 AutoDL 控制台核对实例状态、价格和账单。
- 使用前确认平台允许相应自动化操作，遵守平台规则及资源使用限制。不同设备不要重复安排同一任务。
- 用户脚本存储保留本地任务、设置、事件及日志。刷新可能恢复先前任务，升级或重新启用前请先检查。
- 脚本读取当前 AutoDL 登录用户标识和登录令牌，用于平台请求；不要求把账号凭据或 Token 填入仓库。
- Server 酱默认关闭、SendKey 为空。启用后会使用 SendKey，并向 Server 酱发送含任务名、实例标识的成功通知。不要公开 SendKey。
- 不保证 GPU 供应、费用或平台接口持续稳定。

## 来源与验证

本版由 Agent Plugin Hub 仓库维护者提供，经维护者确认取得转载授权后收录，保留原脚本内容、版本和上游元数据。

- [JuntaoTang/AutoDL-GPU-Catcher](https://github.com/JuntaoTang/AutoDL-GPU-Catcher)
- [Fo-OLLL/autodl-card-helper](https://github.com/Fo-OLLL/autodl-card-helper)

感谢原作者的实现，保留原作者权利及适用许可。**本脚本不适用仓库 MIT 许可**；转载授权不代表额外授予再分发、修改或商业许可。详见 [第三方授权说明](LICENSE-NOTICE.md)。

此次收录进行 Node.js 语法检查及静态隐私检查，未使用真实 AutoDL 账号执行抢卡、开机、关机、创建实例或通知发送测试。
