# Herdr AI Quota

Track Claude, Claude Fable, Codex and Gemini usage in one compact [Herdr TUI](https://herdr.dev/tui/) panel. The panel refreshes every two minutes. Each percentage shows **quota used**. The time beside each bar shows how long until that quota resets.

## Sample panel

```text
Claude 7d  40% ████░░░░░░ 2d 3h   Codex 5h  20% ██░░░░░░░░ 3h 10m   Gemini 5h  10% █░░░░░░░░░ 4h 12m
Fable      50% █████░░░░░ 2d 3h   Codex 7d  10% █░░░░░░░░░ 5d 01h   Gemini 7d  30% ███░░░░░░░ 1d 03h
```

## Requirements

- Herdr 0.9.5 or later and Python 3.9+ with `curses`. Tested on Linux.
- For Claude and Codex, install the [CodexBar CLI](https://github.com/steipete/CodexBar/blob/main/docs/cli.md) and sign in to each provider. Fable appears only when Claude reports a separate quota for it.
- For Gemini, install the [Antigravity CLI](https://antigravity.google/docs/cli/commands/usage/) and sign in. The panel reads the Gemini Models group from `agy usage --json`.

## Install and open

```sh
herdr plugin install savastakan/herdr-quota
herdr plugin pane open --plugin stakan.quota --entrypoint dashboard
```

You can also select **AI Quota** from Herdr’s actions. With the panel focused, press `r` to refresh or `q` or Esc to close it.

## Open a compact bottom panel

Run these commands in a Herdr terminal. Each run opens a new panel.

```sh
herdr plugin pane open --plugin stakan.quota --entrypoint dashboard --placement split --direction down --target-pane "$HERDR_PANE_ID" --no-focus
herdr pane resize --pane "$HERDR_PANE_ID" --direction down --amount 0.40
```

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
