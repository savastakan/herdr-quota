import re
import overview
import meter
import usage_view
import curses
import fcntl
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime
from pathlib import Path

NAMES = ('Claude', 'Codex', 'Gemini')
POLL_INTERVAL = {'Claude': 240, 'Codex': 120, 'Gemini': 120}
CACHE_TTL = {'Claude': 210, 'Codex': 105, 'Gemini': 105}
RATE_LIMIT_BACKOFF = 300
MAX_RATE_LIMIT_BACKOFF = 1800
RETENTION_SECONDS = 600
# Weekly windows change slowly; keep the last reading until the window resets.
WEEKLY_RETENTION_SECONDS = float('inf')
WINDOW_ORDER = {'5h': 0, '7d': 1, '24h': 1, 'Fable': 2}
TRANSIENT_ERRORS = ('Request timed out', 'Unable to fetch usage')
RATE_LIMIT_TERMS = ('429', 'rate limit', 'rate_limit', 'rate-limit', 'too many', 'cooldown')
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
    labels = row.get('rateWindowLabels') or {}
    windows = [(key, usage.get(key) or {}) for key in ('primary', 'secondary', 'tertiary')]
    if name == 'Claude':
        for extra in usage.get('extraRateWindows') or []:
            if 'fable' in (str(extra.get('id')) + str(extra.get('title'))).lower():
                windows.append(('Fable', extra.get('window') or extra))
    for i, (key, item) in enumerate(windows):
        percent = item.get('usedPercent')
        if not isinstance(percent, (float, int)):
            continue
        mins = item.get('windowMinutes')
        label = {300:'5h', 10080:'7d', 1440:'24h'}.get(mins, str(i+1))
        if key == 'Fable':
            label = key
        elif i == 2:
            if name == 'Claude' and 'fable' in str(labels.get('tertiary', '')).lower():
                label = 'Fable'
            else:
                continue
        reset = None
        if item.get('resetsAt'):
            try:
                reset = datetime.fromisoformat(item['resetsAt'].replace('Z','+00:00')).timestamp()
            except ValueError:
                pass
        result.append((label, percent, reset))
    if name == 'Claude' and result and not any(item[0] == 'Fable' for item in result):
        if any(entry.get('id') == 'claude-model-breakdown'
               for section in usage.get('details') or []
               for entry in section.get('rows') or []):
            result.append(('Fable', None, None))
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


def is_rate_limited(text):
    lower = str(text or '').lower()
    return any(term in lower for term in RATE_LIMIT_TERMS)


def base_label(label):
    text = label.rstrip('*')
    return text[4:] if text.startswith('OmO ') else text


def is_omo_rows(rows):
    return isinstance(rows, list) and bool(rows) and rows[0][0].startswith('OmO ')


def retention_for(key, max_age=None):
    if max_age is not None:
        return max_age
    return WEEKLY_RETENTION_SECONDS if key in ('7d', 'Fable') else RETENTION_SECONDS


def format_retained(windows, omo, now, max_age=None):
    items = []
    for key, (pct, reset, seen_at) in windows.items():
        limit = retention_for(key, max_age)
        if reset is not None and reset > now and 0 <= now - seen_at < limit:
            items.append((key, pct, reset))
    items.sort(key=lambda row: (WINDOW_ORDER.get(row[0], 9), row[0]))
    if not items:
        return None
    rows = [(key + '*', pct, reset) for key, pct, reset in items]
    if omo:
        rows[0] = ('OmO ' + rows[0][0], rows[0][1], rows[0][2])
    return rows


