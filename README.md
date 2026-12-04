# GPT PowerTool for Windows x64

GPT PowerTool 给 Codex Desktop 换背景，也在聊天输入框旁显示用量和速度。它与 Codex 一起在本机运行，不是 OpenAI 官方产品。

> **Windows 预览版。** 背景切换和额度面板的联合实机验收仍在进行，详见 [验证记录](VALIDATION.md)。

## 安装

适用于 Windows x64。先安装并登录 **Microsoft Store 版 Codex Desktop**，并准备 **Codex CLI**、带 Tk 的 **Python 3.12+** 和 **Node.js 22+**。安装程序检查依赖，不下载或接管这些应用，也不会启动或关闭 Codex。

从仓库 Releases 下载版本 ZIP 并解压，或检出同版本源码。在解压或检出目录运行：

```powershell
powershell.exe -NoProfile -File .\install.ps1
```

若 Windows 阻止运行下载的脚本，先确认发行包来源，再按本机或组织的执行策略处理；安装不要求更改系统执行策略。

看到版本和安装路径后，从开始菜单打开 **GPT PowerTool (Standalone)**。也可以把仓库链接交给本地 Agent，让它按照 [Agent 安装指南](docs/INSTALL_AGENT.md) 运行同一个脚本。代码安装在 `%LOCALAPPDATA%\Programs\GPTPowerTool`；背景设置、用量样本和专用窗口数据不存这里。

**不想安装也可以直接运行：** 双击解压目录里的 **GPT PowerTool.cmd**。运行源码时，如要开启持续请求测速，需要用 `build-timing.cmd` 构建计时组件；发行 ZIP 已带该组件。

## 使用

1. 点 **打开专用 Codex**。工具使用单独的桌面界面目录，不会接管其他已开的窗口。
2. 用 **选择图片…** 切换 PNG、JPEG 或 WebP 背景（最多 16 MB），或选 **内置背景**。用 **恢复默认外观** 清除背景，聊天用量面板仍可使用。
3. 点聊天输入框旁的速度按钮。进 **更多统计** 查看官方 5 小时和 7 天窗口、重置时间和估值。一轮本机聊天正常结束后会自动查询并重算；短时间内完成多轮会合并刷新，至少间隔 30 秒，也可手动刷新。

程序使用 `CODEX_HOME`，未设置时使用 `~/.codex`。要选择其他 Codex 目录，在命令行用 `--home`；不同登录目录应使用单独的 `--data`。若不能自动找到 npm 安装的官方 `codex.exe`，用 `--codex-exe` 指定官方可执行文件。程序不会把账号、邮箱或登录凭据传给面板；请求由官方 Codex app-server 处理。仅使用 API Key 登录不等于有 ChatGPT 订阅额度。

**官方额度和容量估值是两种数字。** 百分比和重置时间来自官方服务，估算从本版首次验证当前登录后开始采集；旧账号、旧版工作簿和其他设备的 Token 不能补入。有效变化不足 10 个百分点时，估值留空。API 等效金额是参考估价，不是账单。本版支持一个 Codex 登录目录；如果在同一登录下切换了工作区，请先退出专用窗口并选用新的 `--data` 目录，避免混用两段估算。

**持续请求测速**默认关闭，可单独打开。首次开启或从 0.1.1 预览版升级后，请保存工作，退出再重开专用 Codex 窗口，才能载入新版计时组件。它保存请求标识、耗时和 Token 计数，不保存原始诊断行。没有可靠逐请求时序时，面板仍可显示最终答复的文字流速。

## 停止、更新与卸载

- 要停用一个功能，可独立关闭聊天面板或恢复默认外观。
- **停止加载**或退出 GPT PowerTool 会撤掉它的背景和面板，不会关闭聊天窗口。专用 Codex 窗口开启期间，仅在本机回环提供调试接口；同机其他进程仍可能连接。要关闭调试接口，请保存工作后退出专用窗口，再从官方普通入口启动。
- **更新**：退出 GPT PowerTool 控制窗口，再从新版下载目录运行 `install.ps1`。不会关闭仍在运行的 Codex 聊天。
- **卸载**：退出 GPT PowerTool 后，在发行包目录运行 `powershell.exe -NoProfile -File .\uninstall.ps1`。移除程序及属于它的开始菜单入口，保留本地数据和登录。
- 数据默认位于 `%LOCALAPPDATA%\GPTPowerTool`，包括专用界面目录、样本和可选测速记录。它不使用 Obsidian、固定账号别名、原工具报告或 Excel。

## 核验与开发

```powershell
python -B -m powertool --probe
python -B -m unittest discover -s tests -v
```

`--probe` 只用已登录的官方 app-server 查询和估算，不打开桌面窗口。开发者可用 `--verify-turn-since <ISO时间>` 从真实已完成的本机聊天记录触发同一个自动刷新调度器。两种核验都可以用 `--data` 指定单独的验收目录。

计时组件源文件位于 `powertool/timing-bridge.cs`；重建运行 `build-timing.cmd`。第三方组件见 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。发行包只包含程序、默认背景和说明，不包含本机登录或使用数据。
