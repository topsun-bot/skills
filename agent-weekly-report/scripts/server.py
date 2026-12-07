"""Loopback-only collector compatible with agent-weekly-report clients."""
import argparse
from collections import defaultdict
from datetime import date, datetime, time, timedelta, timezone
from html import escape
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import hmac
import json
import os
from pathlib import Path
import re
import sqlite3
import threading
from urllib.parse import parse_qs, urlsplit
from uuid import UUID
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

MAX_BODY = 64 * 1024
STATUSES = {'done': '已完成', 'in-progress': '进行中', 'blocked': '有阻塞'}
STYLE = """
:root{color-scheme:light;--ink:#172b3a;--muted:#62727e;--line:#dce4e8;--accent:#146757}
*{box-sizing:border-box}body{margin:0;background:#f3f6f5;color:var(--ink);font:15px/1.65 system-ui,sans-serif}
main{max-width:1080px;margin:0 auto;padding:40px 24px 70px}header{display:flex;justify-content:space-between;gap:24px;align-items:center}
h1{font-size:32px;margin:5px 0}h2{font-size:21px;margin:32px 0 14px}h3{font-size:17px;margin:0 0 12px;overflow-wrap:anywhere}
p{margin:6px 0}.eyebrow{font-size:12px;letter-spacing:.12em;color:var(--accent);font-weight:700}.muted{color:var(--muted);font-size:13px}
form{display:flex;gap:8px;align-items:center;flex-wrap:wrap}input,button,.link{font:inherit;border:1px solid var(--line);border-radius:7px;padding:8px 12px;background:white;color:var(--ink)}
button{background:var(--accent);color:white;border-color:var(--accent);cursor:pointer}a{color:var(--accent);text-decoration:none}
nav{display:flex;gap:20px;align-items:center;margin:24px 0}.stats{display:grid;grid-template-columns:repeat(3,1fr);gap:16px}
.stat,article,.empty{border:1px solid var(--line);border-radius:12px;background:white;padding:20px}.stat strong{font-size:30px;display:block}
article{margin-bottom:14px}.meta{display:flex;gap:10px;flex-wrap:wrap;align-items:center;margin-bottom:12px;font-size:12px;color:var(--muted)}
.badge{border-radius:5px;padding:2px 9px;font-weight:600}.done{background:#e4f3ec;color:#1d6d4e}.in-progress{background:#e7effb;color:#315f96}.blocked{background:#fff0e5;color:#9b5728}
ul{padding-left:20px;margin:6px 0 0}li,.next{overflow-wrap:anywhere;white-space:pre-wrap}.next{margin-top:12px;border-top:1px solid var(--line);padding-top:12px}
footer{margin-top:28px;color:var(--muted);font-size:12px}.empty{margin-top:24px;text-align:center;padding:48px 24px}
@media(max-width:650px){main{padding:24px 16px}header{display:block}form{margin-top:16px}.stats{gap:8px}.stat{padding:14px}h1{font-size:27px}}
@media print{body{background:white}form,nav{display:none}main{padding:0}article{break-inside:avoid}}
"""


def text_field(value, name, limit):
    if not isinstance(value, str) or not value.strip() or len(value.strip()) > limit:
        raise ValueError(f'{name} must be nonempty text of at most {limit} characters')
    value = value.strip()
    try:
        value.encode('utf-8')
    except UnicodeError:
        raise ValueError(f'{name} must be valid UTF-8') from None
    return value


