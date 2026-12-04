# 交给 Agent 安装 GPT PowerTool

> 请按这个仓库里的 README.md 和 docs/INSTALL_AGENT.md，在本机安装 GPT PowerTool Windows 版。优先使用发行 ZIP，执行已有安装脚本，核对版本和入口。不强制关闭 Codex，不改登录、聊天和既有插件，也不发送测试消息。

## 安装步骤

1. 使用用户明确给出的仓库链接。先读本说明和 [README](../README.md)，确认目标是 **Windows x64 GPT PowerTool**。下载用户选定版本的发行 ZIP、解压到独立目录并检查 `VERSION`；没有发行 ZIP 时可用同版本源码，不要自行猜下载地址。优先选有预编译计时组件的发行 ZIP。
2. 向用户说明缺少的官方 Codex Desktop、Codex CLI、带 Tk 的 64 位 Python 3.12+ 或 Node.js 22+。不要为了安装而静默更改系统权限、执行策略或其他工具。若 GPT PowerTool 控制窗口正在使用，等用户保存工作并正常退出。
3. 在解压目录运行：

   ```powershell
   powershell.exe -NoProfile -File .\install.ps1
   ```

4. 确认脚本成功退出。在 PowerShell 中进入安装目录，运行 `& '.\GPT PowerTool.cmd' --version`，核对输出与 `VERSION` 文件一致；检查开始菜单的 **GPT PowerTool (Standalone)** 指向新安装。默认安装位置是 `%LOCALAPPDATA%\Programs\GPTPowerTool`。安装完成不等于用户已经在专用 Codex 里登录或验过自动刷新；由用户在合适时候打开专用 Codex，用日常聊天完成验证。

如需无快捷方式安装，可加 `-NoShortcut`。受控验证可用 `-InstallRoot` 指定独立目录（目录名须为 `GPTPowerTool`），不可借此覆盖未知目录。

## 更新与卸载

更新仍运行新版本的 `install.ps1`。卸载运行本发行包的 `uninstall.ps1`，保留 `%LOCALAPPDATA%\GPTPowerTool` 中的设置和统计样本。安装脚本不会退出、重启或登录官方 Codex；需要打开专用窗口时只提醒用户，别强行切换。
