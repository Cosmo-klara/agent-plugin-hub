# Codex 插件

目前支持 Windows Microsoft Store 桌面版 Codex，Python 3.11+（命令 `python --version` 应可运行）。Git 仅用于克隆和更新。中间产物管理如需图片预览，可选 `python -m pip install --user Pillow`；Git 项目建议系统已安装 Git。

## 安装（从仓库根目录执行）

```powershell
python agents/codex/install.py --list
python agents/codex/install.py archive-manager
python agents/codex/install.py auto-resume
python agents/codex/install.py artifact-manager
# 或一次安装所有三个
python agents/codex/install.py --all
```

脚本识别 Windows 已注册的 Codex 桌面版安装，并调用官方 CLI 添加相应本地 marketplace、安装插件，不发送模型请求，不会修改现有模型设置、复制账号数据或更改系统权限。等待当前任务结束后重启 Codex；侧栏应该出现对应入口。

## 已安装旧版 / 更新

若已经从其他目录安装过同名插件，安装器会报告来源冲突并停止，不默默替换它。先结束正在执行的任务，再确认要把对应市场切到 Git 仓库，使用官方 CLI：

```powershell
# 示例：只迁移归档管理的来源，不删除原源码和数据
codex plugin marketplace list --json
codex plugin marketplace remove archive-manager-local
python agents/codex/install.py archive-manager
```

其它两个市场名分别是 `auto-resume-local`、`artifact-manager-local`。如 CLI 不在 PATH，安装器会输出已注册的官方 codex.exe 路径，可使用 PowerShell 的调用运算符 `&` 执行。如果市场正在占用，不强制删除缓存；等待任务完成并重启后重试。自动续跑任务已有独立本机状态，不要在两台电脑重复创建。

日常更新：从仓库根目录运行 `git pull --ff-only`，再运行同一个安装命令。保持克隆目录位置不变；版本以目录索引和 manifest 为准。

## 单个插件与入口

- [归档会话管理](marketplaces/codex-archive-manager-marketplace) · `codex://plugins/codex-archive-manager@archive-manager-local/app/open_archive_manager`
- [自动续跑](marketplaces/codex-auto-resume-marketplace) · `codex://plugins/codex-auto-resume@auto-resume-local/app/open_auto_resume`
- [中间产物管理](marketplaces/codex-artifact-manager-marketplace) · `codex://plugins/codex-artifact-manager@artifact-manager-local/app/open_artifact_manager`

## 手动安装 / 卸载

```powershell
codex plugin marketplace add "$PWD/agents/codex/marketplaces/codex-archive-manager-marketplace"
codex plugin add codex-archive-manager@archive-manager-local --json
```

替换目录和 selector 可安装其它插件。卸载某个插件使用 `codex plugin remove <插件名>@<市场名>`；可再移除对应市场。卸载插件不会充当个人数据清理，请自行查看对应 README。不要删除项目隔离区中的文件。
