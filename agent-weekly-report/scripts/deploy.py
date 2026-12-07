"""Install, manage and remove a private local weekly-report deployment."""
import argparse
from datetime import datetime
from http.client import HTTPException
import json
import os
from pathlib import Path
import plistlib
import re
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from urllib.error import HTTPError
from urllib.request import Request, ProxyHandler, build_opener
import webbrowser
import xml.etree.ElementTree as ET

import configure_agents
import report_work

PACKAGE = Path(__file__).resolve().parents[1]
NAME = 'agent-weekly-report'
VERSION = '1.0.0'
MARKER = 'agent-weekly-report:managed'
PROBE_ERROR = {'error': 'event_id must be nonempty text of at most 36 characters'}


def locations(root):
    config = root / '.config' / NAME
    return {'root': root, 'config': config, 'server': config / 'server.json',
            'client': config / 'client.json', 'state': config / 'installation.json',
            'runtime': root / '.agents/skills' / NAME,
            'data': root / '.local/share' / NAME, 'log': config / 'server.log'}


def read_json(path, default=None):
    if path.is_symlink():
        raise ValueError(f'配置不能是符号链接：{path}')
    if not path.exists():
        return default
    try:
        data = json.loads(path.read_text(encoding='utf-8-sig'))
    except (UnicodeError, ValueError):
        raise ValueError(f'配置无法解析，请检查：{path}') from None
    if not isinstance(data, dict):
        raise ValueError(f'配置必须是 JSON 对象：{path}')
    return data


def write_private(path, value):
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    payload = (json.dumps(value, ensure_ascii=False, indent=2) + '\n').encode()
    write_bytes(path, payload, private=True)


def write_bytes(path, payload, private=False):
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    if path.is_symlink():
        raise ValueError(f'不覆盖符号链接：{path}')
    temp = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
            temp = Path(f.name)
            f.write(payload)
            f.flush()
            os.fsync(f.fileno())
        temp.chmod(0o600 if private else 0o644)
        temp.replace(path)
    finally:
        if temp:
            temp.unlink(missing_ok=True)


def api(config, path='/healthz', payload=None):
    headers = {}
    data = None
    if payload is not None:
        data = json.dumps(payload).encode()
        headers = {'Authorization': 'Bearer ' + config['token'], 'Content-Type': 'application/json'}
    request = Request(f'http://127.0.0.1:{config["port"]}{path}', data=data, headers=headers)
    opener = build_opener(ProxyHandler({}), report_work.NoRedirect())
    try:
        response = opener.open(request, timeout=1)
    except HTTPError as exc:
        response = exc
    with response:
        body = response.read(65537)
        if len(body) > 65536:
            raise ValueError('服务返回的数据过大')
        return response.status, json.loads(body)


def healthy(config):
    try:
        status, body = api(config)
        return isinstance(body, dict) and status == 200 and body.get('ok') is True and body.get('instance_id') == config.get('instance_id')
    except (OSError, ValueError, HTTPException):
        return False


def authenticate(config):
    status, body = api(config, '/api/reports', {})
    if status != 400 or body != PROBE_ERROR:
        raise ValueError('本机服务未通过鉴权验收；未向它发送工作记录')


def port_available(port):
    try:
        with socket.socket() as sock:
            if os.name != 'nt':
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.bind(('127.0.0.1', port))
            return sock.getsockname()[1]
    except OSError:
        return None


def choose_port(requested):
    if requested is not None:
        port = port_available(requested)
        if port is None:
            raise ValueError(f'端口 {requested} 已被占用；请使用 --port 指定其他端口')
        return port
    for candidate in range(8765, 8800):
        if port_available(candidate):
            return candidate
    raise ValueError('8765–8799 端口均不可用，请使用 --port 指定端口')


def run(command, check=True):
    result = subprocess.run(command, capture_output=True, text=True, timeout=20)
    if check and result.returncode:
        raise ValueError(f'系统服务命令失败：{command[0]}；请查看 {NAME} 的系统服务状态')
    return result


def systemd_quote(value):
    return '"' + str(value).replace('\\', '\\\\').replace('"', '\\"').replace('%', '%%') + '"'


