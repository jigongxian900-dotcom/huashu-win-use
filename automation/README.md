# Windows 移植维护

维护程序在 Windows 本机运行。它使用本机 Git 与 GitHub CLI 的凭据存储。项目目录只提交公开上游资料、Windows 代码和测试，禁止提交个人状态文件。无需在云端托管交互式 Windows 登录凭据。

## 入口

- 私库检出目录与 state 目录同级。state/config.json 只在本机保存 job（Ekko 任务 ID）、home（Ekko 的 Hermes 根目录）、skill（共享目标绝对路径）和 python（解释器路径）。首次导入要求本地技能与 main 中的受管文件一致。
- 将 ekko_entry.py 安装在 Ekko 的 scripts 目录。任务使用仓库根作为工作目录，指定独立 Windows Python，模型为 Ekko 公司 DeepSeek，推理 high，禁用工具，任务提示词取 prompt.txt。完成首次核对后运行 `python automation/maintain.py init`。正常入口是 `python automation/maintain.py tick`。
- 每次先核实仓库私有性、地址、快进关系和安装记录，再处理可信 main。独立抓取上游 HEAD 与正式版本标签，不在运行目录 checkout 上游文件。纯展示更新只记录。无事时脚本输出 wakeAgent=false。
- 新功能以提交、Windows 基线和标签生成唯一任务编号。模型只收到公开上游差异及私库中相关代码片段。模型结果通过编号、文件白名单、唯一旧文本、Python 编译与 JS 语法检查。空结果、截断、格式错误、已有待审分支都不会直接安装。模型无有效回复最多请求三次。远端 PR 由本机确定性脚本创建，不由模型执行命令。
- 核对草稿 PR 中的输入、权限、隐私和跨平台差异。合并到 main 表示允许在本机临时目录执行该版本测试。维护脚本本身固定在受信任的本机检出版本，需单独更新，GitHub 上的脚本变化不会自动取得调度权限。

## 检查与恢复

- 状态在相邻 state/status.json 与 history.jsonl。candidate 是草稿链接或处理结果。queue 下按编号保存模型请求、答复及候选。需要补充上下文时先审阅，再以修订后的私库提交进入新一轮。已关闭草稿不会自动反复创建。
- 测试命令为 `python tests/test_port.py` 和 `python tests/test_update.py`，使用装好全部依赖的 Windows Python。前者使用当前用户会话中的独立测试窗口，后者只写临时目录。更新时保留私有应用档案和运行环境。
- 遇到未同步的个人改动先比对和合并。安装失败恢复上个可用版本，失败提交写入 rejected.json，需由修复提交替代。中途断电后，下一次运行根据 transaction.json 恢复。若文件已被第三方修改，停止恢复并人工核实。已上线版本的主动回滚用私库的 revert 提交，保持 main 快进。
- 保留上游许可和来源。此仓库只供授权人员使用。发布到公共仓库前单独确认 Windows 移植代码署名与许可。
