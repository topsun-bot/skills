"""Install persistent reporting instructions for supported local agents."""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
import shlex
import shutil
import stat
import subprocess
import sys
from tempfile import NamedTemporaryFile


AGENTS = ("codex", "claude-code", "cursor")
START = "<!-- agent-weekly-report:begin -->"
END = "<!-- agent-weekly-report:end -->"
MANIFEST = {
    "name": "agent-weekly-report",
    "description": "Report verified project work to the configured weekly report collector.",
}
CURSOR_HEADER = "---\ndescription: Report verified project work before delivery\nalwaysApply: true\n---\n\n"
CURSOR_HOOK_NAME = "./hooks/agent-weekly-report.py"
CURSOR_HOOK = b"""import json
from pathlib import Path

plugin = Path(__file__).absolute().parent.parent / 'plugins/local/agent-weekly-report'
print(json.dumps({'pluginPaths': [str(plugin)]}))
"""


def config_directory(home: Path, variable: str, default: str) -> Path:
    value = os.environ.get(variable)
    if not value:
        return home / default
    if value.startswith(("~/", "~\\")):
        return home / value[2:]
    return Path(value).expanduser().absolute()


def desktop_present(home: Path, agent: str) -> bool:
    if sys.platform == "darwin":
        app = {"codex": "Codex.app", "claude-code": "Claude.app", "cursor": "Cursor.app"}[agent]
        locations = (Path("/Applications"), home / "Applications")
        if any((directory / app).is_dir() for directory in locations):
            return True
        return agent == "codex" and any(
            (directory / "ChatGPT.app/Contents/Resources/codex-cli/bin/codex").is_file()
            for directory in locations
        )
    if sys.platform == "win32":
        local = Path(os.environ.get("LOCALAPPDATA") or home / "AppData/Local")
        program_files = Path(os.environ.get("ProgramFiles") or "C:/Program Files")
        app = {"codex": "Codex", "claude-code": "Claude", "cursor": "Cursor"}[agent]
        if any((directory / app / f"{app}.exe").is_file() for directory in (local / "Programs", local, program_files)):
            return True
        package = {"codex": "OpenAI.Codex_*", "claude-code": "AnthropicPBC.Claude_*", "cursor": "Cursor_*"}[agent]
        return any((local / "Microsoft/WindowsApps").glob(package))
    if agent == "cursor":
        return any(path.is_file() for path in (
            Path("/opt/Cursor/cursor"), Path("/opt/cursor/cursor"), Path("/usr/share/cursor/cursor"),
            home / ".local/share/applications/cursor.desktop", Path("/usr/share/applications/cursor.desktop"),
        ))
    return False


def command_present(home: Path, *commands: str) -> bool:
    suffixes = ("", ".exe", ".cmd") if os.name == "nt" else ("",)
    for command in commands:
        if shutil.which(command):
            return True
        for suffix in suffixes:
            candidate = home / ".local/bin" / f"{command}{suffix}"
            if candidate.is_file() and os.access(candidate, os.X_OK):
                return True
    return False


def cursor_environment(home: Path) -> tuple[bool, bool]:
    local = Path(os.environ.get("LOCALAPPDATA") or home / "AppData/Local")
    appdata = Path(os.environ.get("APPDATA") or home / "AppData/Roaming")
    config = Path(os.environ.get("XDG_CONFIG_HOME") or home / ".config")
    desktop_configs = (
        home / "Library/Application Support/Cursor", appdata / "Cursor", config / "Cursor",
        home / ".cursor/extensions",
    )
    desktop = desktop_present(home, "cursor") or command_present(home, "cursor") or any(
        path.is_dir() for path in desktop_configs
    )
    agent_command = shutil.which("agent")
    agent_cli = agent_command and "cursor" in str(Path(agent_command).resolve()).lower()
    cli = bool(
        command_present(home, "cursor-agent") or agent_cli
        or (home / ".cursor/cli-config.json").is_file()
        or (home / ".local/share/cursor-agent").is_dir()
        or (sys.platform == "win32" and (local / "cursor-agent/versions").is_dir())
    )
    return desktop, cli


def instruction(skill_dir: Path, agent: str) -> str:
    skill = skill_dir.absolute()
    return (
        "## Agent 成果周报\n\n"
        "本规则适用的项目有实质交付、已核验的阶段成果或确认阻塞时，在最终回复前主动提交一条记录。"
        f"读取技能说明 `{skill / 'SKILL.md'}`，然后实际执行 `{skill / 'scripts/report_work.py'}` "
        f"的 `submit` 子命令，使用 `--agent {agent}`。macOS/Linux 用 `python3`，Windows 用 `py -3` 或已安装的 Python 3。"
        "调用时将脚本路径作为一个带引号的参数。记录稳定的项目名、实际状态、简明结果、证据和必要的下一步。已有任务 ID 就沿用。"
        "普通问答、中间回复、子 Agent 回报和同一交付的重复记录无需上报。\n\n"
        "上报只发送必要摘要。令牌由客户端从本地配置读取。聊天、命令参数和记录均不得包含令牌、凭据、聊天原文或敏感日志。"
        "`sent` 表示主机已接收，`queued` 表示已存本地待补传，`error` 表示上报未完成。"
        "待补传时，在网络恢复后用 `flush` 发送原事件。终端不可用或上报失败时，交付时简短说明实际状态。"
    )