def autostart_spec(paths, platform=None, windows_sid=None):
    platform = platform or sys.platform
    root, runtime, config = paths['root'], paths['runtime'], paths['server']
    python = Path(sys.executable).resolve()
    command = [str(python), '-B', str(runtime / 'scripts/server.py'), '--config', str(config)]
    if platform.startswith('linux'):
        path = root / '.config/systemd/user' / (NAME + '.service')
        content = (f'# {MARKER}\n[Unit]\nDescription=Local Agent Weekly Report Collector\n\n[Service]\n'
                   'Type=simple\nExecStart=' + ' '.join(map(systemd_quote, command)) + '\n'
                   'Restart=on-failure\nRestartSec=3\nUMask=0077\nNoNewPrivileges=true\n\n'
                   '[Install]\nWantedBy=default.target\n').encode()
        return {'kind': 'systemd', 'path': str(path)}, content
    if platform == 'darwin':
        label = 'com.agent-weekly-report.collector'
        path = root / 'Library/LaunchAgents' / (label + '.plist')
        content = plistlib.dumps({'Label': label, 'ProgramArguments': command, 'RunAtLoad': True,
                                 'KeepAlive': {'SuccessfulExit': False}, 'ThrottleInterval': 3,
                                 'StandardOutPath': str(paths['log']), 'StandardErrorPath': str(paths['log']),
                                 'Umask': 0o077, 'Comment': MARKER})
        return {'kind': 'launchd', 'path': str(path), 'label': label}, content
    if platform == 'win32':
        # Task Scheduler runs Python directly; no CMD, BAT, VBS or binary launcher.
        pythonw = python.with_name('pythonw.exe')
        if pythonw.is_file():
            command[0] = str(pythonw)
        if windows_sid is None:
            result = run(['whoami', '/user', '/fo', 'csv', '/nh'])
            match = re.search(r'S-1-(?:\d+-)+\d+', result.stdout)
            if not match:
                raise ValueError('无法获取当前 Windows 用户 SID，未创建自启动任务')
            windows_sid = match.group()
        label = 'AgentWeeklyReport-' + windows_sid
        path = paths['config'] / 'windows-task.xml'
        task = ET.Element('Task', version='1.3', xmlns='http://schemas.microsoft.com/windows/2004/02/mit/task')
        registration = ET.SubElement(task, 'RegistrationInfo')
        ET.SubElement(registration, 'Description').text = MARKER
        trigger = ET.SubElement(ET.SubElement(task, 'Triggers'), 'LogonTrigger')
        ET.SubElement(trigger, 'Enabled').text = 'true'
        ET.SubElement(trigger, 'UserId').text = windows_sid
        principal = ET.SubElement(ET.SubElement(task, 'Principals'), 'Principal', id='Author')
        ET.SubElement(principal, 'UserId').text = windows_sid
        ET.SubElement(principal, 'LogonType').text = 'InteractiveToken'
        ET.SubElement(principal, 'RunLevel').text = 'LeastPrivilege'
        settings = ET.SubElement(task, 'Settings')
        for key, value in [('MultipleInstancesPolicy','IgnoreNew'), ('DisallowStartIfOnBatteries','false'),
                           ('StopIfGoingOnBatteries','false'), ('ExecutionTimeLimit','PT0S'), ('Enabled','true')]:
            ET.SubElement(settings, key).text = value
        action = ET.SubElement(ET.SubElement(task, 'Actions', Context='Author'), 'Exec')
        ET.SubElement(action, 'Command').text = command[0]
        ET.SubElement(action, 'Arguments').text = subprocess.list2cmdline(command[1:])
        ET.SubElement(action, 'WorkingDirectory').text = str(runtime)
        return {'kind': 'windows', 'path': str(path), 'label': label}, ET.tostring(task, encoding='utf-16', xml_declaration=True)
    return {'kind': 'manual'}, b''