def validate_event(data):
    if not isinstance(data, dict):
        raise ValueError('report must be an object')
    event_id = text_field(data.get('event_id'), 'event_id', 36)
    try:
        if str(UUID(event_id)) != event_id:
            raise ValueError
    except ValueError:
        raise ValueError('event_id must be a canonical UUID') from None
    event = {'event_id': event_id}
    for name, limit in [('project', 120), ('agent', 120), ('machine', 120), ('summary', 2000)]:
        event[name] = text_field(data.get(name), name, limit)
    status = data.get('status')
    if not isinstance(status, str) or status not in STATUSES:
        raise ValueError('status must be done, in-progress, or blocked')
    event['status'] = status
    evidence = data.get('evidence', [])
    if not isinstance(evidence, list) or len(evidence) > 10 or (status == 'done' and not evidence):
        raise ValueError('evidence must contain at most 10 entries; done requires evidence')
    event['evidence'] = [text_field(v, 'evidence', 500) for v in evidence]
    for name, limit in [('task_id', 120), ('next_step', 1000)]:
        if name in data:
            event[name] = text_field(data[name], name, limit)
    occurred = text_field(data.get('occurred_at'), 'occurred_at', 40)
    try:
        moment = datetime.fromisoformat(occurred.replace('Z', '+00:00'))
        if moment.utcoffset() is None or not 2 <= moment.year <= 9998:
            raise ValueError
        timestamp = moment.timestamp()
        moment.astimezone(timezone.utc)
    except (ValueError, OverflowError, OSError):
        raise ValueError('occurred_at must be an ISO datetime with a timezone, year 2–9998') from None
    event['occurred_at'] = moment.isoformat()
    return event, timestamp


class Store:
    def __init__(self, path):
        self.path = str(Path(path).expanduser().resolve())
        Path(self.path).parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        with sqlite3.connect(self.path) as db:
            db.execute('PRAGMA journal_mode=WAL')
            db.execute('''CREATE TABLE IF NOT EXISTS reports (
                sequence INTEGER PRIMARY KEY AUTOINCREMENT,
                event_id TEXT NOT NULL UNIQUE, occurred REAL NOT NULL, payload TEXT NOT NULL)''')
            db.execute('CREATE INDEX IF NOT EXISTS reports_occurred ON reports(occurred)')
        os.chmod(self.path, 0o600)

    def add(self, event, timestamp):
        payload = json.dumps(event, ensure_ascii=False, sort_keys=True)
        with sqlite3.connect(self.path, timeout=10) as db:
            cursor = db.execute('INSERT OR IGNORE INTO reports(event_id,occurred,payload) VALUES(?,?,?)',
                                (event['event_id'], timestamp, payload))
            if cursor.rowcount:
                return True
            existing = db.execute('SELECT payload FROM reports WHERE event_id=?', (event['event_id'],)).fetchone()[0]
            if existing != payload:
                raise ValueError('event_id already exists with different content')
            return False

    def week(self, start, end):
        with sqlite3.connect(self.path, timeout=10) as db:
            rows = db.execute('SELECT payload FROM reports WHERE occurred>=? AND occurred<? '
                              'ORDER BY occurred, sequence', (start.timestamp(), end.timestamp())).fetchall()
        latest = {}
        for row in rows:
            event = json.loads(row[0])
            key = (event['project'], 'task' if 'task_id' in event else 'event',
                   event.get('task_id', event['event_id']))
            latest[key] = event
        return list(latest.values()), len(rows)


def week_key(day):
    year, week, _ = day.isocalendar()
    return f'{year:04d}-W{week:02d}'


