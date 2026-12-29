# huashu-win-use · Windows 原生应用操作

本地 Windows 移植版。用 PowerShell 探测窗口、读取控件、操作表单并核对结果。使用 [Windows 内核](scripts/win.py)，不需要 CUDA。原生控件依赖应用开放 UIA，自绘界面需要看图定位。应用可能拒绝后台输入，实际操作以 [技能说明](SKILL.md) 为准。

## 安装与检查

在此目录使用 PowerShell 7。运行 `.\build.cmd`，从 [requirements.txt](requirements.txt) 安装 Python 依赖。默认使用当前用户独立环境，优先使用 uv 与 Python 3.12。已有 Python 环境可设 `PYTHON_BIN` 为解释器完整路径，安装和执行时保持一致。

```powershell
.\win.ps1 --help
.\win.ps1 windows 记事本
.\win.ps1 check-update
```

## 配置语义引擎

可选的 [agent-desktop](https://github.com/vercel-labs/agent-desktop) 提供语义快照、点击和输入。启动器优先读取当前用户独立运行目录，再查系统 PATH。缺失时回退到内置 UIA。需要安装时可使用以下本地命令，无须全局安装。

```powershell
npm install --prefix "$env:LOCALAPPDATA\huashu-win-use" --no-save --no-package-lock --ignore-scripts --no-audit --no-fund agent-desktop@1.4.1
```

## 数据和权限边界

截图和控件表可能包含敏感内容，请存入任务专用目录。不得把本机截图、窗口收据、应用记录和 Python 环境提交到公共仓库。检查上游只读 Git 标签，不下载代码。不得将上游分支合并覆盖本机技能。

## 来源

- [花叔的 macOS 原版与说明](https://github.com/alchaincyf/huashu-mac-use) · [MIT 许可](LICENSE)，Copyright (c) 2026 Huashu (花叔)。
- [chaoyibot 的 Windows 移植版](https://github.com/chaoyibot/huashu-win-use) 提供 Windows 内核基础。本地维护版与两个上游分别发版。

## 版本维护

Windows 版独立发版。定时检查由 Ekko 运行，私有仓库包含自动移植程序与测试。更新器只安装经过验证的 main 版本。涉及代码和操作指令的候选留在独立分支等审核。本机有未同步改动或有操作正在运行时停止替换。应用记录和截图不随代码同步。
