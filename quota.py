import re
import overview
import curses
import json
import os
import shutil
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime

NAMES = ('Claude', 'Codex', 'Gemini')
CLI = shutil.which('codexbar') or os.path.expanduser('~/.local/bin/codexbar')


def parse(name, data):
    row = data[0] if isinstance(data, list) else data
    if row.get('error'):
        msg = str(row['error']).lower()
        return 'Sign in to ' + name.lower() if any(
            s in msg for s in ('not logged', 'unauthorized', 'authenticate', 'login required')
        ) else 'Unable to fetch usage'
    result = []
    usage = row.get('usage') or {}
    windows = [(key, usage.get(key) or {}) for key in ('primary','secondary','tertiary')]
    if name == 'Claude':
        for extra in usage.get('extraRateWindows') or []:
            if 'fable' in (str(extra.get('id')) + str(extra.get('title'))).lower():
                windows.append(('Fable', extra.get('window') or {}))
    for i, (key, item) in enumerate(windows):
        percent = item.get('usedPercent')
        if not isinstance(percent, (float, int)):
            continue
        mins = item.get('windowMinutes')
        label = {300:'5h', 10080:'7d', 1440:'24h'}.get(mins, str(i+1))
        if key == 'Fable':
            label = key
        elif i == 2:
            continue
        reset = None
        if item.get('resetsAt'):
            try:
                reset = datetime.fromisoformat(item['resetsAt'].replace('Z','+00:00')).timestamp()
            except ValueError:
                pass
        result.append((label, percent, reset))
    return result or 'No quota data'


def gemini_usage(data):
    groups = data.get('command', {}).get('data', data).get('groups') or []
    usage = {}
    for group in groups:
        if not group.get('name','').lower().startswith('gemini'):
            continue
        for bucket in group.get('buckets') or []:
            window = bucket.get('window')
            left = bucket.get('remaining_fraction')
            if window not in ('5h', 'weekly') or not isinstance(left,(float,int)) or not 0 <= left <= 1:
                continue
            key, mins = ('primary',300) if window == '5h' else ('secondary',10080)
            usage[key] = dict(usedPercent=100*(1-left), windowMinutes=mins,
                              resetsAt=bucket.get('reset_time'))
    return parse('Gemini', {'usage':usage}) if usage else 'No quota data. Run agy usage'


def fetch(name):
    try:
        if name == 'Gemini':
            agy = shutil.which('agy') or os.path.expanduser('~/.local/bin/agy')
            p = subprocess.run([agy,'usage','--json'], stdin=subprocess.DEVNULL,
                               capture_output=True, timeout=60,
                               env=dict(os.environ, AGY_CLI_DISABLE_AUTO_UPDATE='true'))
            if p.returncode or not p.stdout.strip():
                return 'Run agy usage'
            return gemini_usage(json.loads(p.stdout))
        p = subprocess.run([CLI, 'usage', '--provider', name.lower(), '--format',
                            'json', '--json-only'], capture_output=True, timeout=35)
        return parse(name, json.loads(p.stdout))
    except FileNotFoundError:
        return 'agy not found' if name == 'Gemini' else 'CodexBar not found'
    except subprocess.TimeoutExpired:
        return 'Request timed out'
    except (OSError, ValueError, AttributeError, IndexError, TypeError):
        return 'Unable to fetch usage'


def remaining(reset):
    if not reset:
        return ''
    m = max(0, int((reset-time.time())/60))
    return f'{m//1440}d {m//60%24}h' if m >= 1440 else f'{m//60}h {m%60:02}m'


def quota_line(values, width):
    for mode in range(4):
        parts = []
        for name in NAMES:
            data = values.get(name, '…')
            title = name if mode < 3 else name[:2]
            if isinstance(data, str):
                parts.append(title + ' ' + (data if mode < 2 else '…' if data == '…' else 'n/a'))
                continue
            windows = []
            for label, pct, reset in data:
                timer = remaining(reset).replace(' ', '') if mode == 0 else ''
                key = label if mode < 3 else label[:1]
                windows.append(f'{key}:{pct:.0f}%' + (f'/{timer}' if timer else ''))
            parts.append(title + ' ' + ' '.join(windows))
        line = ' | '.join(parts)
        if len(line) <= width:
            return line
    return line[:width]