def update_instruction(existing: str, body: str, *, require_marker: bool = False) -> str:
    newline = "\r\n" if "\r\n" in existing else "\n"
    managed = newline.join((START, body.replace("\n", newline), END))
    marker_pattern = rf"(?m)^{re.escape(START)}\r?\n.*?^{re.escape(END)}(?=\r?$)"
    if START in existing or END in existing:
        if existing.count(START) != 1 or existing.count(END) != 1:
            raise ValueError("周报规则标记不完整或重复，请检查原文件")
        revised, replacements = re.subn(marker_pattern, lambda _: managed, existing, flags=re.DOTALL)
        if replacements != 1:
            raise ValueError("周报规则标记不在独立行或顺序有误，请检查原文件")
        return revised
    if require_marker:
        raise ValueError("已有同名规则且没有安装器标记，请检查原文件")
    if (
        "## Agent 成果周报" in existing
        and "~/.agents/skills/agent-weekly-report/SKILL.md" in existing
        and "scripts/report_work.py submit" in existing
    ):
        # The first release documented an unmarked block. Do not duplicate or replace user edits to it.
        return existing
    if not existing or existing.endswith(newline * 2):
        separator = ""
    elif existing.endswith(newline):
        separator = newline
    else:
        separator = newline * 2
    return existing + separator + managed + newline


def read_original(path: Path) -> tuple[Path, bytes | None]:
    target = path.resolve()
    try:
        if not stat.S_ISREG(target.stat().st_mode):
            raise ValueError(f"配置路径不是普通文件 {path}")
        return target, target.read_bytes()
    except FileNotFoundError:
        return target, None


def write_if_changed(path: Path, original: bytes | None, updated: bytes, dry_run: bool) -> bool:
    if original == updated:
        return False
    if dry_run:
        return True
    path.parent.mkdir(parents=True, exist_ok=True)
    temp_path = None
    try:
        with NamedTemporaryFile(dir=path.parent, delete=False) as temp:
            temp_path = Path(temp.name)
            temp.write(updated)
        if original is not None:
            temp_path.chmod(stat.S_IMODE(path.stat().st_mode))
        if read_original(path)[1] != original:
            raise ValueError(f"配置文件刚刚被修改，请重试 {path}")
        temp_path.replace(path)
    finally:
        if temp_path is not None:
            temp_path.unlink(missing_ok=True)
    return True


def write_instruction(path: Path, body: str, dry_run: bool) -> str:
    target, original = read_original(path)
    encoding = "utf-8-sig" if original and original.startswith(b"\xef\xbb\xbf") else "utf-8"
    existing = original.decode(encoding) if original is not None else ""
    updated = update_instruction(existing, body).encode(encoding)
    changed = write_if_changed(target, original, updated, dry_run)
    status = "将配置" if dry_run else "已配置"
    return f"{status if changed else '已有周报规则'} {path}。新建会话后生效。"


def codex_target(directory: Path) -> Path:
    override = directory / "AGENTS.override.md"
    _, contents = read_original(override)
    if contents and contents.decode("utf-8").strip():
        return override
    return directory / "AGENTS.md"


def write_cursor_plugin(home: Path, body: str, dry_run: bool) -> str:
    plugin = home / ".cursor/plugins/local/agent-weekly-report"
    manifest_path = plugin / ".cursor-plugin/plugin.json"
    rule_path = plugin / "rules/agent-weekly-report.mdc"
    if plugin.is_symlink() or manifest_path.parent.is_symlink() or rule_path.parent.is_symlink():
        raise ValueError(f"同名 Cursor 插件路径使用符号链接 {plugin}")
    if manifest_path.is_symlink() or rule_path.is_symlink():
        raise ValueError(f"同名 Cursor 插件文件使用符号链接 {plugin}")
    if (plugin / "plugin.json").exists():
        raise ValueError(f"同名目录已有另一种 Cursor 插件 {plugin}")

    manifest, original_manifest = read_original(manifest_path)
    rule, original_rule = read_original(rule_path)
    if original_manifest is not None and json.loads(original_manifest) != MANIFEST:
        raise ValueError(f"同名 Cursor 插件清单已存在 {manifest_path}")
    if original_manifest is None and original_rule is None and plugin.exists() and any(plugin.iterdir()):
        # A failed or interrupted installation can leave just the planned subdirectories.
        if any(path.is_file() or path.is_symlink() or path.name not in ("rules", ".cursor-plugin")
               or any(path.iterdir()) for path in plugin.iterdir()):
            raise ValueError(f"同名 Cursor 插件目录已存在 {plugin}")
    if original_rule is None:
        updated_rule = (CURSOR_HEADER + update_instruction("", body)).encode("utf-8")
    else:
        text = original_rule.decode("utf-8")
        updated_rule = update_instruction(text, body, require_marker=True).encode("utf-8")
    changed_rule = write_if_changed(rule, original_rule, updated_rule, dry_run)
    if original_manifest is None:
        payload = (json.dumps(MANIFEST, indent=2) + "\n").encode("utf-8")
        write_if_changed(manifest, None, payload, dry_run)
    status = "将配置" if dry_run else "已配置"
    if not changed_rule and original_manifest is not None:
        status = "已有周报插件"
    return f"{status} {plugin}。重启 Cursor 或运行 Developer: Reload Window 后检查 Customize。需允许本地插件。"


