import json
import subprocess
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

import quota
from quota import (
    fetch, fetch_cli_status, fetch_shared, gemini_error, gemini_usage,
    omo_claude, parse, quota_line, retain_windows,
)


class QuotaTests(unittest.TestCase):
    def test_partial_claude_does_not_imply_zero_usage(self):
        line = quota_line({'Claude': [('7d', 7, None)]}, 150)
        self.assertIn('5h:n/a', line)
        self.assertIn('7d:7%', line)

    def test_reset_dates_shrink_with_the_terminal(self):
        now = datetime(2026, 12, 15, 22, 0).timestamp()
        week = datetime(2026, 12, 21, 15, 0).timestamp()
        values = {
            'Claude': [('5h', 10, datetime(2026, 12, 16, 1, 30).timestamp()),
                       ('7d', 36, week), ('Fable', 9, week)],
            'Codex': [('7d', 82, None)], 'Gemini': 'No quota data'}
        with patch('quota.time.time', return_value=now):
            wide, full, shared, short, bare = (
                quota_line(values, width) for width in (200, 100, 90, 80, 70))
        self.assertIn('5h:10%/3h30m(01:30) 7d:36%/5d17h(21Dec 15:00)', wide)
        self.assertIn('Claude 5h:10%/01:30 7d:36%/21Dec 15:00 Fable:9%/21Dec 15:00 |', full)
        self.assertIn('Claude 5h:10%/01:30 7d:36%/21Dec 15:00 Fable:9% |', shared)
        self.assertIn('Cl 5h:10%/01:30 7d:36%/21Dec 15:00 Fable:9% |', short)
        self.assertIn('Claude 5h:10% 7d:36% Fable:9% |', bare)

    def test_verification_is_actionable_without_leaking_link(self):
        error = gemini_error(b'Please verify your account in your browser: https://private')
        self.assertEqual(error, 'Verify: agy usage')
        self.assertIn('Ge Verify: agy usage', quota_line({'Gemini': error}, 38))
        self.assertIn('Ge verify', quota_line({'Gemini': error}, 30))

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

    def test_partial_claude_retains_fable_without_mixing_sources(self):
        reset = 6000.0
        rows, state = retain_windows(
            None, [('5h', 12, reset), ('7d', 49, reset), ('Fable', 85, reset)], 1000.0)
        self.assertEqual(rows, [('5h', 12, reset), ('7d', 49, reset), ('Fable', 85, reset)])

        rows, state = retain_windows(state, [('7d', 48, reset), ('Fable', None, None)], 1180.0)
        self.assertEqual(rows, [('5h*', 12, reset), ('7d', 48, reset), ('Fable*', 85, reset)])

        # Transient error retains unexpired windows without advancing TTL.
        err_rows, state = retain_windows(state, 'Unable to fetch usage', 1300.0)
        self.assertEqual(err_rows, [('5h*', 12, reset), ('7d*', 48, reset), ('Fable*', 85, reset)])

        # Stale rows passed into a cold panel do not create a fresh TTL.
        cold_rows, cold_state = retain_windows(None, err_rows, 1300.0)
        self.assertEqual(cold_rows, err_rows)
        self.assertEqual(retain_windows(cold_state, 'Unable to fetch usage', 1310.0)[0],
                         'Unable to fetch usage')

        # 5h expires after 600s, while weekly Fable* is retained up to 3600s.
        rows, state = retain_windows(state, [('7d', 48, reset), ('Fable', None, None)], 1601.0)
        self.assertEqual(rows, [('7d', 48, reset), ('Fable*', 85, reset)])

        # Weekly Fable* is kept until its window resets, then falls back to Fable:n/a.
        rows, state = retain_windows(state, [('7d', 48, reset), ('Fable', None, None)], 4601.0)
        self.assertEqual(rows, [('7d', 48, reset), ('Fable*', 85, reset)])
        rows, state = retain_windows(state, [('7d', 48, 9000.0), ('Fable', None, None)], 6001.0)
        self.assertEqual(rows, [('7d', 48, 9000.0), ('Fable', None, None)])

        # Switching between OmO and CodexBar never mixes windows across accounts.
        _, omo_state = retain_windows(None, [('OmO 7d', 44, reset), ('Fable', 82, reset)], 1000.0)
        live_rows, _ = retain_windows(omo_state, [('7d', 48, reset)], 1100.0)
        self.assertEqual(live_rows, [('7d', 48, reset)])

        # Auth errors are shown immediately instead of being masked by retained values.
        auth, _ = retain_windows(state, 'Sign in to claude', 4610.0)
        self.assertEqual(auth, 'Sign in to claude')

    def test_claude_model_breakdown_rate_limited_and_tertiary_fable(self):
        cli_limited = [{
            'usage': {
                'secondary': {'usedPercent': 48, 'windowMinutes': 10080},
                'details': [{'rows': [{'id': 'claude-model-breakdown',
                                       'value': 'Per-model breakdown unavailable (rate limited)'}]}],
            },
        }]
        rows = parse('Claude', cli_limited)
        self.assertEqual(rows, [('7d', 48, None), ('Fable', None, None)])
        self.assertIn('Claude 5h:n/a 7d:48% Fable:n/a', quota_line({'Claude': rows}, 120))
        self.assertIn('Cl 5:? 7:48% F:?', quota_line({'Claude': rows}, 35))

        tertiary_fable = [{
            'rateWindowLabels': {'tertiary': 'Fable only'},
            'usage': {
                'secondary': {'usedPercent': 49, 'windowMinutes': 10080},
                'tertiary': {'usedPercent': 85, 'windowMinutes': 10080},
            },
        }]
        self.assertEqual(parse('Claude', tertiary_fable), [('7d', 49, None), ('Fable', 85, None)])

    def test_claude_oauth_rate_limit_skips_cli_fallback(self):
        rate_limited = subprocess.CompletedProcess(
            ['codexbar'], 1, b'[{"error":"HTTP 429 rate limit exceeded"}]', b'')
        with patch('quota.subprocess.run', return_value=rate_limited) as run:
            result, limited = fetch_cli_status('Claude')
        self.assertEqual((result, limited), ('Unable to fetch usage', True))
        self.assertEqual(run.call_count, 1)
        self.assertIn('--source', run.call_args[0][0])

        cli_ok = subprocess.CompletedProcess(
            ['codexbar'], 0,
            json.dumps([{'usage': {'secondary': {'usedPercent': 48, 'windowMinutes': 10080}}}]).encode(),
            b'')
        # Cold start (allow_cli_fallback=True) falls back to CLI once while keeping limited=True.
        with patch('quota.subprocess.run', side_effect=[rate_limited, cli_ok]) as run:
            result, limited = fetch_cli_status('Claude', allow_cli_fallback=True)
        self.assertEqual((result, limited), ([('7d', 48, None)], True))
        self.assertEqual(run.call_count, 2)

        no_oauth = subprocess.CompletedProcess(['codexbar'], 1, b'[{"error":"Not logged in"}]', b'')
        with patch('quota.subprocess.run', side_effect=[no_oauth, cli_ok]) as run:
            result, limited = fetch_cli_status('Claude')
        self.assertEqual((result, limited), ([('7d', 48, None)], False))
        self.assertEqual(run.call_count, 2)

    def test_omo_fallback_fills_missing_fable_when_5h_is_present(self):
        with tempfile.TemporaryDirectory() as tmp:
            omo_path = Path(tmp) / 'subscription-usage.json'
            omo_path.write_text(json.dumps({'accounts': {'anthropic-subscription/default': {
                'updatedAt': 1000_000,
                'windows': [
                    {'id': 'claude:5h', 'windowMinutes': 300, 'usedPercent': 10},
                    {'id': 'claude:7d', 'windowMinutes': 10080, 'usedPercent': 44},
                    {'id': 'claude:7d_fable', 'windowMinutes': 10080, 'usedPercent': 82},
                ],
            }}}), encoding='utf-8')
            live = ([('5h', 10, None), ('7d', 48, None)], False)
            with patch('quota.fetch_cli_status', return_value=live), \
                 patch('quota.os.path.expanduser', return_value=str(omo_path)), \
                 patch('quota.time.time', return_value=1050.0):
                self.assertEqual(
                    fetch('Claude'),
                    [('OmO 5h', 10, None), ('7d', 44, None), ('Fable', 82, None)],
                )

    def test_stale_omo_fable_replaces_na_and_backoff_grows(self):
        reset = 90000.0
        limited = ([('7d', 48, reset), ('Fable', None, None)], True)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with patch('quota.omo_stale_fable', return_value=(82, reset, 10.0)), \
                 patch('quota.fetch_status', return_value=limited) as fetch_mock:
                with patch('quota.time.time', return_value=1000.0):
                    self.assertEqual(fetch_shared('Claude', cache_root=root),
                                     [('7d', 48, reset), ('Fable*', 82, reset)])
                first = json.loads((root / 'claude.json').read_text())
                self.assertEqual(first['backoff_until'], 1300.0)
                with patch('quota.time.time', return_value=1301.0):
                    fetch_shared('Claude', cache_root=root, force=True)
                second = json.loads((root / 'claude.json').read_text())
                self.assertEqual(second['backoff_until'], 1301.0 + 600)
                self.assertEqual(fetch_mock.call_count, 2)

    def test_shared_cache_deduplicates_and_backs_off_on_rate_limit(self):
        reset = 5000.0
        fresh = ([('7d', 49, reset), ('Fable', 85, reset)], False)
        limited = ('Unable to fetch usage', True)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with patch('quota.omo_stale_fable', return_value=None), \
                 patch('quota.fetch_status', side_effect=[fresh, limited, fresh]) as fetch_mock:
                with patch('quota.time.time', return_value=1000.0):
                    self.assertEqual(fetch_shared('Claude', cache_root=root), fresh[0])
                # Second panel within TTL reuses cache without calling fetch_status.
                with patch('quota.time.time', return_value=1050.0):
                    self.assertEqual(fetch_shared('Claude', cache_root=root), fresh[0])
                self.assertEqual(fetch_mock.call_count, 1)

                # After TTL, rate limit retains unexpired windows and enables backoff.
                with patch('quota.time.time', return_value=1250.0):
                    self.assertEqual(
                        fetch_shared('Claude', cache_root=root),
                        [('7d*', 49, reset), ('Fable*', 85, reset)],
                    )
                self.assertEqual(fetch_mock.call_count, 2)

                # Another panel during backoff gets retained windows without hitting API.
                with patch('quota.time.time', return_value=1400.0):
                    self.assertEqual(
                        fetch_shared('Claude', cache_root=root),
                        [('7d*', 49, reset), ('Fable*', 85, reset)],
                    )
                self.assertEqual(fetch_mock.call_count, 2)

                # Manual refresh (force=True) bypasses backoff and refreshes live data.
                with patch('quota.time.time', return_value=1410.0):
                    self.assertEqual(fetch_shared('Claude', force=True, cache_root=root), fresh[0])
                self.assertEqual(fetch_mock.call_count, 3)
