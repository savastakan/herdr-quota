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

Focus the panel to press <kbd>r</kbd> for a refresh, <kbd>t</kbd> to step through views on a narrow terminal, or <kbd>q</kbd> / <kbd>Esc</kbd> to close it.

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
3. `ai-quota` opens the panel as a split below the focused pane of the active tab, without taking keyboard focus. If the panel is already running in that tab, it leaves it alone; if the restored panel holds only a shell, it replaces it. If Herdr starts with no workspace, it exits quietly.

Things to know:

- The Herdr server keeps running in the background. Closing and reopening the Herdr window does not restart it, so the panel simply stays where it was. The hook runs when the server itself starts, for example after a reboot or `herdr server stop`.
- Only the active workspace gets the panel. Use the **AI Quota** action in other workspaces and tabs.
- Check a run with `herdr plugin log list --plugin stakan.quota`.
- Close the panel with <kbd>q</kbd>. `herdr plugin disable stakan.quota` turns off the whole plugin, including the startup hook.

## Reading the panel

![Codex 5h at 75 percent resets in 2 hours 16 minutes. Nine of 35 H200 servers and zero of 24 H100 servers are idle.](docs/guide.png)

**Top row** · Each percentage shows quota **used**. After the slash comes the reset in local time: a clock time if it is less than 24 hours away (`16:45`), otherwise a date and time (`21Dec 15:00`). Wide terminals put the countdown in front, as in `7d:36%/5d16h(21Dec 15:00)`. When space is short, `Fable` without a time resets together with `7d`, then provider names shrink to Cl, Co and Ge. Narrow terminals hide resets.

`5h:n/a` means Claude did not report a five-hour window, not zero usage;
`Fable:n/a` means per-model breakdown was temporarily unavailable (for example
due to rate limiting) with no recent reading cached.
`OmO` marks a more complete snapshot from the default OmO Anthropic account
(less than ten minutes old); it replaces the whole Claude reading, never
mixing accounts. A `*` marks an earlier reading or missing window retained
during a temporary fetch error or partial response (up to ten minutes for
session windows and one hour for weekly windows, or until reset). `Verify: agy usage` means
Google requires account verification: run `agy usage` in your terminal,
follow the browser instructions and press `r` in the panel.

**Right column** · `Today  Codex 2.1M $1.50` above `All  Codex 8M $6.20`
means 2.1 million tokens today (local calendar day), 8 million across available
local history including today. Dollars are **estimated API equivalents**, not
subscription charges, account balances or invoices. K/M/B are decimal units.
`↳Fable` is already included in Claude. Counts include reported cache tokens.
`$?` means pricing is incomplete, `n/a` means no reading, and `*` on a usage
label marks a pending or unavailable source. Missing or incompatible local
records are skipped. These figures are not account-wide quota counters.

The panel groups requests by model family, including calls via other providers
such as Copilot. It reads native Claude and Codex history via CodexBar
(`cost --period all --provider-native-only`, tested with 0.87.0) every 120 s.
Every 30 s it checks Pi and OmO session logs (deduplicating copied messages)
and Antigravity CLI conversation databases (tested with 1.5.30). The latter
use an internal format that may change; estimates use matching per-million
model prices from the local OmO `models-store.json` when available.
No prompts or responses are sent to a model for this calculation.

**Bottom left** · Host status stays below quota. On smaller screens the right
column uses Cl, ↳F, Co and Ge. When both columns cannot fit, press `t` to
step through the usage pages and back to status. Nothing rotates automatically.
Stock Herdr reserves at least 10% of the split, including borders. See the [optional compact layout](#optional-compact-layout) to remove the extra space.

| Example | Meaning | Refresh |
| --- | --- | --- |
| `Codex 5h:75%/16:45 7d:82%/20Dec 11:03` | 75% of the five-hour quota used, resets at 16:45; 82% of the weekly quota used, resets on 20 December at 11:03 | 120 s |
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

Run `python3 quota.py --once` to check live usage once. The plugin relies on the provider CLIs for authentication and shares only recent quota percentages and reset times between open panels (including across login hosts sharing `$HOME`) via `~/.cache/herdr-quota`.

## Optional compact layout

The [Herdr 0.9.5 patch](docs/herdr-0.9.5-compact.patch) gives AI Quota
two content rows and two border rows when the panel opens. In a 50-row
workspace this leaves 46 rows for the main terminal instead of 45. It
only changes downward resize requests for `stakan.quota`'s `dashboard`.
Installing the plugin alone does not modify Herdr.

From the root of this plugin checkout, set `HERDR_SRC` to a clean Herdr
`v0.9.5` source checkout with its Rust and Zig build prerequisites installed:

```sh
HERDR_SRC=/path/to/herdr
PATCH="$PWD/docs/herdr-0.9.5-compact.patch"
(
  set -e
  cd "$HERDR_SRC"
  git apply --check "$PATCH"
  git apply "$PATCH"
  cargo test --locked --bin herdr -- quota_panel_fits_two_content_rows
  cargo build --locked --release --bin herdr
)
```

Use the resulting `target/release/herdr` (or `$CARGO_TARGET_DIR/release/herdr`)
to start a **new server session**, then open AI Quota. An already running
server keeps its old layout. The split stores a ratio, so reopen the panel
after a large terminal resize to fit it again. To revert the source change,
run `git -C "$HERDR_SRC" apply -R "$PATCH"` and use the original Herdr binary.

## Uninstall

For a GitHub installation, run `herdr plugin uninstall stakan.quota`. For a local checkout, run `herdr plugin unlink stakan.quota`.
