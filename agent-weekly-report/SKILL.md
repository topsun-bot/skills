---
name: agent-weekly-report
description: Use when the user asks to deploy or manage a local Agent weekly-report service, or when an enabled project has a verified task result, milestone, or blocker to record.
---

# Agent 工作周报

完整本机技能，包含客户端、SQLite 收集服务、中文周报页面和安装器。无需另找服务端或预先取得地址、令牌。

## 部署或管理

用户要求安装、部署或启动本机周报时，从本技能目录执行：

```sh
python3 install.py --no-browser
```

需要 Python 3.10+，无需 pip 依赖。Windows 使用 `py -3`。安装器自动生成本机令牌、选择端口、安装完整技能、启动服务、验证鉴权，并为检测到的 Codex、Claude Code、Cursor 配置上报规则。

部署默认只监听 `127.0.0.1`，只保存到本机。以安装输出中的地址和自启动状态为准；不能把后台启动成功说成已经设置登录自启动。重新安装保留数据与令牌，遇到已有远端客户端配置时停止，避免改变上报目的地。

`python3 install.py status|start|stop|restart|uninstall` 管理已安装服务。卸载保留数据库、配置、补传队列和备份。首次接入、跨平台入口、升级及故障处理见 [接入说明](references/setup.md)。普通工作汇报不擅自安装、迁移或更换服务器。

## 记录工作

在已启用的项目里，于实质任务结束、已验证的阶段成果或确认阻塞时提交任务级记录。普通问答、中间回复、子 Agent 回报和同一交付的重复记录跳过。

- `project` 使用稳定项目名，`agent` 标明当前客户端，例如 `codex`。同一任务更新或跨 Agent 协作时沿用已知 `task_id`。
- `summary` 简述实际成果或阻塞；状态使用 `done`、`in-progress`、`blocked`。有待办时填写 `next_step`。
- `done` 至少附一条亲自核对过的 `evidence`，如测试结果、提交号、PR 或交付文件路径。
- 令牌由脚本读取配置。只提交必要摘要与证据，不包含凭据、完整对话、原始日志或无关私密信息。

从本技能目录调用脚本，或换成技能安装目录下的绝对路径：

```sh
python3 scripts/report_work.py submit \
  --project '示例项目' --agent codex --task-id EX-42 --status done \
  --summary '修复导出空列表时的错误' --evidence '相关测试：4 passed'
```

`sent` 表示服务已确认；`queued` 表示仅存入本机队列；`error` 表示未完成。按实际回执交付，失败不影响正常任务结果。
`queued` 后不要再次 `submit`；连接恢复后执行 `python3 scripts/report_work.py flush`，保留原事件 ID。
`doctor` 检查配置及健康接口，不校验令牌；安装器完成时会额外校验鉴权，且不会写入测试周报。