def render_page(store, tz, selected):
    selected = selected or week_key(datetime.now(tz).date())
    try:
        if not re.fullmatch(r'\d{4}-W\d{2}', selected):
            raise ValueError
        year, week = int(selected[:4]), int(selected[-2:])
        if not 2 <= year <= 9998:
            raise ValueError
        monday = date.fromisocalendar(year, week, 1)
        start = datetime.combine(monday, time.min, tzinfo=tz)
        end = start + timedelta(days=7)
    except (ValueError, OverflowError):
        raise ValueError('week must be a valid ISO week, e.g. 2026-W46 (year 2–9998)') from None
    events, count = store.week(start, end)
    groups = defaultdict(list)
    for event in events:
        groups[event['project']].append(event)
    stats = ''.join(f'<div class="stat"><span class="muted">{label}</span><strong>{sum(e["status"] == status for e in events)}</strong></div>'
                    for status, label in STATUSES.items())
    sections = []
    for project in sorted(groups):
        cards = []
        for event in reversed(groups[project]):
            moment = datetime.fromisoformat(event['occurred_at']).astimezone(tz).strftime('%m-%d %H:%M')
            meta = [event['agent'], event['machine'], moment]
            if 'task_id' in event:
                meta.append(event['task_id'])
            evidence = ''.join(f'<li>{escape(item)}</li>' for item in event['evidence'])
            next_step = f'<p class="next"><b>下一步：</b>{escape(event["next_step"])}</p>' if 'next_step' in event else ''
            cards.append(f'<article><div class="meta"><span class="badge {event["status"]}">{STATUSES[event["status"]]}</span>'
                         + ''.join(f'<span>{escape(item)}</span>' for item in meta) + '</div>'
                         + f'<h3>{escape(event["summary"])}</h3>'
                         + (f'<div class="muted">验证与交付</div><ul>{evidence}</ul>' if evidence else '')
                         + next_step + '</article>')
        sections.append(f'<section><h2>{escape(project)} <span class="muted">{len(cards)} 项</span></h2>{"".join(cards)}</section>')
    if not sections:
        sections = ['<div class="empty"><h2>本周还没有工作记录</h2><p class="muted">完成任务后，让已接入的 Agent 将成果记录到周报。</p></div>']
    previous, following = week_key(monday - timedelta(days=7)), week_key(monday + timedelta(days=7))
    return f'''<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{selected} · Agent 工作周报</title><style>{STYLE}</style></head><body><main>
<header><div><div class="eyebrow">LOCAL WORK JOURNAL</div><h1>Agent 工作周报</h1>
<p class="muted">{monday:%Y.%m.%d} — {(end - timedelta(days=1)):%Y.%m.%d} · {escape(str(tz))}</p></div>
<form action="/" method="get"><label for="week">查看周次</label><input id="week" name="week" type="week" value="{selected}" required><button>查看</button></form></header>
<nav><a href="/?week={previous}">← 上一周</a><a href="/">本周</a><a href="/?week={following}">下一周 →</a></nav>
<div class="stats">{stats}</div>{''.join(sections)}
<footer>共 {len(events)} 项工作 · {count} 条原始记录 · 同一项目与任务 ID 展示本周最新状态<br>
数据保存在本机，刷新页面查看最新记录。可通过浏览器打印为 PDF。</footer></main></body></html>'''


def report_timezone(name):
    try:
        return ZoneInfo(name)
    except ZoneInfoNotFoundError:
        if name == 'Asia/Shanghai':
            # Windows often ships no IANA database. Modern China uses UTC+08:00.
            return timezone(timedelta(hours=8), name='Asia/Shanghai')
        raise ValueError('timezone database unavailable; use Asia/Shanghai') from None


