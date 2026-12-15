"""Read only accounting fields from local Antigravity CLI conversation databases."""
import sqlite3
from contextlib import closing
from datetime import datetime
from pathlib import Path


def fields(data: bytes) -> dict:
    """Decode scalar and length-delimited protobuf fields, never nested content."""
    pos = 0

    def number() -> int:
        nonlocal pos
        result = 0
        for shift in range(0, 70, 7):
            byte = data[pos]
            pos += 1
            result |= (byte & 127) << shift
            if byte < 128:
                return result
        raise ValueError("Invalid varint")

    result: dict[int, object] = {}
    while pos < len(data):
        tag, wire = divmod(number(), 8)
        if wire == 0:
            result[tag] = number()
        elif wire in (1, 2, 5):
            size = number() if wire == 2 else (8 if wire == 1 else 4)
            if pos + size > len(data):
                raise ValueError("Incomplete field")
            result[tag] = data[pos:pos + size]
            pos += size
        else:
            raise ValueError("Unsupported wire type")
    return result


def conversation(path: Path) -> tuple:
    # Model IDs vary by CLI release. Resolve them from the same conversation.
    with closing(sqlite3.connect(path.as_uri() + '?mode=ro', uri=True, timeout=.2)) as db:
        row = db.execute('SELECT data FROM gen_metadata ORDER BY idx DESC LIMIT 1').fetchone()
        if not row:
            return {}, []
        generation = fields(fields(row[0])[1])
        models = {generation[3]: generation[19].decode()} if 19 in generation else {}
        events = []
        for raw, in db.execute('SELECT metadata FROM steps WHERE metadata IS NOT NULL'):
            step = fields(raw)
            if 9 not in step:
                continue
            usage = fields(step[9])
            day = datetime.fromtimestamp(fields(step[1])[1]).date()
            # Output already includes thinking. Cache reads are separate from fresh input.
            counts = tuple(usage.get(k, 0) for k in (2, 3, 5))
            events.append((day, usage[1], counts, usage.get(7)))
        return models, events
