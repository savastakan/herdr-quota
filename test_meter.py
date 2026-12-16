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
        entries = [('Claude', ['1K', '1.63B']),
                   ('↳Fable', ['1K', '1.37B']),
                   ('Codex', ['2M', '74.27M']),
                   ('Gemini', ['36.74K', '809.3M'])]
        today, all_time = columns(entries, 190)
        self.assertTrue(today.startswith('Today'))
        self.assertTrue(all_time.startswith('All'))
        self.assertEqual(len(today), len(all_time))
        self.assertLessEqual(len(today), 190 - 3 - 122)
        compact = columns(entries, 175)[0]
        self.assertIn('Cl ', compact)
        self.assertLessEqual(len(compact), 175 - 3 - 122)
        for name, amounts in entries:
            self.assertEqual(today.index(name), all_time.index(name))
            self.assertIn(amounts[0], today)
            self.assertIn(amounts[1], all_time)
        self.assertEqual(columns(entries, 80), [])

    def test_fable_is_a_subset_and_all_includes_previous_days(self):
        today = date.today()
        report = {'reportingPeriod': 'all', 'provider': 'claude', 'daily': [
            {'date': (today - timedelta(days=1)).isoformat(), 'totalTokens': 10},
            {'date': today.isoformat(), 'totalTokens': 24, 'modelBreakdowns': [
                {'modelName': 'claude-fable-5-2', 'totalTokens': 20},
                {'modelName': 'claude-opus', 'totalTokens': 4}]}]}
        totals = summarize(native_rows(report, 'Claude'), today)
        self.assertEqual(totals['Claude'], (Amount(24), Amount(34)))
        self.assertEqual(totals['Fable'], (Amount(20), Amount(20)))

    def test_mirrored_usage_survives_native_failure_without_double_counting(self):
        with TemporaryDirectory() as root:
            home = Path(root)
            for folder in ('.omo/agent/sessions/a', '.pi/agent/sessions/b', '.claude/projects/c'):
                path = home / folder / 'log.jsonl'
                path.parent.mkdir(parents=True)
                msg = {'id': 'msg_123', 'role': 'assistant', 'responseId': 'msg_123',
                       'model': 'claude-opus', 'usage': {'totalTokens': 42}}
                path.write_text(json.dumps({'message': msg, 'timestamp': '2025-12-12T12:00:00Z'}))
            reader = LocalHistory(home)
            rows = reader.read()
            self.assertEqual(rows, reader.read())
            values = {'local': rows, 'nativeClaude': [(date(2025, 12, 12), 'Claude', Amount(42))]}
            self.assertIn('Claude 0 / 42', pages(values, 180)[0])
            values['nativeClaude'] = 'n/a'
            self.assertIn('Claude* 0 / 42', pages(values, 180)[0])

    def test_antigravity_counts_cache_once(self):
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
            self.assertEqual(rows[0][1:3], ('Gemini', Amount(36)))

    def test_narrow_pages_keep_all_providers_without_prices(self):
        values = {'local': [(date.today(), name, Amount(7200), False)
                            for name in ('Claude', 'Codex', 'Gemini')]}
        lines = pages(values, 40)
        self.assertTrue(all(len(line) <= 40 for line in lines))
        self.assertTrue(all('$' not in line for line in lines))
        for label in ('Claude*', 'Codex*', 'Gemini'):
            self.assertIn(f'{label} 7.2K / 7.2K', ' | '.join(lines))
