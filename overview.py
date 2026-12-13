import json
import os
import shutil
import socket
import subprocess
import sys
import time
from collections import Counter
from pathlib import Path


def run(*args, timeout=2):
    try:
        return subprocess.check_output(args, stderr=subprocess.DEVNULL,
                                       timeout=timeout).decode(errors="replace").strip()
    except (OSError, subprocess.SubprocessError):
        return None


def listing(kind, *options):
    if os.getenv("HERDR_ENV") != "1":
        return None
    raw = run(os.getenv("HERDR_BIN_PATH") or "herdr", kind, "list", *options)
    return json.loads(raw or "{}").get("result", {}).get(kind + "s")


def cpu():
    ticks = list(map(int, Path("/proc/stat").read_text().splitlines()[0].split()[1:9]))
    return sum(ticks), sum(ticks[3:5])


def meter(used, total):
    ratio = used / max(total, 1)
    return f"{ratio:.0%}"


def project():
    wid = os.getenv("HERDR_WORKSPACE_ID")
    panes = listing("pane", "--workspace", wid) if wid else []
    pane = next((p for p in panes or [] if p.get("focused") and
                 p["pane_id"] != os.getenv("HERDR_PANE_ID")), {})
    path = pane.get("foreground_cwd") or pane.get("cwd") or os.getenv("OZET_DIR")
    return path or "—"


def jobs():
    if not shutil.which("squeue"):
        return "—"
    raw = run("squeue", "--me", "-h", "-o", "%T")
    if raw is None:
        return "n/a"
    names = {"RUNNING": "running", "PENDING": "pending", "COMPLETING": "finishing"}
    return "   ".join(f"{n} {names.get(k,k)}" for k,n in Counter(raw.split()).items()) or "0"


def snapshot():
    linux = sys.platform.startswith("linux")
    if linux:
        start, idle = cpu()
    ws = listing("workspace")
    agents = listing("agent")
    path = project()
    queue = "…"
    if linux:
        time.sleep(.2)
        end, rest = cpu()
        mem = {k: int(v.split()[0]) for k,v in
               (line.split(":") for line in Path("/proc/meminfo").read_text().splitlines())}
        total = mem["MemTotal"]
        used = total - mem["MemAvailable"]
    disk = shutil.disk_usage(Path.home())
    states = Counter(a.get("agent_status") for a in agents or [])
    summary = ", ".join(f"{states[k]} {k}" for k in
                        ("blocked", "working", "done", "idle", "unknown") if states[k])
    session = "—" if ws is None else (
        f"{len(ws)}W {sum(w['tab_count'] for w in ws)}T {sum(w['pane_count'] for w in ws)}P")
    rows = []
    if linux:
        rows += [("CPU", meter(end-start-rest+idle, end-start)),
                 ("RAM", meter(used, total))]
    return rows + [
        ("Disk", meter(disk.used, disk.total)),
        ("", "—" if agents is None else summary or "0"),
        ("Jobs", queue), ("", session),
        ("", Path(path).name or "/"), ("", socket.gethostname().split(".")[0]),
        ("", time.strftime("%H:%M")), ("Load", f"{os.getloadavg()[0]:.1f}"),
    ]


def truba_host():
    host = socket.gethostname().split('.')[0]
    return host == 'cuda-ui' or host.startswith('arf-ui')


def idle_nodes(raw):
    """Count physical nodes once, even when also listed in debug."""
    nodes = {}
    for line in (raw or '').splitlines():
        fields = line.split('|')
        if len(fields) != 4:
            continue
        node, state, gres, features = fields
        if 'gpu:' not in gres:
            continue
        tags = features.upper().split(',') + gres.upper().split(':')
        model = next((m for m in ('H200', 'H100', 'A100', 'V100', 'P100') if m in tags), None)
        if not model:
            model = next((m for prefix, m in [('akya', 'V100'), ('barbun', 'P100'),
                                               ('palamut', 'A100')] if node.startswith(prefix)), None)
        if model:
            nodes.setdefault(model, {})[node] = state.lower() == 'idle'
    return {m: f'{sum(states.values())}/{len(states)}' for m, states in nodes.items()}


def cluster_nodes(cluster):
    local = 'cuda' if socket.gethostname().startswith('cuda-ui') else 'arf'
    cmd = ['sinfo', '-N', '-h', '-o', '%N|%T|%G|%f']
    if cluster != local:
        host = 'cuda-ui' if cluster == 'cuda' else 'arf-ui3'
        cmd = ['ssh', '-n', '-o', 'BatchMode=yes', '-o', 'StrictHostKeyChecking=yes',
               '-o', 'ConnectTimeout=8', host, "sinfo -N -h -o '%N|%T|%G|%f'"]
    return idle_nodes(run(*cmd, timeout=18))
