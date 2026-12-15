import json
import sqlite3
import unittest
from datetime import date, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory

from meter import Amount, LocalHistory, native_rows, summarize
from usage_view import columns, pages


class MeterTests(unittest.TestCase):
    def test_fixed_periods_align_without_hiding_providers(self):
        entries = [('Claude', ['1K $1.00', '1.63B $1255.34']),
                   ('↳Fable', ['1K $1.00', '1.37B $1125.48']),
                   ('Codex', ['2M $1.50', '74.27M $54.96']),
                   ('Gemini', ['36.74K $0.11', '809.3M $306.38'])]
        today, all_time = columns(entries, 225)
        self.assertTrue(today.startswith('Today'))
        self.assertTrue(all_time.startswith('All'))
        self.assertEqual(len(today), len(all_time))
        self.assertLessEqual(len(today), 225 - 3 - 122)
        compact = columns(entries, 209)[0]
        self.assertIn('Cl ', compact)
        self.assertLessEqual(len(compact), 209 - 3 - 122)
        for name, amounts in entries:
            self.assertEqual(today.index(name), all_time.index(name))
            self.assertIn(amounts[0], today)
            self.assertIn(amounts[1], all_time)
        self.assertEqual(columns(entries, 80), [])

    def test_fable_is_a_subset_and_all_includes_previous_days(self):
        today = date.today()
        report = {'reportingPeriod': 'all', 'provider': 'claude', 'daily': [
            {'date': (today - timedelta(days=1)).isoformat(), 'totalTokens': 10, 'totalCost': 1},
            {'date': today.isoformat(), 'totalTokens': 24, 'totalCost': 5, 'modelBreakdowns': [
                {'modelName': 'claude-fable-5-2', 'totalTokens': 20, 'cost': 4},
                {'modelName': 'claude-opus', 'totalTokens': 4, 'cost': 1}]}]}
        totals = summarize(native_rows(report, 'Claude'), today)
        self.assertEqual(totals['Claude'], (Amount(24, 5), Amount(34, 6)))
        self.assertEqual(totals['Fable'], (Amount(20, 4), Amount(20, 4)))

    def test_mirrored_usage_survives_native_failure_without_double_counting(self):
        with TemporaryDirectory() as root:
            home = Path(root)
            for folder in ('.omo/agent/sessions/a', '.pi/agent/sessions/b', '.claude/projects/c'):
                path = home / folder / 'log.jsonl'
                path.parent.mkdir(parents=True)
                msg = {'id': 'msg_123', 'role': 'assistant', 'responseId': 'msg_123',
                       'model': 'claude-opus', 'usage': {'totalTokens': 42, 'cost': {'total': 1}}}
                path.write_text(json.dumps({'message': msg, 'timestamp': '2025-12-12T12:00:00Z'}))
            reader = LocalHistory(home)
            rows = reader.read()
            self.assertEqual(rows, reader.read())
            values = {'local': rows, 'nativeClaude': [(date(2025, 12, 12), 'Claude', Amount(42, 1))]}
            self.assertIn('Claude 0 $0.00 / 42 $1.00', pages(values, 180)[0])
            values['nativeClaude'] = 'n/a'
            self.assertIn('Claude* 0 $0.00 / 42 $1.00', pages(values, 180)[0])

    def test_antigravity_counts_cache_once_and_does_not_invent_a_price(self):
        with TemporaryDirectory() as root:
            folder = Path(root) / '.gemini/antigravity-cli/conversations'
            folder.mkdir(parents=True)
            db = sqlite3.connect(folder / 'one.db')
            db.execute('CREATE TABLE gen_metadata (idx INTEGER, data BLOB)')
            db.execute('CREATE TABLE steps (metadata BLOB)')
            # Model 1, 10 fresh input, 6 output (4 thinking), 20 cached.
            db.execute('INSERT INTO gen_metadata VALUES(0, ?)', (b'\x0a\x0b\x18\x01\x9a\x01\x06gemini',))
            db.execute('INSERT INTO steps VALUES(?)',
                       (b'\x0a\x02\x08\x01\x4a\x0a\x08\x01\x10\x0a\x18\x06\x28\x14\x48\x04',))
            db.commit()
            db.close()
            rows = LocalHistory(Path(root)).read()
            self.assertEqual(rows[0][1:3], ('Gemini', Amount(36, None)))

    def test_narrow_pages_keep_all_providers_and_unknown_cost(self):
        values = {'local': [(date.today(), name, Amount(7200, None), False)
                            for name in ('Claude', 'Codex', 'Gemini')]}
        lines = pages(values, 40)
        self.assertTrue(all(len(line) <= 40 for line in lines))
        for label in ('Claude*', 'Codex*', 'Gemini'):
            for period in ('Today', 'All'):
                self.assertIn(f'{label} {period} 7.2K $?', lines)