def status_line(values, width):
    parts = []
    if 'cuda' in values or 'arf' in values:
        nodes = {}
        for key in ('cuda', 'arf'):
            if isinstance(values.get(key), dict):
                nodes.update(values[key])
        parts.append('TRUBA')
        for model in ('H200', 'H100', 'A100', 'V100', 'P100'):
            if model == 'A100' and model not in nodes:
                continue
            part = model + ':' + nodes.get(model, '?')
            if len(' '.join(parts + [part])) <= width:
                parts.append(part)
        parts = [' '.join(parts)[:width]]
    for label, value in values.get('system', [('', 'Loading…')]):
        if label == 'Jobs':
            value = values.get('slurm', '…')
        part = f'{label} {value}'.strip()
        if len(part) > 24:
            part = part[:23] + '…'
        if len(' | '.join(parts + [part])) <= width:
            parts.append(part)
    return ' | '.join(parts)


GREEN, YELLOW, RED, CYAN = range(1, 5)
TOKENS = re.compile(
    r'\d+%|\d+/\d+|\b(?:Claude|Codex|Gemini|Cl|Co|Ge|Fable|TRUBA|CPU|RAM|Disk|Jobs|Load|'
    r'working|running|done|blocked|pending|idle|unknown|n/a)\b|[?|…]'
)


def token_color(token):
    if token.endswith('%'):
        used = int(token[:-1])
        return RED if used >= 90 else YELLOW if used >= 70 else GREEN
    if token[0].isdigit():
        return GREEN if int(token.split('/')[0]) else RED
    if token in ('working', 'running', 'done'):
        return GREEN
    if token in ('blocked', 'pending', 'unknown', 'n/a', '?'):
        return YELLOW
    if token in ('|', '…', 'idle'):
        return 0
    return CYAN


def draw_line(screen, y, line, colors):
    line = ''.join(c if c.isprintable() else ' ' for c in line)
    screen.move(y, 0)
    end = 0
    for match in TOKENS.finditer(line):
        token = match.group()
        screen.addstr(line[end:match.start()], 0)
        color = token_color(token)
        attr = curses.color_pair(color) if colors else 0
        if color:
            attr |= curses.A_BOLD
        elif token == '|':
            attr |= curses.A_DIM
        screen.addstr(token, attr)
        end = match.end()
    screen.addstr(line[end:], 0)


def dashboard(screen):
    try:
        curses.curs_set(0)
    except curses.error:
        pass
    colors = curses.has_colors()
    if colors:
        curses.use_default_colors()
        for i, color in enumerate((curses.COLOR_GREEN, curses.COLOR_YELLOW,
                                   curses.COLOR_RED, curses.COLOR_CYAN), 1):
            curses.init_pair(i, color, -1)
    screen.timeout(500)
    pool = ThreadPoolExecutor(7)
    tasks = {name: (120, fetch, (name,)) for name in NAMES}
    tasks.update(system=(15, overview.snapshot, ()), slurm=(60, overview.jobs, ()))
    pending, values, deadlines = {}, {}, {}
    if overview.truba_host():
        for cluster in ('cuda', 'arf'):
            tasks[cluster] = (60, overview.cluster_nodes, (cluster,))
            values[cluster] = {}
    while True:
        now = time.monotonic()
        for name, (interval, func, args) in tasks.items():
            if name not in pending and now >= deadlines.get(name, 0):
                pending[name] = pool.submit(func, *args)
                deadlines[name] = now + interval
        for name, task in list(pending.items()):
            if task.done():
                try:
                    values[name] = task.result()
                except Exception:
                    values[name] = [('System', 'n/a')] if name == 'system' else 'n/a'
                del pending[name]
        screen.erase()
        h,w = screen.getmaxyx()
        lines = [quota_line(values, w), status_line(values, w)]
        if h == 1:
            lines = [lines[int(now // 5) % 2]]
        for y, line in enumerate(lines):
            try:
                draw_line(screen, y, line, colors)
            except curses.error:
                pass
        screen.refresh()
        key = screen.getch()
        if key in (27,ord('q')):
            return
        if key == ord('r'):
            deadlines = {k: v for k, v in deadlines.items() if k in pending}



if __name__ == '__main__':
    if '--once' in sys.argv:
        with ThreadPoolExecutor(3) as pool:
            for name, data in zip(NAMES,pool.map(fetch,NAMES)):
                print(name,data)
    else:
        curses.wrapper(dashboard)
