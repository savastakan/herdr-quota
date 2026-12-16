"""Local token usage by model family."""
import json
import sqlite3
import subprocess
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Optional

import agy_meter


@dataclass(frozen=True)
class Amount:
    tokens: int = 0

    def __add__(self, other: 'Amount') -> 'Amount':
        return Amount(self.tokens + other.tokens)


def amount(tokens: int) -> Amount:
    if not isinstance(tokens, int) or tokens < 0:
        raise ValueError('Invalid token count')
    return Amount(tokens)


def family(model: str) -> Optional[str]:
    model = model.lower().split('/')[-1]
    if model.startswith('claude'):
        return 'Fable' if 'fable' in model else 'Claude'
    if model.startswith(('gpt-', 'codex', 'o1-', 'o3-', 'o4-')):
        return 'Codex'
    if model.startswith('gemini'):
        return 'Gemini'
    return None


def native_rows(report: dict, name: str) -> list:
    if report.get('reportingPeriod') != 'all' or report.get('provider') != name.lower():
        raise ValueError('Expected all-history native report')
    rows = []
    for item in report['daily']:
        day = date.fromisoformat(item['date'])
        total = item['totalTokens']
        models = item.get('modelBreakdowns') or []
        if models and sum(m['totalTokens'] for m in models) == total:
            for model in models:
                label = 'Fable' if family(model['modelName']) == 'Fable' else name
                rows.append((day, label, amount(model['totalTokens'])))
        else:
            rows.append((day, name, amount(total)))
    return rows


def native(cli: str, name: str) -> Optional[list]:
    try:
        raw = subprocess.check_output(
            [cli, 'cost', '--provider', name.lower(), '--period', 'all',
             '--provider-native-only', '--format', 'json', '--json-only'],
            stdin=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=55)
        report = json.loads(raw)
        return native_rows(report[0] if isinstance(report, list) else report, name)
    except (OSError, subprocess.SubprocessError, ValueError, TypeError, KeyError,
            AttributeError, IndexError):
        return None


def session(path: Path) -> list:
    events = []
    with path.open('rb') as source:
        for line in source:
            if b'"usage"' not in line:
                continue
            try:
                row = json.loads(line)
                msg = row['message']
                if msg['role'] != 'assistant':
                    continue
                label = family(msg['model'])
                usage = msg['usage']
                if not label or not usage.get('totalTokens'):
                    continue
                day = datetime.fromisoformat(row['timestamp'].replace('Z', '+00:00')).astimezone().date()
                value = amount(usage['totalTokens'])
                key = msg.get('responseId') or (row['timestamp'], row.get('id'), msg['model'], value.tokens)
                events.append((key, day, label, value))
            except (KeyError, TypeError, AttributeError, ValueError):
                continue  # A writer may not have finished the last line.
    return events


def claude_ids(path: Path) -> set:
    """Claude's subscription bridge also writes native Claude Code history."""
    ids = set()
    with path.open('rb') as source:
        for line in source:
            if b'"usage"' in line and b'msg_' in line:
                try:
                    message = json.loads(line)['message']
                    if message['role'] == 'assistant' and message.get('usage'):
                        ids.add(message['id'])
                except (KeyError, ValueError, TypeError):
                    continue
    return ids


class LocalHistory:
    """Cache extracted counters, not prompts or responses, between panel refreshes."""

    def __init__(self, home: Path):
        self.home = home
        self.cache: dict[tuple, tuple] = {}

    def read(self) -> list:
        files = [path for root in ('.omo', '.pi')
                 for path in (self.home / root / 'agent/sessions').glob('*/*.jsonl')]
        files.extend((self.home / '.gemini/antigravity-cli/conversations').glob('*.db'))
        files.extend((self.home / '.claude/projects').rglob('*.jsonl'))
        cache: dict[tuple, tuple] = {}
        models, events, rows, seen, mirrored = {}, [], [], set(), set()
        for path in files:
            try:
                stat = path.stat()
                key: tuple = (path, stat.st_mtime_ns, stat.st_size)
                if path.suffix == '.db':
                    wal = path.with_name(path.name + '-wal')
                    if wal.exists():
                        key += (wal.stat().st_mtime_ns,)
                    model_map, calls = self.cache[key] if key in self.cache else agy_meter.conversation(path)
                    cache[key] = model_map, calls
                    models.update(model_map)
                    events.extend(calls)
                elif self.home / '.claude/projects' in path.parents:
                    cache[key] = self.cache[key] if key in self.cache else (claude_ids(path),)
                    mirrored.update(cache[key][0])
                else:
                    cache[key] = self.cache[key] if key in self.cache else (session(path),)
                    for identity, day, label, value in cache[key][0]:
                        if identity not in seen:
                            rows.append((day, label, value, identity))
                            seen.add(identity)
            except (OSError, sqlite3.Error, ValueError, KeyError, IndexError,
                    TypeError, OverflowError, AttributeError):
                continue
        self.cache = cache
        for day, model_id, counts, request in events:
            model = models.get(model_id, '')
            label = family(model)
            if label and (not request or request not in seen):
                rows.append((day, label, amount(sum(counts)), request))
                seen.add(request)
        return [(day, label, value, identity in mirrored) for day, label, value, identity in rows]


def summarize(rows: list, today: date) -> dict:
    result: dict[str, tuple[Amount, Amount]] = {}
    for day, label, value in rows:
        labels = ('Claude', 'Fable') if label == 'Fable' else (label,)
        for name in labels:
            current, total = result.get(name, (Amount(), Amount()))
            result[name] = (current + value if day == today else current, total + value)
    return result
