"""Real HTTP and client tests; each case catches an externally visible failure."""
import json
from pathlib import Path
import sqlite3
import socket
import subprocess
import sys
import tempfile
import threading
import unittest
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener

PACKAGE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PACKAGE / 'scripts'))

try:
    import server
except ModuleNotFoundError:
    server = None

CLIENT = PACKAGE / 'scripts/report_work.py'


class CollectorTests(unittest.TestCase):
    def setUp(self):
        self.assertIsNotNone(server, 'Local collector has not been implemented')
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.config = {'token': 'test-only-0123456789-abcdefghijklmnop',
                       'database': str(self.root / 'reports.sqlite3'),
                       'timezone': 'Asia/Shanghai', 'port': 0}
        self.start()
        self.addCleanup(self.stop)
        self.event = {'event_id': '12345678-1234-4234-8234-123456789abc',
                      'project': '验收项目', 'agent': 'codex', 'machine': 'test-machine',
                      'status': 'done', 'summary': '修复已验证', 'evidence': ['3 checks passed'],
                      'occurred_at': '2026-11-13T15:00:00+08:00', 'task_id': 'T-1'}

    def start(self):
        self.httpd = server.create_server(self.config)
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()
        self.port = self.httpd.server_address[1]
        self.url = f'http://127.0.0.1:{self.port}'

    def stop(self):
        if self.httpd:
            self.httpd.shutdown()
            self.httpd.server_close()
            self.thread.join(timeout=5)
            self.httpd = None

    def request(self, path, event=None, auth=True, headers=None, raw=None):
        h = dict(headers or {})
        body = json.dumps(event).encode() if event is not None else raw
        if body is not None:
            h.setdefault('Content-Type', 'application/json')
            if auth:
                h['Authorization'] = 'Bearer ' + self.config['token']
        req = Request(self.url + path, data=body, headers=h)
        try:
            reply = build_opener(ProxyHandler({})).open(req, timeout=5)
        except HTTPError as exc:
            reply = exc
        with reply:
            return reply.status, reply.read().decode()

    def count(self):
        with sqlite3.connect(self.config['database']) as db:
            return db.execute('SELECT count(*) FROM reports').fetchone()[0]

    def client(self, command, *args):
        config_path = self.root / 'client.json'
        config_path.write_text(json.dumps({'url': self.url, 'token': self.config['token']}))
        return subprocess.run([sys.executable, str(CLIENT), '--config', str(config_path),
                               command, *args], capture_output=True, text=True, timeout=12)

    def test_health_and_original_installer_auth_probe(self):
        self.assertEqual(json.loads(self.request('/healthz')[1]), {'ok': True})
        self.assertEqual(self.request('/api/reports', {}, auth=False)[0], 401)
        status, body = self.request('/api/reports', {})
        self.assertEqual(status, 400)
        self.assertEqual(json.loads(body), {'error': 'event_id must be nonempty text of at most 36 characters'})
        self.assertEqual(self.count(), 0)

    def test_retry_is_idempotent_conflict_does_not_overwrite_and_restart_persists(self):
        status, body = self.request('/api/reports', self.event)
        self.assertEqual(status, 201)
        self.assertEqual(json.loads(body)['event_id'], self.event['event_id'])
        self.assertEqual(self.request('/api/reports', self.event)[0], 200)
        changed = dict(self.event, summary='changed')
        self.assertEqual(self.request('/api/reports', changed)[0], 409)
        self.assertEqual(self.count(), 1)
        self.stop()
        self.start()
        self.assertIn('修复已验证', self.request('/?week=2026-W46')[1])
        self.assertEqual(self.count(), 1)

    def test_invalid_fields_never_enter_storage(self):
        patches = [{'status': 'unknown'}, {'evidence': []}, {'occurred_at': '2026-11-13'},
                   {'summary': ' '}, {'summary': 'x' * 2001}, {'evidence': 'not a list'},
                   {'event_id': '../bad'}, {'project': None}, {'evidence': ['x'] * 11},
                   {'occurred_at': '9999-12-31T23:59:59-23:59'}, {'summary': '\ud800'}]
        for patch in patches:
            with self.subTest(patch=patch):
                self.assertEqual(self.request('/api/reports', dict(self.event, **patch))[0], 400)
        for raw in [b'{broken', b'[]', b'null']:
            self.assertEqual(self.request('/api/reports', raw=raw)[0], 400)
        self.assertEqual(self.request('/api/reports', raw=b' ' * 70000)[0], 413)
        self.assertEqual(self.count(), 0)

    def test_dashboard_escapes_content_and_groups_latest_task_state(self):
        old = dict(self.event, status='in-progress', summary='OLD_STATUS', evidence=[],
                   occurred_at='2026-11-12T12:00:00+08:00')
        self.request('/api/reports', old)
        new = dict(self.event, event_id='12345678-1234-4234-8234-123456789abd',
                   summary='<script>alert(1)</script>', next_step='<next>')
        self.request('/api/reports', new)
        status, page = self.request('/?week=2026-W46')
        self.assertEqual(status, 200)
        self.assertIn('&lt;script&gt;alert(1)&lt;/script&gt;', page)
        self.assertNotIn('<script>alert(1)</script>', page)
        self.assertNotIn('OLD_STATUS', page)
        self.assertIn('&lt;next&gt;', page)
        self.assertIn('验收项目', page)
        self.assertIn('3 checks passed', page)
        self.assertIn('2 条原始记录', page)

    def test_week_boundaries_use_shanghai_time_including_iso_year(self):
        # Sunday UTC becomes Monday in Shanghai, in ISO week 2026-W01.
        event = dict(self.event, occurred_at='2025-12-28T16:30:00+00:00', summary='MONDAY_ENTRY')
        self.assertEqual(self.request('/api/reports', event)[0], 201)
        self.assertIn('MONDAY_ENTRY', self.request('/?week=2026-W01')[1])
        self.assertNotIn('MONDAY_ENTRY', self.request('/?week=2025-W52')[1])
        self.assertEqual(self.request('/?week=2026-W99')[0], 400)
        self.assertEqual(self.request('/?week=9999-W52')[0], 400)

    def test_browser_rebinding_and_cross_origin_requests_are_rejected(self):
        self.assertEqual(self.request('/', headers={'Host': 'evil.example'})[0], 403)
        self.assertEqual(self.request('/api/reports', self.event,
                                     headers={'Origin': 'https://evil.example'})[0], 403)
        self.assertEqual(self.request('/api/reports', self.event, auth=False)[0], 401)
        self.assertEqual(self.count(), 0)

    def test_truncated_http_body_is_rejected_without_persisting(self):
        body = json.dumps(self.event).encode()
        headers = (f'POST /api/reports HTTP/1.0\r\nHost: 127.0.0.1:{self.port}\r\n'
                   f'Authorization: Bearer {self.config["token"]}\r\n'
                   f'Content-Type: application/json\r\nContent-Length: {len(body) + 100}\r\n\r\n')
        with socket.create_connection(('127.0.0.1', self.port), timeout=5) as connection:
            connection.sendall(headers.encode() + body)
            connection.shutdown(socket.SHUT_WR)
            reply = b''
            while chunk := connection.recv(4096):
                reply += chunk
        self.assertIn(b' 400 ', reply.split(b'\r\n')[0])
        self.assertEqual(self.count(), 0)

    def test_original_client_doctor_submit_and_offline_flush(self):
        self.assertEqual(self.client('doctor').returncode, 0)
        args = ['--project', 'Client flow', '--agent', 'codex', '--status', 'done',
                '--summary', 'integration delivery', '--evidence', 'verified']
        sent = self.client('submit', *args)
        self.assertEqual(sent.returncode, 0, sent.stderr + sent.stdout)
        self.assertEqual(json.loads(sent.stdout)['outcome'], 'sent')
        self.stop()
        queued = self.client('submit', *args)
        self.assertEqual(queued.returncode, 2, queued.stderr + queued.stdout)
        event_id = json.loads(queued.stdout)['event_id']
        self.assertTrue((self.root / 'outbox' / (event_id + '.json')).is_file())
        self.config['port'] = self.port
        self.start()
        flushed = self.client('flush')
        self.assertEqual(flushed.returncode, 0, flushed.stderr + flushed.stdout)
        self.assertIn(event_id, flushed.stdout)
        self.assertFalse(list((self.root / 'outbox').glob('*.json')))
        self.assertEqual(self.count(), 2)

    def test_installer_can_identify_and_stop_only_its_authenticated_service(self):
        self.stop()
        self.config['instance_id'] = 'isolated-instance'
        self.config['allow_shutdown'] = True
        self.start()
        health = json.loads(self.request('/healthz')[1])
        self.assertEqual(health.get('instance_id'), 'isolated-instance')
        self.assertEqual(self.request('/api/shutdown', {}, auth=False)[0], 401)
        self.assertEqual(self.request('/healthz')[0], 200)
        self.assertEqual(self.request('/api/shutdown', {})[0], 200)
        self.thread.join(timeout=3)
        self.assertFalse(self.thread.is_alive())

    def test_shanghai_timezone_does_not_require_external_tzdata(self):
        code = ('import zoneinfo; zoneinfo.reset_tzpath([]); '
                'from unittest.mock import patch; import server; '
                'from datetime import datetime; '
                'p=patch.object(server, "ZoneInfo", side_effect=zoneinfo.ZoneInfoNotFoundError); '
                'p.start(); z=server.report_timezone("Asia/Shanghai"); '
                'assert datetime(2026,1,1,tzinfo=z).utcoffset().total_seconds()==28800')
        result = subprocess.run([sys.executable, '-B', '-c', code], cwd=PACKAGE / 'scripts',
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == '__main__':
    unittest.main()
