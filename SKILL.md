---
name: huashu-win-use
description: 探测、操作 Windows 原生应用并核实结果。需要桌面控件操作、窗口截图、自绘界面定位或自动化可行性检查时使用。不用于普通浏览器页面、纯文件处理或代办登录。
metadata:
  version: "1.2.0"
  upstream_version: "1.1.3"
---

# Windows 原生应用操作

先判断任务能否直接通过文件格式、已授权 API 或 CLI 完成。需要验证客户端本身、没有结构接口或要截图时再操作桌面。网页交给浏览器工具。内嵌页面有已授权的本地 CDP 端口时，先看 [cdp.js](scripts/cdp.js) 的用法。不能为取数擅自重启应用、改权限或启用调试。

## 入口与观察

在 PowerShell 将 `$win` 指向本文件同目录的 [win.ps1](win.ps1)。非 PowerShell 宿主可执行 `pwsh -NoProfile -File <技能目录>/win.ps1 --help`。从任意工作目录运行 `& $win version` 检查运行时，使用 `& $win --help` 查看命令。环境缺失时按 [README](README.md) 配置。以下变量由当前任务提供，窗口句柄用十进制，进程号用 `$targetPid`，不要使用 PowerShell 的只读变量 `$PID`。

1. 用 `& $win windows $app` 按名称或标题找窗口。新应用运行 `& $win probe $hwnd`，核对路径、进程、版本及窗口。也可传进程名或 exe 路径。多个候选先确认目标句柄。只有已获授权检查目标进程的本地调试接口时才加 `--cdp`。
2. 用 `& $win snapshot $hwnd` 查看当前窗口。检查具体目标控件及其操作能力，标题栏按钮不代表正文可操作。窗口最小化、被系统隐藏或身份变化时，重新观察，不切换用户桌面。
3. 根据下表只选一条操作路径。先核对动作和目标。支持 `--dry` 的写命令先预演，确认后沿用同一目标。语义操作先通过快照核对，不能把 `--dry` 加到不支持的命令上。

| 快照和目标 | 路径 |
|---|---|
| agent-desktop 暴露目标 | 从树中取完整 `ref_id`，赋给 `$ref`。只用返回的可用动作。例如 `& $win ref $hwnd get $ref text`、`& $win ref $hwnd click $ref` 或 `& $win ref $hwnd set-value $ref $value`。也支持 type、select（传选项值）、toggle、scroll（传方向）和 is（传 enabled 等属性）。命令自动绑定窗口会话，不请求物理点击。应用仍可能自行激活，不能保证焦点不变。界面变化后刷新快照。 |
| 未安装语义引擎或没有可用引用 | 查看自动回退的 UIA 结果。只在已确定唯一可编辑字段时考虑 `axset`，多个候选改用明确引用。 |
| 自绘或目标缺失 | 用 `& $win see $hwnd --out $png` 获取当前截图与同名 JSON。图不可用就停。按当前图上的文字或图标定位，不复用旧坐标。 |
| 只需截图 | 用 `& $win shot $hwnd $png`，检查输出的实际窗口、尺寸、图像和收据。截图失败时不能把磁盘旧图当成本次结果。 |

## 坐标与前台输入

- 后台尝试用 `& $win op $hwnd $x $y $value "@$png" shot $after --bg --dry`。纯点击把文本参数设为空字符串，使用保留空参数的 PowerShell 7。没有图片时，两个值均在 0 到 1 内表示相对位置，其他值表示窗口内像素。
- 若 `see` 返回控件表，可用 `& $win op $hwnd "e1@$png.json" $value --bg --dry`。把 e1 换为实测编号。此引用与 agent-desktop 的 `@快照:eN` 不通用。目标不符或控件变动时重新观察。
- `op` 默认只后台尝试一次。只有允许占用前台且确认此前动作未生效时，才另行选择 `--fast`。前台动作检查遮挡、焦点与用户输入。未确认的操作不可自动重放。
- `clickin`、`hoverin` 和 `key` 会使用真实桌面输入。组合键预演示例为 `& $win key $targetPid 86 ctrl+shift --dry`。遮挡时检查上层窗口，不自动结束进程。不要用强制参数跳过检查。

## 核实结果与停手

每一步优先用 `ref get` 或新快照核对目标值，再检查页面状态或业务结果。只需观察时不做写测。退出码 0 表示命令完成，1 表示错误，2 表示拒绝或结果未知。任何退出码都不能单独证明业务成功。

`delivered_unverified` 表示已投递。像素差分 `confirmed` 只说明区域变化。`partial`、`suspected_noop`、`unverifiable`、超时或引用过期时，先回读，无法确认就停。账号、密码、验证码和扫码由本人处理。遇到登录页、账号异常或安全提示立即停止。发送、发布、付款、删除等只在已有明确授权内执行。截图和控件树可能含私密信息，只留任务所需部分。

## 按需查阅

- 版本变化时复测。可在 `references/windows-apps.json` 用小写 exe 文件名映射已测文件版本，未记录则显示 unrecorded。只将 [应用档案](references/app档案.md) 的 Windows 条目作为历史线索。Mac 专属坐标、权限和命令不可套用。
- 需核实交付证据时参考 [取证规范](references/取证规范.md)。需比较两端机制时查 [控制面详解](references/控制面详解.md)、[权限与故障](references/权限与故障.md) 和 [踩坑实录](references/踩坑实录.md)。这些是原平台资料，实际命令以 Windows 帮助为准。
- 用户要求查新版时运行 `& $win check-update`。它只读取上游标签。版本提高后评估差异，保留 Windows 内核和本地配置，不直接拉取覆盖。