def owned_autostart(spec, paths):
    path = Path(spec.get('path', ''))
    if not spec.get('path') or not path.exists():
        return True
    if path.is_symlink():
        return False
    data = path.read_bytes()
    if spec['kind'] == 'windows':
        return MARKER in data.decode('utf-16', errors='replace')
    text = data.decode('utf-8', errors='replace')
    # Accept the local collector deployed before this all-in-one bundle existed.
    legacy = ('Description=Local Agent Weekly Report Collector' in text and str(paths['server']) in text
              and 'agent-weekly-report-server/server.py' in text)
    return MARKER in text or legacy


def select_autostart(paths, disabled):
    if disabled:
        return {'kind': 'manual'}, b''
    spec, content = autostart_spec(paths)
    if spec['kind'] == 'systemd':
        if not shutil.which('systemctl') or run(['systemctl', '--user', 'show-environment'], check=False).returncode:
            print('当前环境没有可用的 systemd 用户服务：本次后台运行，未设置登录自启动。')
            return {'kind': 'manual'}, b''
    if not owned_autostart(spec, paths):
        raise ValueError(f'同名自启动文件不属于此安装器，已保留：{spec["path"]}')
    if spec['kind'] == 'windows':
        existing = run(['schtasks', '/Query', '/TN', spec['label'], '/XML'], check=False)
        if existing.returncode == 0 and (MARKER not in existing.stdout or str(paths['server']) not in existing.stdout):
            raise ValueError('同名 Windows 计划任务不属于此安装器，已保留')
    return spec, content


def stop_service(paths, config, state):
    spec = state.get('autostart', {'kind': 'manual'})
    if spec['kind'] == 'systemd' and owned_autostart(spec, paths):
        run(['systemctl', '--user', 'stop', NAME + '.service'])
    elif spec['kind'] == 'launchd' and owned_autostart(spec, paths):
        run(['launchctl', 'bootout', f'gui/{os.getuid()}/{spec["label"]}'], check=False)
    if healthy(config):
        authenticate(config)
        try:
            status, _ = api(config, '/api/shutdown', {})
        except (OSError, ValueError, HTTPException):
            status = 0
        if status not in (0, 200):
            raise ValueError('已有旧版服务不支持安全停止，请先停止旧服务后重试')
    deadline = time.monotonic() + 8
    while time.monotonic() < deadline:
        if port_available(config['port']):
            return
        time.sleep(0.1)
    raise ValueError('服务端口仍被占用，未强制结束任何未知进程')


def start_service(paths, config, state):
    if healthy(config):
        authenticate(config)
        return
    if not port_available(config['port']):
        raise ValueError('配置的端口被其他进程占用；请先检查占用情况')
    spec = state.get('autostart', {'kind': 'manual'})
    if not owned_autostart(spec, paths):
        raise ValueError('自启动文件已被其他程序替换，未启动')
    if spec['kind'] == 'systemd':
        run(['systemctl', '--user', 'daemon-reload'])
        run(['systemctl', '--user', 'enable', NAME + '.service'])
        run(['systemctl', '--user', 'start', NAME + '.service'])
    elif spec['kind'] == 'launchd':
        run(['launchctl', 'bootstrap', f'gui/{os.getuid()}', spec['path']])
    elif spec['kind'] == 'windows':
        run(['schtasks', '/Create', '/TN', spec['label'], '/XML', spec['path'], '/F'])
        run(['schtasks', '/Run', '/TN', spec['label']])
    else:
        command = [sys.executable, '-B', str(paths['runtime'] / 'scripts/server.py'), '--config', str(paths['server'])]
        options = {'creationflags': subprocess.CREATE_NO_WINDOW} if os.name == 'nt' else {'start_new_session': True}
        with paths['log'].open('ab') as log:
            subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=log, stderr=log, **options)
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        if healthy(config):
            authenticate(config)
            return
        time.sleep(0.1)
    raise ValueError(f'服务未通过启动验收，请检查：{paths["log"]}（systemd 模式可用 journalctl --user）')


