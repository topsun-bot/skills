# Agent 工作周报 · 纯 Python 完整部署包

一个 ZIP 包含 **Skill + 客户端 + 本机服务器 + 中文周报网页 + 自启动安装器**。
不需要另外搭建服务器，不需要填写地址或令牌，不需要安装 Python 第三方包。

**唯一前提：电脑已安装 Python 3.10 或以上。此 ZIP 不包含 Python 解释器。**

## 一条 Python 命令部署

先完整解压 ZIP，再进入 `agent-weekly-report` 文件夹。

| 系统 | 操作 |
| --- | --- |
| Linux / macOS | 在该文件夹打开终端，运行 `python3 install.py` |
| Windows | 在该文件夹打开终端，运行 `py -3 install.py` 或 `python install.py` |

包内只提供 Python 源码、技能说明和文本校验文件，没有 EXE、二进制依赖、Shell、CMD、BAT、COMMAND 或 VBS 启动器。
安装器不需要管理员权限。所有 Python 文件均由解释器运行，不设置可执行权限。

安装会自动完成：

1. 将完整技能和服务器复制到当前用户的 `~/.agents/skills/agent-weekly-report`。
2. 生成独立随机令牌并保存到本机私有配置。
3. 选择空闲端口（优先 8765），启动仅本机可访问的服务器。
4. 验证服务健康和令牌，不产生虚假的周报记录。
5. 配置检测到的 Codex、Claude Code、Cursor 的上报规则。
6. 配置登录自启动，并打开周报网页。

默认地址是 **http://127.0.0.1:8765/**；端口占用时会自动换到空闲端口，**以安装结束输出为准**。
安装成功后可以删除解压目录，实际服务运行在技能安装目录。

## 怎么用

Codex / Claude Code 新建会话；Cursor 重新加载窗口，并允许本地插件。
随后正常安排任务，可明确写：

> 项目叫 G1-Work，完成这个修复并验证，把结果记录到周报。

Agent 会根据常驻规则记录实际交付、阶段成果或明确阻塞；普通问答跳过。
自动触发取决于 Agent 是否加载规则、具备终端权限。没有终端能力的客户端不能自动上报。
豆包工作等支持导入本地技能的客户端可以导入整个技能文件夹，再按 `SKILL.md` 使用；其运行环境必须能访问本机脚本和服务。

打开周报网页，按周查看各项目的完成项、进行中事项与阻塞。同一项目和任务 ID 展示所选周的最新记录。
刷新可看到新记录，浏览器“打印 → 保存为 PDF”可导出周报。

## 启动、停止、升级、卸载

以下命令在解压目录或已安装技能目录运行。Windows 将 `python3` 换成 `py -3`。

```bash
python3 install.py status
python3 install.py start
python3 install.py stop
python3 install.py restart

# 解压新版后再次安装：保留已有令牌、端口、数据和待补传记录
python3 install.py

# 停止服务、取消自启动、移除本安装器管理的规则和技能
# 保留数据库、令牌配置、待补传记录和升级备份
python3 install.py uninstall
```

Linux 使用 systemd 用户服务，macOS 使用 LaunchAgent，Windows 使用当前用户的登录计划任务。
Python 安装器生成系统服务配置，Windows 计划任务直接调用 Python，不生成其他语言的启动脚本。
均在用户登录后启动；没有启用未登录开机运行。Linux 和 macOS 对异常退出配置重启。
Windows 的登录计划任务仅负责登录启动，异常退出后可运行 `install.py start`。
Linux 若没有可用的 systemd 用户服务，会明确提示仅后台运行，并给出手动启动方式。

常用选项：

```bash
python3 install.py --no-browser          # 不打开浏览器，适合让 Agent 部署
python3 install.py --agents codex        # 仅配置 Codex
python3 install.py --agents none         # 不配置任何 Agent 规则
python3 install.py --port 8877           # 首次部署指定端口
python3 install.py --no-autostart        # 不设置登录自启动
python3 install.py --dry-run             # 只预览，不修改文件
```

## 数据与故障处理

数据保存在本机，不发送到任何云服务；网页只监听回环地址，其他电脑不能访问。
配置文件含令牌，不要分享或上传。备份、补传队列和报错说明见 [接入说明](references/setup.md)。

```bash
# 从技能目录检查客户端和补传（安装器已经自动完成首次配置）
python3 scripts/report_work.py doctor
python3 scripts/report_work.py flush
```

**验证范围：Linux 提供完整实机部署验收；macOS、Windows 提供安装和自启动实现，但当前构建环境未做实机验证。**
本包使用 Python 标准库，Windows 无 IANA 时区库时以 UTC+08:00 计算上海周报，适合当代工作记录。

从源代码运行测试：`python3 -m unittest discover -s tests -v`。测试创建临时配置和数据库，不改动真实周报。