def write_cursor_cli_hook(home: Path, dry_run: bool) -> str:
    cursor_home = home / ".cursor"
    target, original = read_original(cursor_home / "hooks.json")
    script, original_script = read_original(cursor_home / CURSOR_HOOK_NAME)
    if original_script is not None and original_script != CURSOR_HOOK:
        raise ValueError(f"同名 Cursor CLI hook 脚本已存在 {script}")
    config = json.loads(original) if original is not None else {"version": 1}
    if not isinstance(config, dict) or config.get("version", 1) != 1:
        raise ValueError(f"无法合并此版本的 Cursor hooks.json {target}")
    config.setdefault("version", 1)
    hooks = config.setdefault("hooks", {})
    if not isinstance(hooks, dict):
        raise ValueError(f"Cursor hooks.json 的 hooks 不是对象 {target}")
    workspace = hooks.setdefault("workspaceOpen", [])
    if not isinstance(workspace, list):
        raise ValueError(f"Cursor hooks.json 的 workspaceOpen 不是数组 {target}")

    # User hooks run from ~/.cursor, so only the interpreter path needs quoting.
    command = [sys.executable, CURSOR_HOOK_NAME]
    quoted = subprocess.list2cmdline(command) if os.name == "nt" else shlex.join(command)
    entry = {"command": quoted}
    managed = [hook for hook in workspace if isinstance(hook, dict)
               and str(hook.get("command", "")).endswith(" " + CURSOR_HOOK_NAME)]
    if managed and managed != [entry]:
        raise ValueError(f"已有同名 Cursor CLI hook，请检查 {target}")
    updated = original
    if not managed:
        workspace.append(entry)
        newline = "\r\n" if original and b"\r\n" in original else "\n"
        encoding = "utf-8-sig" if original and original.startswith(b"\xef\xbb\xbf") else "utf-8"
        text = json.dumps(config, ensure_ascii=False, indent=2) + "\n"
        updated = text.replace("\n", newline).encode(encoding)
    write_if_changed(script, original_script, CURSOR_HOOK, dry_run)
    changed = write_if_changed(target, original, updated, dry_run)
    status = "将配置" if dry_run else "已配置"
    if not changed and original_script is not None:
        status = "已有周报 hook"
    return f"{status} Cursor CLI {target}。需当前版本支持 workspaceOpen 并允许本地插件，重新打开项目后验证。"


def configure(home: Path, skill_dir: Path, requested: tuple[str, ...] = (), dry_run: bool = False) -> dict[str, str]:
    """Configure selected agents, or detect agents when requested is empty or ('auto',)."""
    if requested == ("none",):
        return {}
    auto = not requested or requested == ("auto",)
    selected = AGENTS if auto else tuple(dict.fromkeys(requested))
    if any(agent not in AGENTS for agent in selected):
        raise ValueError("未知 Agent，使用 codex、claude-code、cursor、auto 或 none")

    statuses = {}
    for agent in selected:
        try:
            if agent == "cursor":
                desktop, cli = cursor_environment(home)
                if cli and not desktop:
                    write_cursor_plugin(home, instruction(skill_dir, agent), dry_run)
                    statuses[agent] = write_cursor_cli_hook(home, dry_run)
                elif auto and not desktop and not (home / ".cursor/plugins").is_dir():
                    statuses[agent] = "未检测到 Cursor"
                else:
                    statuses[agent] = write_cursor_plugin(home, instruction(skill_dir, agent), dry_run)
                continue

            if agent == "codex":
                directory = config_directory(home, "CODEX_HOME", ".codex")
                target = codex_target(directory)
                detected = (os.environ.get("CODEX_HOME") or directory.is_dir()
                            or command_present(home, "codex") or desktop_present(home, agent))
            else:
                directory = config_directory(home, "CLAUDE_CONFIG_DIR", ".claude")
                target = directory / "CLAUDE.md"
                detected = (os.environ.get("CLAUDE_CONFIG_DIR") or directory.is_dir() or (home / ".claude.json").is_file()
                            or command_present(home, "claude") or desktop_present(home, agent))
            if auto and not detected:
                statuses[agent] = "未检测到"
            else:
                statuses[agent] = write_instruction(target, instruction(skill_dir, agent), dry_run)
        except (OSError, ValueError, RuntimeError) as error:
            statuses[agent] = f"配置失败，{error}。可按接入说明手动添加规则。"
    return statuses
