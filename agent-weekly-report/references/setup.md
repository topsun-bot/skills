# 部署与维护

## 部署

本技能自带服务器。用户明确要求本机部署时，从技能目录运行 `python3 install.py --no-browser`；Windows 用 `py -3`。
安装器生成令牌、配置本机地址、验证服务与鉴权。无需要求用户提供远端服务器或完整服务端安装包。
若 Python 版本不足，先安装 Python 3.10+。没有 pip 依赖。不要仅导入 `SKILL.md`，需保留整个目录。

安装路径相对当前操作系统账户的用户目录 `~`（Windows 通常是 `C:\Users\用户名`）：

| 内容 | 位置 |
| --- | --- |
| 完整技能与服务器 | `~/.agents/skills/agent-weekly-report/` |
| 客户端与服务端配置 | `~/.config/agent-weekly-report/client.json`、`server.json` |
| 安装清单 | `~/.config/agent-weekly-report/installation.json` |
| 周报数据库 | `~/.local/share/agent-weekly-report/reports.sqlite3` |
| 待补传队列 | `~/.config/agent-weekly-report/outbox/` |
| 旧版文件与规则备份 | `~/.config/agent-weekly-report/backups/` |
| 手动运行模式日志 | `~/.config/agent-weekly-report/server.log` |

安装器备份旧配置和技能后升级；保留数据库、令牌与端口。重复安装不会添加重复规则。
已有独立远端客户端配置时会停止并保留原设置。不要用本机默认配置覆盖远端上报目的地。
本机服务已有配置但端口被未知进程占用时也会停止；不会强行杀掉占用端口的程序。

## Agent 接入

Codex：写入其用户目录 `AGENTS.md`，存在非空 `AGENTS.override.md` 时写入后者。
Claude Code：写入用户 `CLAUDE.md`。Cursor：安装本地规则插件；仅 Cursor CLI 环境使用 workspaceOpen hook 加载。
安装器尊重 `CODEX_HOME` 和 `CLAUDE_CONFIG_DIR`。默认仅配置实际检测到的客户端，也可 `--agents codex,claude-code,cursor` 显式指定。
现有指令保留，周报规则使用独立标记块。规则适用于该客户端的项目，提交必要摘要，不提交完整对话。

新建会话后安排一个小任务，在执行日志核对实际 `submit` 回执，再刷新网页。
Cursor 需要重新加载窗口并允许本地插件。仅能看到技能，不代表当前客户端一定具备终端执行能力。

## 上报、断线补传

`submit` 要求 `project`、`agent`、`status`、`summary`。`done` 至少需要一条 `--evidence`。
同一任务沿用 `--task-id`；可使用 `--next-step`。记录时间默认取当前时间，服务器按上海时间归入 ISO 周。

`sent` = 服务端已确认原事件 ID；`queued` = 保存在本机但尚未确认；`error` = 未完成。
`queued` 后用 `python3 scripts/report_work.py flush` 重试，不要重新 `submit`。不会自动定时补传或发通知。
需要自定义配置文件时，`--config 路径` 放在子命令之前。

`doctor` 只检查配置及 `/healthz`；安装器会另做鉴权验收。
网页打不开时先运行 `python3 install.py status`，再运行 `start` 或 `restart`。

Linux 服务日志：`journalctl --user -u agent-weekly-report.service -n 30 --no-pager`。
macOS 的日志与手动模式日志在配置目录。Windows 登录任务失败时，先停止服务，再用 Python 前台运行 `scripts/server.py` 查看错误。
权限错误、Agent 规则合并失败或服务启动失败时，安装器返回非零退出码，并说明下一步；不要宣称部署成功。

## 备份与卸载

执行 `python3 install.py stop` 后，复制整个数据目录和配置目录，再运行 `start`。
复制整个目录可避免只复制 SQLite 主文件而漏掉 WAL。配置和备份含令牌，只能保存在受信任位置。

`python3 install.py uninstall` 停止服务、撤销本安装器管理的登录自启动与规则、删除已安装技能。
保留数据库、私有配置、待补传队列和升级备份。要清除历史数据，需要用户另外明确要求；安装器不会顺带删除。
卸载后可重新解压本 ZIP 并安装，继续使用保留的数据。

## 隔离验收

维护者可用空目录测试，不改变当前用户的技能、自启动或 Agent 规则：

```sh
python3 install.py --root /tmp/weekly-report-test --no-autostart --agents none --no-browser --port 0
python3 install.py status --root /tmp/weekly-report-test --no-autostart --agents none
python3 install.py uninstall --root /tmp/weekly-report-test --no-autostart --agents none
```

`--root` 使用独立用户目录结构，非默认目录强制要求 `--no-autostart --agents none`。
不要在真实安装目录中运行隔离测试，不要把测试令牌或数据库打进分发 ZIP。

## 平台实现参考

macOS 用户服务采用 [Apple LaunchAgent 配置](https://developer.apple.com/library/archive/documentation/MacOSX/Conceptual/BPSystemStartup/Chapters/CreatingLaunchdJobs.html)。
Windows 用户登录任务采用 [Microsoft Task Scheduler XML](https://learn.microsoft.com/en-us/windows/win32/taskschd/task-scheduler-schema)，直接启动 Python。
