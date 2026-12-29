# 共同维护与贡献

## 成员接入

由仓库管理员在 GitHub Settings → Collaborators 邀请朋友的 GitHub 账号。所有人均可克隆公开仓库或 Fork；仅授权协作者可直接推送。建议所有改动通过 PR 进入 main，避免彼此覆盖。无需把账号密码、PAT 或本机登录信息分享给其他成员。

## 提交新插件

1. `git clone` 本仓库；已有克隆先 `git pull --ff-only`。
2. 新建分支，例如 `git switch -c add/antigravity/my-plugin`。
3. 在 `agents/<agent>/` 下加入独立目录和 README（参考 [模板](docs/PLUGIN-TEMPLATE.md)）。Codex 的现有插件各自拥有本地 marketplace，不要随意更换 marketplace 名称或插件 ID。独立浏览器脚本放在 `tools/userscripts/<id>/`，不假定所有工具都是 Agent 插件。
4. 更新相应应用的索引与根 README；所有插件与独立工具更新 `catalog.json`，执行 `python tools/validate_catalog.py`。
5. 本地测试，明确标注操作系统、应用版本、依赖、实际验证范围、不可逆操作和已知限制。禁止在测试中使用真实私人会话、凭据或项目数据；模拟数据或专用测试会话优先。
6. `git add` 仅本次文件；`git diff --cached` 核对内容；`git commit -m "Add ..."`；`git push -u origin HEAD`。
7. 在 GitHub 创建 PR，说明功能、安装方式、验证结果、权限/数据风险与版本号；由成员审查后合并。

## 更新已有插件

保持身份不变，按语义版本提高版本号；更新 CHANGELOG 或 README。一处版本更新需同步对应 manifest 和目录索引。不应未经作者同意覆盖别人的插件。不应无意上传用户本机路径、私人邮箱、账号信息或真实日志。

作者需确认自己有权分享，并明确其贡献的适用许可。原创插件可选择 MIT 并保留版权声明及许可文本；第三方授权不因仓库采用 MIT 而改变，需保留原许可与署名并独立注明授权。详见 [许可范围](LICENSE_SCOPE.md)。不要将不确定来源的专有素材或未获授权的第三方工具加入仓库。
