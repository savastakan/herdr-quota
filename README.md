# Herdr AI Quota

See AI quota usage, reset times and idle TRUBA GPU servers in two lines at the bottom of [Herdr](https://herdr.dev/tui/). Your terminal keeps keyboard focus.

![Example Herdr terminal with Claude, Fable, Codex and Gemini usage above TRUBA server availability and host metrics](docs/panel.png)

*Illustration with sample values. The TRUBA section appears on supported ARF and CUDA login hosts.*

[Quick start](#quick-start) · [Open at startup](#open-at-startup) · [Reading the panel](#reading-the-panel) · [TRUBA](#truba) · [Local development](#local-development)

## Quick start

Use Herdr 0.9.5 or later and Python 3.9+ with `curses`. Tested on Linux.

Run these commands inside Herdr.

```sh
herdr plugin install savastakan/herdr-quota
herdr plugin action invoke show --plugin stakan.quota
```

You can also select **AI Quota** from Herdr’s actions. Running the action again in the same tab keeps the existing panel open.

| To see | Set up |
| --- | --- |
| Claude and Codex | Install the [CodexBar CLI](https://github.com/steipete/CodexBar/blob/main/docs/cli.md) and sign in to the providers you use. Fable appears when Claude reports a separate quota. |
| Gemini | Install the [Antigravity CLI](https://antigravity.google/docs/cli/commands/usage/), sign in and check that `agy usage --json` returns the Gemini Models group. |

Focus the panel to press <kbd>r</kbd> for a refresh or <kbd>q</kbd> / <kbd>Esc</kbd> to close it.

## Open at startup

From version 1.5.0 the panel opens by itself every time the Herdr server starts. There is nothing to configure.

Already installed? Run `herdr plugin update stakan.quota`. The change takes effect the next time the server starts.

How it works:

1. `herdr-plugin.toml` declares a startup hook that runs the same launcher as the **AI Quota** action.

   ```toml
   [[startup]]
   command = ["python3", "ai-quota"]
   ```

2. Herdr runs startup hooks once, after it has restored the session and its API is ready. The launcher receives `HERDR_PLUGIN_EVENT=startup` and the active workspace in `HERDR_WORKSPACE_ID`, `HERDR_TAB_ID` and `HERDR_PANE_ID`.
3. `ai-quota` opens the panel as a split below the focused pane of the active tab, without taking keyboard focus. If the restored session already has the panel in that tab, it leaves it alone. If Herdr starts with no workspace, it exits quietly.

Things to know:

- The Herdr server keeps running in the background. Closing and reopening the Herdr window does not restart it, so the panel simply stays where it was. The hook runs when the server itself starts, for example after a reboot or `herdr server stop`.
- Only the active workspace gets the panel. Use the **AI Quota** action in other workspaces and tabs.
- Check a run with `herdr plugin log list --plugin stakan.quota`.
- Close the panel with <kbd>q</kbd>. `herdr plugin disable stakan.quota` turns off the whole plugin, including the startup hook.

## Reading the panel

![Codex 5h at 75 percent resets in 2 hours 16 minutes. Nine of 35 H200 servers and zero of 24 H100 servers are idle.](docs/guide.png)

**Top row** · Each percentage shows quota **used**. The time after the slash is the countdown to reset. Narrow terminals hide timers first.

**Bottom row** · Fields appear as space permits. With only one usable line, the two rows alternate every five seconds. Herdr reserves at least 10% of the split, including borders.

| Example | Meaning | Refresh |
| --- | --- | --- |
| `Codex 5h:75%/2h16m` | 75% of the five-hour quota used, 2 hours and 16 minutes until reset | 120 s |
| `TRUBA H200:9/35` | 9 fully idle H200 servers out of 35 reported | 60 s |
| `Jobs 2 running` | Two of your jobs are running on the local Slurm cluster | 60 s |
| `CPU 4% · RAM 10% · Disk 49%` | Host CPU and RAM usage on Linux, plus home filesystem usage | 15 s |
| `1 working` | One Herdr agent is working | 15 s |

Cyan marks labels. The remaining colors depend on the field.

| Color | Quota and resource usage | GPU servers |
| --- | --- | --- |
| 🟢 Green | Below 70% | At least one fully idle server |
| 🟡 Yellow | 70–89% | Missing data (`?`) |
| 🔴 Red | 90% or more | No fully idle servers |

## TRUBA

The panel counts **servers**, not individual GPU cards. A server listed in multiple partitions counts once. Mixed, reserved and unavailable servers contribute only to the total. An idle server may still be subject to scheduling restrictions.

On TRUBA login hosts, the plugin runs `sinfo` locally and queries the other cluster over noninteractive SSH every minute. It connects to `cuda-ui` from ARF or `arf-ui3` from CUDA with strict host key checking. If a count shows `?`, check that the remote host is reachable and trusted. `Jobs` uses `squeue --me` on the local cluster only.

## Local development

To work from a local checkout, clone the repository and link the plugin in Herdr.

```sh
git clone https://github.com/savastakan/herdr-quota.git
cd herdr-quota
python3 -m unittest -v
herdr plugin link "$PWD"
./ai-quota --panel
```

Run `python3 quota.py --once` to check live usage once. The plugin relies on the provider CLIs for authentication and does not save quota data to disk.

## Uninstall

For a GitHub installation, run `herdr plugin uninstall stakan.quota`. For a local checkout, run `herdr plugin unlink stakan.quota`.
