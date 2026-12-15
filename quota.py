import re
import overview
import meter
import usage_view
import curses
import json
import os
import shutil
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime
from pathlib import Path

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


def gemini_error(stderr):
    message = stderr.lower()
    if b'verify your account' in message:
        return 'Verify: agy usage'
    if b'not logged in' in message or b'sign in' in message:
        return 'Run agy login'
    return 'Run agy usage'


def omo_claude(account, now):
    if not 0 <= now - account.get('updatedAt', 0) / 1000 < 600:
        return None
    usage = {}
    for window in account.get('windows', []):
        key = window.get('id')
        if key == 'claude:7d_fable':
            usage['extraRateWindows'] = [{'id': key, 'window': window}]
        elif key in ('claude:5h', 'claude:7d'):
            usage['primary' if key == 'claude:5h' else 'secondary'] = window
    data = parse('Claude', {'usage': usage})
    if isinstance(data, list):
        return [row for row in data if row[2] is None or row[2] > now] or None
    return None


def fetch(name):
    live = fetch_cli(name)
    if name != 'Claude':
        return live
    labels = set() if isinstance(live, str) else {row[0] for row in live}
    if '5h' in labels or 'Fable' in labels:
        return live
    try:
        path = os.path.expanduser('~/.omo/agent/subscription-usage.json')
        with open(path, encoding='utf-8') as source:
            account = json.load(source)['accounts']['anthropic-subscription/default']
        cached = omo_claude(account, time.time())
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return live
    if cached and labels < {row[0] for row in cached}:
        return [('OmO ' + cached[0][0], *cached[0][1:]), *cached[1:]]
    return live


def fetch_cli(name):
    try:
        if name == 'Gemini':
            agy = shutil.which('agy') or os.path.expanduser('~/.local/bin/agy')
            p = subprocess.run([agy,'usage','--json'], stdin=subprocess.DEVNULL,
                               capture_output=True, timeout=60,
                               env=dict(os.environ, AGY_CLI_DISABLE_AUTO_UPDATE='true'))
            if p.returncode or not p.stdout.strip():
                return gemini_error(p.stderr)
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


def reset_at(reset, clock=False):
    if not reset:
        return ''
    when = datetime.fromtimestamp(reset)
    if reset - time.time() < 86400:
        return f'{when:%H:%M}'
    return f'{when.day}{when:%b}' + (f' {when:%H:%M}' if clock else '')


def reset_text(reset, mode):
    if not reset or mode > 2:
        return ''
    if mode == 2:
        return '/' + reset_at(reset)
    return f"/{remaining(reset).replace(' ', '')}({reset_at(reset, clock=mode == 0)})"


def quota_line(values, width):
    for mode in range(6):
        parts = []
        for name in NAMES:
            data = values.get(name, '…')
            title = name if mode < 5 else name[:2]
            if isinstance(data, str):
                short = 'verify' if data == 'Verify: agy usage' else '…' if data == '…' else 'n/a'
                parts.append(title + ' ' + (data if mode < 4 else short))
                continue
            windows = []
            if name == 'Claude' and not any(label.rstrip('*').endswith('5h') for label, _, _ in data):
                windows.append('5h:n/a' if mode < 5 else '5:?')
            for label, pct, reset in data:
                key = label if mode < 5 else label[:1]
                windows.append(f'{key}:{pct:.0f}%' + reset_text(reset, mode))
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
        if len(' '.join(parts + [part])) <= width:
            parts.append(part)
    spaced = ' | '.join(parts)
    return spaced if len(spaced) <= width else ' '.join(parts)


GREEN, YELLOW, RED, CYAN = range(1, 5)
TOKENS = re.compile(
    r'\d+%|\d+/\d+|\b(?:Claude|Codex|Gemini|Cl|Co|Ge|Fable|TRUBA|CPU|RAM|Disk|Jobs|Load|'
    r'Today|All|Tok|USD|F|working|running|done|blocked|pending|idle|unknown|n/a)\b|[?|…]'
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
    pool = ThreadPoolExecutor(10)
    tasks = {name: (120, fetch, (name,)) for name in NAMES}
    tasks['local'] = (30, meter.LocalHistory(Path.home()).read, ())
    for name in ('Claude', 'Codex'):
        tasks['native' + name] = (120, meter.native, (CLI, name))
    tasks.update(system=(15, overview.snapshot, ()), slurm=(60, overview.jobs, ()))
    pending, values, deadlines, last_ok = {}, {}, {}, {}
    if overview.truba_host():
        for cluster in ('cuda', 'arf'):
            tasks[cluster] = (60, overview.cluster_nodes, (cluster,))
            values[cluster] = {}
    page_key = None
    page = 0
    while True:
        now = time.monotonic()
        for name, (interval, func, args) in tasks.items():
            if name not in pending and now >= deadlines.get(name, 0):
                pending[name] = pool.submit(func, *args)
                deadlines[name] = now + interval
        for name, task in list(pending.items()):
            if task.done():
                if name in ('local', 'nativeClaude', 'nativeCodex'):
                    page_key = None
                try:
                    value = task.result()
                    if name in NAMES and isinstance(value, list):
                        last_ok[name] = now
                    elif (value in ('Request timed out', 'Unable to fetch usage')
                          and name in last_ok and now - last_ok[name] < 600):
                        previous = values.get(name)
                        if isinstance(previous, list):
                            now_wall = time.time()
                            value = [(label.rstrip('*') + '*', pct, reset)
                                     for label, pct, reset in previous
                                     if reset and reset > now_wall] or value
                    values[name] = 'n/a' if value is None else value
                except Exception:
                    values[name] = [('System', 'n/a')] if name == 'system' else 'n/a'
                del pending[name]
        screen.erase()
        h,w = screen.getmaxyx()
        new_key = (w, h, date.today())
        if new_key != page_key:
            right = usage_view.columns(usage_view.readings(values), w) if h >= 2 else []
            pages = [] if right else usage_view.pages(values, w)
            page_key = new_key
        left = w - len(right[0]) - 3 if right else w
        top, status = quota_line(values, left), status_line(values, left)
        if right:
            lines = [f'{text:<{left}} │ {usage}' for text, usage in zip((top, status), right)]
        elif h == 1:
            views = [top, status, *pages]
            lines = [views[page % len(views)]]
        else:
            views = [status, *pages]
            lines = [top, views[page % len(views)]]
        for y, line in enumerate(lines):
            try:
                draw_line(screen, y, line, colors)
            except curses.error:
                pass
        screen.refresh()
        key = screen.getch()
        if key in (27,ord('q')):
            return
        if key == ord('t'):
            page += 1
        if key == ord('r'):
            deadlines = {k: v for k, v in deadlines.items() if k in pending}



if __name__ == '__main__':
    if '--once' in sys.argv:
        with ThreadPoolExecutor(6) as pool:
            reads = {'native' + name: pool.submit(meter.native, CLI, name)
                     for name in ('Claude', 'Codex')}
            reads['local'] = pool.submit(meter.LocalHistory(Path.home()).read)
            for name, data in zip(NAMES,pool.map(fetch,NAMES)):
                print(name,data)
            usage = {}
            for key, task in reads.items():
                rows = task.result()
                usage[key] = rows if rows is not None else 'n/a'
            print(*usage_view.pages(usage, 240), sep='\n')
    else:
        curses.wrapper(dashboard)
