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


def dashboard(screen):
    try:
        curses.curs_set(0)
    except curses.error:
        pass
    if curses.has_colors():
        curses.use_default_colors()
        for i, color in enumerate((curses.COLOR_GREEN, curses.COLOR_YELLOW,
                                   curses.COLOR_RED, curses.COLOR_CYAN), 1):
            curses.init_pair(i, color, -1)
    screen.timeout(500)
    pool = ThreadPoolExecutor(3)
    pending, values, deadline = {}, {}, 0
    while True:
        if time.monotonic() >= deadline and not pending:
            pending = {name:pool.submit(fetch, name) for name in NAMES}
            deadline = time.monotonic()+120
        for name, task in list(pending.items()):
            if task.done():
                values[name] = task.result()
                del pending[name]
        screen.erase()
        h,w = screen.getmaxyx()
        def put(y,x,s,c=0):
            if y >= h or x >= w:
                return
            try:
                screen.addstr(y,x,s[:w-x-1],curses.color_pair(c))
            except curses.error:
                pass

        columns = w >= 69 or h < 3
        width = w//3 if columns else w
        for i,name in enumerate(NAMES):
            x,y = (i*width,0) if columns else (0,i)
            data = values.get(name,'Loading…')
            if columns and h == 2 and isinstance(data,list) and len(data) == 2:
                for j,(label,pct,reset) in enumerate(data):
                    title = 'Fable' if label == 'Fable' else name+' '+label
                    timer = remaining(reset)
                    barlen = max(0,min(22,width-25))
                    n = min(barlen,max(0,round(pct*barlen/100)))
                    bar = '█'*n+'░'*(barlen-n)
                    line = f'{title:<9} {pct:3.0f}% {bar} {timer}'
                    put(j,x,line[:width-1],3 if pct>=80 else 2 if pct>=50 else 1)
                continue
            if not columns or h < 3:
                brief = data if isinstance(data,str) else ' '.join(
                    f'{k} {v:.0f}%' for k,v,_ in data)
                put(y,x,(name+' '+brief)[:width-1],4)
                continue
            put(0,x,('Gemini · Antigravity' if name=='Gemini' else name)+(' …' if name in pending else ''),4)
            if isinstance(data,str):
                put(1,x,data[:width-1],2)
                continue
            for j,(label,pct,reset) in enumerate(data):
                if j+1 >= h:
                    break
                bar = ''
                if width >= 28:
                    n = min(6,max(0,round(pct*6/100)))
                    bar = '█'*n+'░'*(6-n)+' '
                line = f'{label:<5}{pct:3.0f}% '+bar+remaining(reset)
                put(j+1,x,line[:width-1],3 if pct>=80 else 2 if pct>=50 else 1)
        screen.refresh()
        key = screen.getch()
        if key in (27,ord('q')):
            return
        if key == ord('r') and not pending:
            deadline = 0


if __name__ == '__main__':
    if '--once' in sys.argv:
        with ThreadPoolExecutor(3) as pool:
            for name, data in zip(NAMES,pool.map(fetch,NAMES)):
                print(name,data)
    else:
        curses.wrapper(dashboard)