def remove_autostart(paths, spec):
    if spec.get('kind') == 'manual' or not spec.get('path'):
        return
    if not owned_autostart(spec, paths):
        raise ValueError('自启动文件被修改，已保留；请手动检查后移除')
    if spec['kind'] == 'systemd':
        run(['systemctl', '--user', 'disable', NAME + '.service'])
    elif spec['kind'] == 'windows':
        run(['schtasks', '/Delete', '/TN', spec['label'], '/F'])
    Path(spec['path']).unlink(missing_ok=True)
    if spec['kind'] == 'systemd':
        run(['systemctl', '--user', 'daemon-reload'])


def rule_paths(root):
    codex = configure_agents.config_directory(root, 'CODEX_HOME', '.codex')
    claude = configure_agents.config_directory(root, 'CLAUDE_CONFIG_DIR', '.claude')
    plugin = root / '.cursor/plugins/local' / NAME
    return {'codex': [configure_agents.codex_target(codex)], 'claude-code': [claude / 'CLAUDE.md'],
            'cursor': [plugin / 'rules/agent-weekly-report.mdc', plugin / '.cursor-plugin/plugin.json',
                       root / '.cursor/hooks.json', root / '.cursor/hooks/agent-weekly-report.py']}


def owns_rule(path):
    if not path.is_file():
        return False
    try:
        if path.suffix in ('.md', '.mdc'):
            text = path.read_text(encoding='utf-8-sig')
            return configure_agents.START in text and configure_agents.END in text
        if path.name == 'plugin.json':
            return read_json(path) == configure_agents.MANIFEST
        if path.name == 'hooks.json':
            hooks = read_json(path).get('hooks', {}).get('workspaceOpen', [])
            return any(isinstance(item, dict) and str(item.get('command', '')).endswith(' ' + configure_agents.CURSOR_HOOK_NAME)
                       for item in hooks)
        if path.name == 'agent-weekly-report.py':
            return path.read_bytes() == configure_agents.CURSOR_HOOK
    except (OSError, ValueError, TypeError, AttributeError):
        return False
    return False


def install_rules(paths, agents, backup):
    if agents == ('none',):
        return []
    candidates = rule_paths(paths['root'])
    for group in candidates.values():
        for file in group:
            if file.is_file():
                name = secrets.token_hex(4) + '-' + file.name
                shutil.copy2(file, backup / name)
    statuses = configure_agents.configure(paths['root'], paths['runtime'], agents)
    changed = [str(path) for agent in statuses for path in candidates[agent] if owns_rule(path)]
    # A later platform failure must not hide earlier writes from uninstall.
    state = read_json(paths['state'], {})
    state['rule_paths'] = sorted(set(state.get('rule_paths', []) + changed))
    write_private(paths['state'], state)
    for agent, message in statuses.items():
        print(f'{agent}：{message}')
    if any(message.startswith('配置失败') for message in statuses.values()):
        raise ValueError('服务已启动，但部分 Agent 规则配置失败；成功写入的规则已登记，可修复后重装或正常卸载')
    return changed


def remove_rules(paths, managed):
    for name in managed:
        path = Path(name)
        if not path.is_file():
            continue
        if path.suffix in ('.md', '.mdc'):
            text = path.read_text(encoding='utf-8-sig')
            pattern = r'(?ms)^<!-- agent-weekly-report:begin -->\r?\n.*?^<!-- agent-weekly-report:end -->\r?\n?'
            revised, count = re.subn(pattern, '', text)
            if count:
                write_bytes(path, revised.encode('utf-8'))
        elif path.name == 'plugin.json':
            if read_json(path) == configure_agents.MANIFEST:
                path.unlink()
        elif path.name == 'hooks.json':
            value = read_json(path)
            workspace = value.get('hooks', {}).get('workspaceOpen', [])
            kept = [item for item in workspace if not (isinstance(item, dict) and str(item.get('command', '')).endswith(' ' + configure_agents.CURSOR_HOOK_NAME))]
            if kept != workspace:
                value['hooks']['workspaceOpen'] = kept
                write_private(path, value)
        elif path.name == 'agent-weekly-report.py' and path.read_bytes() == configure_agents.CURSOR_HOOK:
            path.unlink()


