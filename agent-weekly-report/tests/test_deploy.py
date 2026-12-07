"""Installer acceptance tests use isolated roots, ephemeral ports and real processes."""
import json
from pathlib import Path
import socket
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

PACKAGE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PACKAGE / 'scripts'))
import deploy


class DeploymentTests(unittest.TestCase):
    def setUp(self):
        self.assertTrue((PACKAGE / 'install.py').is_file(), 'Self-host installer is missing')
        self.temp = tempfile.TemporaryDirectory(prefix='weekly bundle ')
        self.root = Path(self.temp.name) / 'user data'
        self.addCleanup(self.temp.cleanup)
        self.addCleanup(lambda: self.run_cli('stop', check=False))

    def run_cli(self, action='install', *args, check=True):
        result = subprocess.run([sys.executable, '-B', str(PACKAGE / 'install.py'), action,
                                 '--root', str(self.root), '--no-autostart', '--no-browser',
                                 '--agents', 'none', *args], capture_output=True, text=True, timeout=30)
        if check:
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return result

    def config(self, filename):
        return json.loads((self.root / '.config/agent-weekly-report' / filename).read_text())

    def test_clean_install_verify_upgrade_stop_start_uninstall_preserves_data(self):
        result = self.run_cli('install', '--port', '0')
        server = self.config('server.json')
        client = self.config('client.json')
        self.assertEqual(client['token'], server['token'])
        self.assertNotIn(server['token'], result.stdout + result.stderr)
        self.assertGreaterEqual(len(server['token']), 32)
        self.assertEqual(self.run_cli('status').returncode, 0)
        script = self.root / '.agents/skills/agent-weekly-report/scripts/report_work.py'
        cfg = self.root / '.config/agent-weekly-report/client.json'
        submit = subprocess.run([sys.executable, str(script), '--config', str(cfg), 'submit',
                                 '--project', 'Portable test', '--agent', 'codex', '--status', 'done',
                                 '--summary', 'retained task', '--evidence', 'test observed'],
                                capture_output=True, text=True, timeout=10)
        self.assertEqual(submit.returncode, 0, submit.stdout + submit.stderr)
        event_id = json.loads(submit.stdout)['event_id']
        self.run_cli('install')
        self.assertEqual(self.config('server.json')['token'], server['token'])
        self.assertEqual(self.config('server.json')['port'], server['port'])
        self.run_cli('stop')
        self.assertNotEqual(self.run_cli('status', check=False).returncode, 0)
        self.run_cli('start')
        with sqlite3.connect(server['database']) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM reports WHERE event_id=?', (event_id,)).fetchone()[0], 1)
            # Installer verifies auth without polluting the weekly report.
            self.assertEqual(db.execute('SELECT count(*) FROM reports').fetchone()[0], 1)
        self.run_cli('uninstall')
        self.assertFalse((self.root / '.agents/skills/agent-weekly-report').exists())
        self.assertTrue(Path(server['database']).exists())
        self.assertTrue(cfg.exists())

    def test_occupied_explicit_port_fails_without_writing_configuration(self):
        with socket.socket() as sock:
            sock.bind(('127.0.0.1', 0))
            sock.listen()
            result = self.run_cli('install', '--port', str(sock.getsockname()[1]), check=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse((self.root / '.config/agent-weekly-report/server.json').exists())

    def test_existing_remote_config_is_preserved(self):
        config_dir = self.root / '.config/agent-weekly-report'
        config_dir.mkdir(parents=True)
        path = config_dir / 'client.json'
        original = '{"url":"https://existing.example","token":"existing-private-token-not-for-output"}'
        path.write_text(original)
        result = self.run_cli('install', '--port', '0', check=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(path.read_text(), original)
        self.assertNotIn('existing-private-token-not-for-output', result.stdout + result.stderr)

    def test_dry_run_makes_no_files(self):
        self.run_cli('install', '--dry-run')
        self.assertFalse(self.root.exists())

    def test_partial_agent_failure_is_recorded_for_uninstall(self):
        paths = deploy.locations(self.root)
        backup = paths['config'] / 'backup'
        backup.mkdir(parents=True)
        (self.root / '.codex').mkdir()
        codex = self.root / '.codex/AGENTS.md'
        codex.write_text('Keep this personal rule.\n')
        (self.root / '.claude').mkdir()
        (self.root / '.claude/CLAUDE.md').write_text('<!-- agent-weekly-report:begin -->\nbroken')
        state = {'rule_paths': []}
        deploy.write_private(paths['state'], state)
        # Isolate external config-directory overrides; run the real rule writer.
        with patch.object(deploy.configure_agents, 'config_directory',
                          side_effect=lambda home, variable, default: home / default):
            with self.assertRaises(ValueError):
                deploy.install_rules(paths, ('codex', 'claude-code'), backup)
        saved = deploy.read_json(paths['state'])
        self.assertIn(str(codex), saved['rule_paths'])
        deploy.remove_rules(paths, saved['rule_paths'])
        self.assertIn('Keep this personal rule.', codex.read_text())
        self.assertNotIn('agent-weekly-report:begin', codex.read_text())

    def test_cursor_partial_plugin_is_tracked_when_cli_hook_fails(self):
        paths = deploy.locations(self.root)
        backup = paths['config'] / 'backup'
        backup.mkdir(parents=True)
        (self.root / '.cursor').mkdir()
        (self.root / '.cursor/hooks.json').write_text('{"version":99}')
        deploy.write_private(paths['state'], {'rule_paths': []})
        with patch.object(deploy.configure_agents, 'cursor_environment', return_value=(False, True)):
            with self.assertRaises(ValueError):
                deploy.install_rules(paths, ('cursor',), backup)
        saved = deploy.read_json(paths['state'])
        rule = self.root / '.cursor/plugins/local/agent-weekly-report/rules/agent-weekly-report.mdc'
        self.assertIn(str(rule), saved['rule_paths'])
        deploy.remove_rules(paths, saved['rule_paths'])
        self.assertNotIn('agent-weekly-report:begin', rule.read_text())
        self.assertEqual(json.loads((self.root / '.cursor/hooks.json').read_text()), {'version': 99})


if __name__ == '__main__':
    unittest.main()
