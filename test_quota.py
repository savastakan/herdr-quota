import unittest

from quota import gemini_error, gemini_usage, omo_claude, parse, quota_line


class QuotaTests(unittest.TestCase):
    def test_partial_claude_does_not_imply_zero_usage(self):
        line = quota_line({'Claude': [('7d', 7, None)]}, 150)
        self.assertIn('5h:n/a', line)
        self.assertIn('7d:7%', line)

    def test_verification_is_actionable_without_leaking_link(self):
        error = gemini_error(b'Please verify your account in your browser: https://private')
        self.assertEqual(error, 'Verify: agy usage')
        self.assertIn('Gemini verify', quota_line({'Gemini': error}, 38))

    def test_omo_fallback_expires_and_preserves_fable(self):
        account = {'updatedAt': 100000, 'windows': [
            {'id': 'claude:7d', 'windowMinutes': 10080, 'usedPercent': 7},
            {'id': 'claude:7d_fable', 'windowMinutes': 10080, 'usedPercent': 9}]}
        self.assertEqual(omo_claude(account, 101), [('7d', 7, None), ('Fable', 9, None)])
        self.assertIsNone(omo_claude(account, 701))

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