def install(paths, args):
    if args.dry_run:
        print(f'将安装完整技能与服务器：{paths["runtime"]}\n配置：{paths["config"]}\n数据：{paths["data"]}')
        print('正式安装将自动生成或沿用令牌，并验证服务；本次未修改文件。')
        return
    old = read_json(paths['server'])
    client = read_json(paths['client'])
    old_state = read_json(paths['state'], {})
    if client and not old:
        raise ValueError('已有独立客户端配置，已保留。请先备份并迁移现有接入，或使用隔离 --root 测试')
    if old:
        port = old.get('port', 8765)
        if args.port not in (None, port):
            raise ValueError('已有安装保留原端口；请先停止服务并编辑 server.json 和 client.json 后再安装')
        if client and (client.get('url') != f'http://127.0.0.1:{port}' or client.get('token') != old.get('token')):
            raise ValueError('客户端与本机服务配置不一致，已保留原配置；请先检查')
        config = dict(old)
        config.setdefault('port', port)
        if not port_available(port):
            if not healthy(config):
                raise ValueError('旧配置对应端口未返回本服务身份，未覆盖或停止未知服务')
            authenticate(config)
        if not old_state:
            legacy, _ = autostart_spec(paths)
            if legacy.get('path') and Path(legacy['path']).is_file() and owned_autostart(legacy, paths):
                old_state = {'autostart': legacy}
    else:
        config = {'port': choose_port(args.port), 'token': secrets.token_urlsafe(48),
                  'database': str(paths['data'] / 'reports.sqlite3'), 'timezone': 'Asia/Shanghai'}
    spec, service_content = select_autostart(paths, args.no_autostart)
    config.setdefault('instance_id', secrets.token_hex(16))
    config['allow_shutdown'] = True
    if old:
        stop_service(paths, old, old_state)
    paths['config'].mkdir(parents=True, exist_ok=True, mode=0o700)
    paths['data'].mkdir(parents=True, exist_ok=True, mode=0o700)
    backup = paths['config'] / 'backups' / (datetime.now().strftime('%Y%m%d-%H%M%S') + '-' + secrets.token_hex(3))
    backup.mkdir(parents=True, mode=0o700)
    for name in ('server', 'client', 'state'):
        if paths[name].is_file():
            shutil.copy2(paths[name], backup / paths[name].name)
    if paths['runtime'].is_symlink():
        raise ValueError('技能安装目录是符号链接，未覆盖')
    # Read the source before moving an installed copy during a self-update.
    stage = Path(tempfile.mkdtemp(prefix='weekly-stage-', dir=paths['config']))
    try:
        for relative in ['SKILL.md', 'README.md', 'VERSION', 'install.py', 'scripts', 'references']:
            source = PACKAGE / relative
            target = stage / relative
            if source.is_dir():
                shutil.copytree(source, target, ignore=shutil.ignore_patterns('__pycache__', '*.pyc'))
            else:
                shutil.copy2(source, target)
        paths['runtime'].parent.mkdir(parents=True, exist_ok=True)
        if paths['runtime'].exists():
            shutil.move(str(paths['runtime']), str(backup / 'previous-skill'))
        shutil.move(str(stage), str(paths['runtime']))
    finally:
        if stage.exists():
            shutil.rmtree(stage)
    previous_spec = old_state.get('autostart', {'kind': 'manual'})
    if previous_spec != spec:
        remove_autostart(paths, previous_spec)
    if spec.get('path'):
        write_bytes(Path(spec['path']), service_content)
    write_private(paths['server'], config)
    client = {**(client or {}), 'url': f'http://127.0.0.1:{config["port"]}', 'token': config['token'],
              'machine': (client or {}).get('machine', socket.gethostname())}
    write_private(paths['client'], client)
    state = {'bundle_version': VERSION, 'autostart': spec, 'rule_paths': old_state.get('rule_paths', [])}
    write_private(paths['state'], state)
    start_service(paths, config, state)
    state['rule_paths'] = sorted(set(state['rule_paths'] + install_rules(paths, args.agents, backup)))
    write_private(paths['state'], state)
    print(f'部署成功：{client["url"]}/\n完整技能：{paths["runtime"]}\n服务健康与令牌验收通过；没有写入测试周报。')
    print('自启动：' + {'systemd': 'Linux 用户登录后启动', 'launchd': 'macOS 用户登录后启动',
                       'windows': 'Windows 用户登录后启动', 'manual': '未启用（使用 install.py start 启动）'}[spec['kind']])
    print('Agent 规则在新会话生效；Cursor 需重载窗口并允许本地插件。')
    if not args.no_browser:
        webbrowser.open(client['url'] + '/')


