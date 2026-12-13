import unittest
from unittest.mock import patch

import overview


class OverviewTests(unittest.TestCase):
    @patch('overview.shutil.which', return_value='/usr/bin/squeue')
    @patch('overview.run')
    def test_queue(self, run, which):
        run.side_effect = [None, '', 'RUNNING\nRUNNING\nPENDING']
        self.assertEqual(overview.jobs(), 'n/a')
        self.assertEqual(overview.jobs(), '0')
        self.assertEqual(overview.jobs(), '2 running   1 pending')

    @patch("overview.listing", return_value=[{"agent_status": "idle"}])
    def test_compact_summary(self, listing):
        rows = overview.snapshot()
        listing.assert_called_once_with("agent")
        self.assertEqual([v for k, v in rows if not k], ["1 idle"])

    def test_two_lines(self):
        from quota import quota_line, status_line
        values = {'Claude': [('Fable', 40, None)], 'Codex': [('5h', 10, None)],
                  'Gemini': [('7d', 20, None)], 'system': [('CPU', '8%'), ('Jobs', '')],
                  'slurm': '0'}
        self.assertIn('Fable:40%', quota_line(values, 100))
        self.assertEqual(status_line(values, 100), 'CPU 8% | Jobs 0')
        for width in (20, 60, 80, 120):
            for render in (quota_line, status_line):
                self.assertLessEqual(len(render(values, width)), width)

    def test_truba(self):
        from quota import status_line
        raw = ('akya1|idle|gpu:4|akya-cuda\nakya1|idle|gpu:4|akya-cuda\n'
               'k1|mixed|gpu:4|H100\nk2|idle*|gpu:4|H200\nk3|idle|gpu:4|H200')
        counts = overview.idle_nodes(raw)
        self.assertEqual(counts, {'V100': '1/1', 'H100': '0/1', 'H200': '1/2'})
        line = status_line({'cuda': counts, 'arf': {}}, 80)
        self.assertTrue(line.startswith('TRUBA H200:1/2 H100:0/1'))
        self.assertIn('P100:?', line)

    def test_colors(self):
        from quota import token_color, GREEN, RED, CYAN, YELLOW
        for token, expected in [('69%', GREEN), ('70%', YELLOW), ('90%', RED),
                                ('0/24', RED), ('9/35', GREEN), ('TRUBA', CYAN),
                                ('pending', YELLOW), ('working', GREEN), ('|', 0)]:
            self.assertEqual(token_color(token), expected)