def retain_windows(state, current, now, max_age=None):
    prev_omo = bool((state or {}).get('omo'))
    prev_windows = dict((state or {}).get('windows') or {})

    if isinstance(current, list):
        cur_omo = is_omo_rows(current)
        merged = dict(prev_windows) if cur_omo == prev_omo else {}
        display = {}
        missing = {}
        for label, pct, reset in current:
            key = base_label(label)
            if pct is None:
                missing[key] = (key, None, None)
                continue
            stale = label.endswith('*')
            display[key] = (key + '*' if stale else key, pct, reset)
            if not stale:
                merged[key] = [pct, reset, now]
        for key, (pct, reset, seen_at) in list(merged.items()):
            if key in display:
                continue
            limit = retention_for(key, max_age)
            if reset is not None and reset > now and 0 <= now - seen_at < limit:
                display[key] = (key + '*', pct, reset)
            else:
                merged.pop(key, None)
        for key, row in missing.items():
            if key not in display:
                display[key] = row
        ordered = [display[k] for k in sorted(display, key=lambda k: (WINDOW_ORDER.get(k, 9), k))]
        if cur_omo and ordered:
            ordered[0] = ('OmO ' + ordered[0][0], ordered[0][1], ordered[0][2])
        return ordered, {'omo': cur_omo, 'windows': merged}

    if current in TRANSIENT_ERRORS:
        retained = format_retained(prev_windows, prev_omo, now, max_age)
        if retained:
            return retained, {'omo': prev_omo, 'windows': prev_windows}
    return current, {'omo': False, 'windows': {}}


def cache_dir():
    candidates = [
        Path(os.getenv('XDG_CACHE_HOME') or (Path.home() / '.cache')) / 'herdr-quota',
        Path(os.getenv('XDG_RUNTIME_DIR') or tempfile.gettempdir()) / f'herdr-quota-{os.getuid()}',
    ]
    for path in candidates:
        try:
            path.mkdir(mode=0o700, parents=True, exist_ok=True)
            info = path.lstat()
            if path.is_symlink() or info.st_uid != os.getuid():
                continue
            os.chmod(path, 0o700)
            return path
        except OSError:
            continue
    return None


def load_cache(path):
    try:
        return json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError, TypeError):
        return {}


def save_cache(path, payload):
    tmp = path.with_name(f'{path.name}.{os.getpid()}.tmp')
    try:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, 'w', encoding='utf-8') as handle:
            json.dump(payload, handle)
        os.replace(tmp, path)
    except OSError:
        try:
            tmp.unlink()
        except OSError:
            pass


def valid_cached_rows(rows, state, now, max_age=None):
    windows = (state or {}).get('windows') or {}
    omo = bool((state or {}).get('omo'))
    out = []
    for label, pct, reset in rows:
        if pct is not None and label.endswith('*'):
            key = base_label(label)
            info = windows.get(key)
            seen_at = info[2] if info else 0
            limit = retention_for(key, max_age)
            if reset is None or reset <= now or not 0 <= now - seen_at < limit:
                continue
        out.append((label, pct, reset))
    if omo and out and not out[0][0].startswith('OmO '):
        out[0] = ('OmO ' + out[0][0], out[0][1], out[0][2])
    return out


def fetch_status(name, *, allow_cli_fallback=False):
    live, limited = fetch_cli_status(name, allow_cli_fallback=allow_cli_fallback)
    if name != 'Claude':
        return live, limited
    labels = set() if isinstance(live, str) else {row[0] for row in live if row[1] is not None}
    if '5h' in labels and 'Fable' in labels:
        return live, limited
    try:
        path = os.path.expanduser('~/.omo/agent/subscription-usage.json')
        with open(path, encoding='utf-8') as source:
            account = json.load(source)['accounts']['anthropic-subscription/default']
        cached = omo_claude(account, time.time())
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return live, limited
    if cached and labels < {row[0] for row in cached}:
        return [('OmO ' + cached[0][0], *cached[0][1:]), *cached[1:]], limited
    return live, limited


def fetch(name):
    return fetch_status(name)[0]


def omo_stale_fable(now, path=None):
    """Last Fable reading OmO saved for the default account, even if old, until reset."""
    try:
        path = path or os.path.expanduser('~/.omo/agent/subscription-usage.json')
        with open(path, encoding='utf-8') as source:
            account = json.load(source)['accounts']['anthropic-subscription/default']
        for window in account.get('windows') or []:
            if window.get('id') != 'claude:7d_fable':
                continue
            pct = window.get('usedPercent')
            reset = datetime.fromisoformat(window['resetsAt'].replace('Z', '+00:00')).timestamp()
            if isinstance(pct, (int, float)) and reset > now:
                return pct, reset, account.get('updatedAt', 0) / 1000
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        pass
    return None