def parse_args():
    parser = argparse.ArgumentParser(description='本机周报完整技能：自动部署服务器、客户端与 Agent 规则，无需填写令牌。')
    parser.add_argument('action', nargs='?', default='install', choices=['install', 'status', 'start', 'stop', 'restart', 'uninstall'])
    parser.add_argument('--root', type=Path, default=Path.home(), help='隔离测试的用户目录；自定义目录需 --no-autostart --agents none')
    parser.add_argument('--port', type=int, help='新安装端口，默认从 8765 选择；0 为随机空闲端口')
    parser.add_argument('--agents', default='auto', help='auto、none，或 codex,claude-code,cursor')
    parser.add_argument('--no-autostart', action='store_true', help='后台运行但不配置登录自启动')
    parser.add_argument('--no-browser', action='store_true', help='不自动打开浏览器')
    parser.add_argument('--dry-run', action='store_true', help='只预览安装路径，不写文件')
    args = parser.parse_args()
    args.root = args.root.expanduser().resolve()
    args.agents = tuple(dict.fromkeys(s.strip() for s in args.agents.split(',')))
    if args.agents not in (('auto',), ('none',)) and not all(s in configure_agents.AGENTS for s in args.agents):
        parser.error('Agent 名称无效')
    if args.root != Path.home().resolve() and (not args.no_autostart or args.agents != ('none',)):
        parser.error('隔离 --root 必须同时使用 --no-autostart --agents none')
    if args.port is not None and not 0 <= args.port <= 65535:
        parser.error('端口必须在 0–65535 之间')
    if args.dry_run and args.action != 'install':
        parser.error('--dry-run 只适用于 install')
    return args


def main():
    args = parse_args()
    os.umask(0o077)
    paths = locations(args.root)
    try:
        if args.action == 'install':
            install(paths, args)
            return 0
        config = read_json(paths['server'])
        state = read_json(paths['state'], {})
        if not config:
            if args.action == 'stop':
                print('本目录尚未部署，无需停止。')
                return 0
            raise ValueError('尚未部署，请先运行 python3 install.py')
        if args.action == 'status':
            is_healthy = healthy(config)
            print(json.dumps({'running': is_healthy, 'url': f'http://127.0.0.1:{config["port"]}/',
                              'autostart': state.get('autostart', {}).get('kind', 'unknown')}, ensure_ascii=False))
            return 0 if is_healthy else 1
        if args.action in ('stop', 'restart', 'uninstall'):
            stop_service(paths, config, state)
        if args.action in ('start', 'restart'):
            start_service(paths, config, state)
        if args.action == 'uninstall':
            if not state.get('bundle_version'):
                raise ValueError('缺少本安装器的安装清单，服务已停止；未删除未知文件')
            remove_autostart(paths, state.get('autostart', {'kind': 'manual'}))
            remove_rules(paths, state.get('rule_paths', []))
            if paths['runtime'].is_symlink():
                raise ValueError('技能目录为符号链接，未删除')
            if paths['runtime'].exists():
                shutil.rmtree(paths['runtime'])
            paths['state'].unlink(missing_ok=True)
            print('已卸载技能与自启动规则，周报数据库、令牌配置、队列与备份均保留。')
        else:
            print(f'{args.action} 完成。')
        return 0
    except (ValueError, OSError, HTTPException, subprocess.SubprocessError) as exc:
        # Never print configuration objects, request headers, or credential values.
        reason = str(exc) if isinstance(exc, ValueError) else f'本机操作失败（{type(exc).__name__}），请检查文件权限和服务日志'
        print('未完成：' + reason, file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
