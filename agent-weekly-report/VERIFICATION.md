# 版本 1.0.0 验证范围

- Linux / Python 3.10：完整测试 16 项通过，涵盖首次部署、升级保留数据、停止/启动、卸载保留数据与队列、显式端口冲突、保留远端配置、部分 Agent 配置失败后的清理、鉴权、去重、上海跨周归档、HTML 转义与断线补传。
- 独立 Agent 按 Skill 说明完成空目录部署、真实上报、停启、离线排队和卸载，结果符合文档。
- Linux systemd 用户服务已实机部署并验证 active/enabled；兼容升级保留了此前的全部周报记录。
- macOS LaunchAgent plist 已解析验证参数与路径。
- Windows 登录任务 XML 已通过 Microsoft 官方 Task Scheduler XSD 校验，任务直接调用 Python。
- macOS / Windows 没有在对应操作系统实机运行；配置格式验证不等于实机兼容性保证。
- Skill frontmatter 校验通过。
- 分发包只包含 Python 源码、Markdown 文档、版本与文本校验清单；文件均不设置可执行权限。
- 不包含 Python 解释器、EXE、Shell/CMD/BAT/COMMAND/VBS 启动器、第三方二进制包、用户令牌、数据库、日志或字节码缓存。

复现测试：在解压目录运行 `python3 -B -m unittest discover -s tests -v`。
Python 运行脚本本身无需第三方依赖；发布时的额外 XML Schema 校验工具不属于运行依赖，也不包含在包中。