def fill_fable(rows, state, now):
    """Show a stale Fable reading instead of n/a when only an older one is known."""
    if not isinstance(rows, list) or not rows or (state or {}).get('omo'):
        return rows, state
    if any(base_label(r[0]) == 'Fable' and r[1] is not None for r in rows):
        return rows, state
    stale = omo_stale_fable(now)
    if not stale:
        return rows, state
    pct, reset, seen_at = stale
    rows = [r for r in rows if base_label(r[0]) != 'Fable'] + [('Fable*', pct, reset)]
    state = dict(state or {})
    windows = dict(state.get('windows') or {})
    windows.setdefault('Fable', [pct, reset, seen_at])
    state['windows'] = windows
    return rows, state


def fetch_shared(name, *, force=False, cache_root=None):
    root = cache_root if cache_root is not None else cache_dir()
    if root is None:
        return fetch(name)
    lock_path = root / f'{name.lower()}.lock'
    data_path = root / f'{name.lower()}.json'
    try:
        lock_fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
    except OSError:
        return fetch(name)
    with os.fdopen(lock_fd, 'r+', encoding='utf-8') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX)
        except OSError:
            pass
        now = time.time()
        entry = load_cache(data_path)
        state = entry.get('state') or {}
        ts = entry.get('ts', 0)
        backoff = entry.get('backoff_until', 0)
        failures = entry.get('failures', 0)
        cached_rows = entry.get('rows')
        retained_now = format_retained(state.get('windows') or {}, bool(state.get('omo')), now)
        if not force:
            if isinstance(cached_rows, list) and 0 <= now - ts < CACHE_TTL[name]:
                rows = valid_cached_rows(cached_rows, state, now)
                if rows:
                    return rows
            if now < backoff:
                if retained_now:
                    if (isinstance(cached_rows, list)
                            and any(r[0] == 'Fable' and r[1] is None for r in cached_rows)
                            and not any(base_label(r[0]) == 'Fable' for r in retained_now)):
                        retained_now = retained_now + [('Fable', None, None)]
                    return (fill_fable(retained_now, state, now)[0]
                            if name == 'Claude' else retained_now)
                return 'Unable to fetch usage'
        live, limited = fetch_status(name, allow_cli_fallback=not retained_now)
        now = time.time()
        merged, next_state = retain_windows(state, live, now)
        if name == 'Claude':
            merged, next_state = fill_fable(merged, next_state, now)
        failures = failures + 1 if limited else 0
        delay = min(RATE_LIMIT_BACKOFF * 2 ** max(failures - 1, 0), MAX_RATE_LIMIT_BACKOFF)
        payload = {
            'ts': now if isinstance(live, list) else ts,
            'rows': [list(row) for row in merged] if isinstance(merged, list) else None,
            'state': next_state,
            'backoff_until': now + delay if limited else 0,
            'failures': failures,
        }
        save_cache(data_path, payload)
        return merged


def run_codexbar(name, *extra):
    p = subprocess.run(
        [CLI, 'usage', '--provider', name.lower(), *extra, '--format', 'json', '--json-only'],
        stdin=subprocess.DEVNULL, capture_output=True, timeout=35,
    )
    stderr = p.stderr.decode(errors='replace')
    try:
        data = json.loads(p.stdout) if p.stdout.strip() else None
    except ValueError:
        data = None
    if data is not None:
        row = data[0] if isinstance(data, list) and data else data
        err = row.get('error') if isinstance(row, dict) else None
        if err:
            return parse(name, data), is_rate_limited(err) or is_rate_limited(stderr)
        parsed = parse(name, data)
        if isinstance(parsed, list):
            return parsed, False
        return parsed, is_rate_limited(stderr)
    return 'Unable to fetch usage', is_rate_limited(stderr)


def fetch_cli_status(name, *, allow_cli_fallback=False):
    try:
        if name == 'Gemini':
            agy = shutil.which('agy') or os.path.expanduser('~/.local/bin/agy')
            p = subprocess.run([agy, 'usage', '--json'], stdin=subprocess.DEVNULL,
                               capture_output=True, timeout=60,
                               env=dict(os.environ, AGY_CLI_DISABLE_AUTO_UPDATE='true'))
            if p.returncode or not p.stdout.strip():
                return gemini_error(p.stderr), False
            return gemini_usage(json.loads(p.stdout)), False
        if name == 'Claude':
            result, limited = run_codexbar('Claude', '--source', 'oauth')
            if isinstance(result, list):
                return result, False
            if limited:
                if allow_cli_fallback:
                    cli_result, _ = run_codexbar('Claude', '--source', 'cli')
                    if isinstance(cli_result, list):
                        return cli_result, True
                return result, True
            return run_codexbar('Claude')
        return run_codexbar(name)
    except FileNotFoundError:
        return ('agy not found' if name == 'Gemini' else 'CodexBar not found'), False
    except subprocess.TimeoutExpired:
        return 'Request timed out', False
    except (OSError, ValueError, AttributeError, IndexError, TypeError):
        return 'Unable to fetch usage', False


