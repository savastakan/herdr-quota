"""Fit complete token usage counts into the dashboard without clipping."""
from datetime import date

from meter import Amount, summarize


def show(value: Amount) -> str:
    for scale, unit in ((10**9, 'B'), (10**6, 'M'), (1000, 'K')):
        if value.tokens >= scale:
            return f'{value.tokens / scale:.2f}'.rstrip('0').rstrip('.') + unit
    return str(value.tokens)


def readings(values: dict) -> list:
    sources = ('local', 'nativeClaude', 'nativeCodex')
    data = [values.get(key) for key in sources]
    rows = [row for source in data[1:] if isinstance(source, list) for row in source]
    if isinstance(data[0], list):
        rows.extend((day, name, value) for day, name, value, mirrored in data[0]
                    if not (mirrored and data[1] and isinstance(data[1], list)))
    totals = summarize(rows, date.today())
    result = []
    for name in ('Claude', 'Fable', 'Codex', 'Gemini'):
        failed = not isinstance(data[0], list)
        waiting = data[0] is None
        if name != 'Gemini':
            native = data[2 if name == 'Codex' else 1]
            failed |= not isinstance(native, list)
            waiting |= native is None
        if name == 'Fable' and name not in totals:
            continue
        label = '↳Fable' if name == 'Fable' else name
        if name in totals:
            label += '*' if failed else ''
            amounts = [show(v) for v in totals[name]]
        else:
            amounts = ['…' if waiting else 'n/a'] * 2
        result.append((label, amounts))
    return result


def columns(entries: list, width: int) -> list:
    """Keep the two periods aligned; use full names only if reset dates still fit."""
    for compact in (False, True):
        lines = ['Today', 'All  ']
        for label, amounts in entries:
            if compact:
                label = ('↳F' if label.startswith('↳') else label[:2]) + ('*' if label.endswith('*') else '')
            size = max(map(len, amounts))
            for i, value in enumerate(amounts):
                lines[i] += f'  {label} {value:>{size}}'
        if len(lines[0]) + 125 <= width:
            break
    return lines if len(lines[0]) + 73 <= width else []


def pages(values: dict, width: int) -> list:
    title = 'Tok Today / All'
    parts = []
    for label, amounts in readings(values):
        if len(title + ' | ' + label + ' ' + ' / '.join(amounts)) > width:
            for period, value in zip(('Today', 'All'), amounts):
                part = f'{label} {period} {value}'
                if len(part) > width:
                    part = f'{label[:2]} {period[0]} {value}'
                parts.append(part)
        else:
            parts.append(label + ' ' + ' / '.join(amounts))
    prefix = title + ' | ' if width >= 64 else ''
    lines = []
    line = ''
    for part in parts:
        if line and len(line) + 3 + len(part) > width:
            lines.append(line[:width])
            line = ''
        if not line:
            line = prefix if len(prefix + part) <= width else ''
        else:
            line += ' | '
        line += part
    return lines + [line[:width]]