def create_server(config):
    token = config['token']
    if not isinstance(token, str) or len(token) < 24 or any(not 33 <= ord(c) <= 126 for c in token):
        raise ValueError('server token must contain at least 24 printable ASCII characters without spaces')
    store = Store(config['database'])
    tz = report_timezone(config.get('timezone', 'Asia/Shanghai'))

    class Handler(BaseHTTPRequestHandler):
        server_version = 'LocalWeeklyReport/1.0'
        sys_version = ''

        def setup(self):
            super().setup()
            self.connection.settimeout(5)

        def log_message(self, format, *args):
            # Do not write request bodies, headers, tokens or report summaries to logs.
            pass

        def send_body(self, status, body, mime):
            data = body.encode('utf-8')
            self.send_response(status)
            self.send_header('Content-Type', mime + '; charset=utf-8')
            self.send_header('Content-Length', str(len(data)))
            self.send_header('Cache-Control', 'no-store')
            self.send_header('X-Content-Type-Options', 'nosniff')
            self.send_header('Content-Security-Policy', "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'")
            self.end_headers()
            try:
                self.wfile.write(data)
            except (BrokenPipeError, ConnectionResetError):
                pass

        def reply(self, status, payload):
            self.send_body(status, json.dumps(payload, ensure_ascii=False), 'application/json')

        def local_request(self):
            port = self.server.server_address[1]
            allowed = {f'127.0.0.1:{port}', f'localhost:{port}'}
            origin = self.headers.get('Origin')
            if self.headers.get('Host') not in allowed or (origin and origin not in {f'http://{host}' for host in allowed}):
                self.reply(403, {'error': 'only local requests are allowed'})
                return False
            return True

        def do_GET(self):
            if not self.local_request():
                return
            try:
                target = urlsplit(self.path)
                if target.path == '/healthz':
                    health = {'ok': True}
                    if config.get('instance_id'):
                        health.update(service='agent-weekly-report', instance_id=config['instance_id'])
                    self.reply(200, health)
                elif target.path == '/':
                    week = parse_qs(target.query).get('week', [None])[0]
                    page = render_page(store, tz, week)
                    self.send_body(200, page, 'text/html')
                else:
                    self.reply(404, {'error': 'not found'})
            except ValueError as exc:
                self.reply(400, {'error': str(exc)})
            except sqlite3.Error:
                self.reply(503, {'error': 'local storage unavailable'})

        def do_POST(self):
            if not self.local_request():
                return
            if self.path not in ('/api/reports', '/api/shutdown'):
                self.reply(404, {'error': 'not found'})
                return
            auth = self.headers.get('Authorization', '').encode('utf-8')
            if not hmac.compare_digest(auth, ('Bearer ' + token).encode()):
                self.reply(401, {'error': 'unauthorized'})
                return
            if self.path == '/api/shutdown':
                if not config.get('allow_shutdown'):
                    self.reply(404, {'error': 'not found'})
                    return
                self.reply(200, {'ok': True})
                threading.Thread(target=self.server.shutdown, daemon=True).start()
                return
            try:
                if self.headers.get('Transfer-Encoding'):
                    raise ValueError('transfer encoding is not supported')
                length = int(self.headers.get('Content-Length', '-1'))
                if length < 0:
                    raise ValueError('content length is required')
                if length > MAX_BODY:
                    self.reply(413, {'error': 'report body is too large'})
                    return
                if self.headers.get_content_type() != 'application/json':
                    self.reply(415, {'error': 'content type must be application/json'})
                    return
                body = self.rfile.read(length)
                if len(body) != length:
                    raise ValueError('incomplete request body')
                event, timestamp = validate_event(json.loads(body))
            except (ValueError, UnicodeError, RecursionError) as exc:
                # Preserve the original installer probe's exact validation response.
                # Validation messages do not contain supplied values or credentials.
                reason = str(exc) if isinstance(exc, ValueError) and not isinstance(exc, (json.JSONDecodeError, UnicodeError)) else 'invalid JSON report'
                self.reply(400, {'error': reason})
                return
            except (TimeoutError, OSError):
                self.reply(408, {'error': 'request body timed out'})
                return
            try:
                created = store.add(event, timestamp)
            except ValueError as exc:
                self.reply(409, {'error': str(exc)})
                return
            except sqlite3.Error:
                self.reply(503, {'error': 'local storage unavailable'})
                return
            self.reply(201 if created else 200, {'event_id': event['event_id']})

    return ThreadingHTTPServer(('127.0.0.1', int(config.get('port', 8765))), Handler)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', type=Path, default=Path.home() / '.config/agent-weekly-report/server.json')
    args = parser.parse_args()
    os.umask(0o077)
    config = json.loads(args.config.read_text(encoding='utf-8'))
    httpd = create_server(config)
    print(f'Local weekly report listening on http://127.0.0.1:{httpd.server_address[1]}', flush=True)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()


if __name__ == '__main__':
    main()