def fetch_cli(name):
    return fetch_cli_status(name)[0]


def remaining(reset):
    if not reset:
        return ''
    m = max(0, int((reset-time.time())/60))
    return f'{m//1440}d {m//60%24}h' if m >= 1440 else f'{m//60}h {m%60:02}m'


def reset_text(reset, countdown):
    if not reset:
        return ''
    when = datetime.fromtimestamp(reset)
    at = f'{when:%H:%M}'
    if reset - time.time() >= 86400:
        at = f'{when.day}{when:%b} {at}'
    return f"/{remaining(reset).replace(' ', '')}({at})" if countdown else '/' + at


def quota_line(values, width):
    # 0 countdown and reset, 1 reset, 2 shared resets once, 3 short names,
    # 4 no resets, 5 short errors, 6 everything abbreviated.
    for mode in range(7):
        parts = []
        for name in NAMES:
            data = values.get(name, '…')
            title = name[:2] if mode in (3, 6) else name
            if isinstance(data, str):
                short = 'verify' if data == 'Verify: agy usage' else '…' if data == '…' else 'n/a'
                parts.append(title + ' ' + (data if mode < 5 else short))
                continue
            windows = []
            if name == 'Claude' and not any(label.rstrip('*').endswith('5h') for label, _, _ in data):
                windows.append('5h:n/a' if mode < 6 else '5:?')
            shown = None
            for label, pct, reset in data:
                key = label if mode < 6 else label[:1]
                if pct is None:
                    windows.append(f'{key}:n/a' if mode < 6 else f'{key}:?')
                    continue
                shared = mode > 1 and reset and shown and abs(reset - shown) < 60
                timer = '' if mode > 3 or shared else reset_text(reset, mode == 0)
                shown = reset
                windows.append(f'{key}:{pct:.0f}%' + timer)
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
    r'Today|All|Tok|F|working|running|done|blocked|pending|idle|unknown|n/a)\b|[?|…]'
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
    tasks = {name: (POLL_INTERVAL[name], fetch_shared, (name,)) for name in NAMES}
    tasks['local'] = (30, meter.LocalHistory(Path.home()).read, ())
    for name in ('Claude', 'Codex'):
        tasks['native' + name] = (120, meter.native, (CLI, name))
    tasks.update(system=(15, overview.snapshot, ()), slurm=(60, overview.jobs, ()))
    pending, values, deadlines, history, force_refresh = {}, {}, {}, {}, set()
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
                if name in force_refresh:
                    force_refresh.discard(name)
                    pending[name] = pool.submit(func, *args, force=True)
                else:
                    pending[name] = pool.submit(func, *args)
                deadlines[name] = now + interval
        for name, task in list(pending.items()):
            if task.done():
                if name in ('local', 'nativeClaude', 'nativeCodex'):
                    page_key = None
                try:
                    value = task.result()
                    if name in NAMES:
                        value, history[name] = retain_windows(history.get(name), value, time.time())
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
            force_refresh.update(NAMES)
            deadlines = {k: v for k, v in deadlines.items() if k in pending}



if __name__ == '__main__':
    if '--once' in sys.argv:
        with ThreadPoolExecutor(6) as pool:
            reads = {'native' + name: pool.submit(meter.native, CLI, name)
                     for name in ('Claude', 'Codex')}
            reads['local'] = pool.submit(meter.LocalHistory(Path.home()).read)
            for name, data in zip(NAMES, pool.map(lambda n: fetch_shared(n, force=True), NAMES)):
                print(name, data)
            usage = {}
            for key, task in reads.items():
                rows = task.result()
                usage[key] = rows if rows is not None else 'n/a'
            print(*usage_view.pages(usage, 240), sep='\n')
    else:
        curses.wrapper(dashboard)
