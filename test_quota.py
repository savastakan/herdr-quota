import unittest

from quota import gemini_usage, parse


class QuotaTests(unittest.TestCase):
    def test_fable_without_session(self):
        usage = {
            'secondary': {'usedPercent': 40, 'windowMinutes': 10080},
            'extraRateWindows': [{'id': 'claude-weekly-scoped-fable',
                                  'window': {'usedPercent': 50}}],
        }
        self.assertEqual(parse('Claude', [{'usage': usage}]),
                         [('7d', 40, None), ('Fable', 50, None)])

    def test_codex_reset(self):
        window = {'usedPercent': 0, 'windowMinutes': 300,
                  'resetsAt': '1970-01-01T01:00:00Z'}
        self.assertEqual(parse('Codex', {'usage': {'primary': window}}),
                         [('5h', 0, 3600)])

    def test_gemini_remaining_to_used(self):
        groups = [
            {'name': 'Gemini Models', 'buckets': [
                {'window': 'weekly', 'remaining_fraction': 0.75},
                {'window': '5h', 'remaining_fraction': 1}]},
            {'name': 'Claude and GPT models', 'buckets': [
                {'window': 'weekly', 'remaining_fraction': 0}]},
        ]
        self.assertEqual(gemini_usage({'command': {'data': {'groups': groups}}}),
                         [('5h', 0, None), ('7d', 25, None)])

    def test_missing_quota(self):
        self.assertIsInstance(gemini_usage({'groups': []}), str)
        self.assertIsInstance(parse('Claude', {'error': 'Not logged in'}), str)
