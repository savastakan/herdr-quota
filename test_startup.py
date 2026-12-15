import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent

# Stand-in for the herdr binary: records each call and answers like the real CLI.
FAKE_HERDR = '''#!/usr/bin/env python3
import json, os, sys
with open(os.environ['FAKE_HERDR_LOG'], 'a') as log:
    log.write(json.dumps(sys.argv[1:]) + '\\n')
if sys.argv[1:3] == ['pane', 'list']:
    result = {'panes': json.loads(os.environ['FAKE_HERDR_PANES'])}
elif sys.argv[1:4] == ['plugin', 'pane', 'open']:
    result = {'plugin_pane': {'pane': {'pane_id': 'w1:p2'}}}
else:
    result = {}
print(json.dumps({'result': result}))
'''


class StartupHookTests(unittest.TestCase):
    def launch(self, panes=(), **env):
        with tempfile.TemporaryDirectory() as tmp:
            fake = Path(tmp, 'herdr')
            fake.write_text(FAKE_HERDR)
            fake.chmod(0o755)
            log = Path(tmp, 'calls')
            log.touch()
            base = {k: v for k, v in os.environ.items() if not k.startswith('HERDR_')}
            done = subprocess.run(
                [sys.executable, str(ROOT / 'ai-quota')], capture_output=True, text=True,
                env=dict(base, HERDR_ENV='1', HERDR_BIN_PATH=str(fake),
                         HERDR_PLUGIN_EVENT='startup', FAKE_HERDR_LOG=str(log),
                         FAKE_HERDR_PANES=json.dumps(list(panes)), **env))
            return done, [json.loads(line) for line in log.read_text().splitlines()]

    def test_manifest_runs_launcher_at_startup(self):
        manifest = (ROOT / 'herdr-plugin.toml').read_text()
        self.assertIn('[[startup]]\ncommand = ["python3", "ai-quota"]', manifest)

    def test_opens_panel_in_active_workspace(self):
        done, calls = self.launch(HERDR_WORKSPACE_ID='w1', HERDR_TAB_ID='w1:t1',
                                  HERDR_PANE_ID='w1:p1')
        self.assertEqual(done.returncode, 0, done.stderr)
        opened = [c for c in calls if c[:3] == ['plugin', 'pane', 'open']]
        self.assertEqual(len(opened), 1)
        self.assertIn('--no-focus', opened[0])
        self.assertEqual(opened[0][opened[0].index('--target-pane') + 1], 'w1:p1')

    def test_keeps_restored_panel(self):
        panel = {'pane_id': 'w1:p2', 'label': 'AI Quota', 'tab_id': 'w1:t1', 'cwd': str(ROOT)}
        done, calls = self.launch([panel], HERDR_WORKSPACE_ID='w1', HERDR_TAB_ID='w1:t1',
                                  HERDR_PANE_ID='w1:p1')
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual([c[:2] for c in calls], [['pane', 'list'], ['pane', 'process-info']])

    def test_no_workspace_is_not_an_error(self):
        done, calls = self.launch()
        self.assertEqual((done.returncode, done.stderr, calls), (0, '', []))
