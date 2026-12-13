# Herdr AI Quota

A two-line bottom panel for [Herdr](https://herdr.dev/tui/). Your terminal keeps keyboard focus. Herdr reserves at least 10% of the split, including borders. With only one usable line, the two views alternate every five seconds.

```text
Claude 7d:40%/2d3h Fable:50%/2d3h | Codex 5h:20%/3h10m | Gemini 5h:10%/4h12m
TRUBA H200:9/35 H100:0/24 V100:0/16 P100:0/24 | CPU 4% | RAM 10% | 1 idle | Jobs 0
```

Cyan highlights labels. Usage is green below 70%, yellow from 70% and red from 90%. GPU server counts are green when at least one is idle and red when none are idle. Yellow marks pending or blocked work and unavailable counts.

The first line shows quota used and time until reset. Narrow panels drop timers first. The second shows host usage, agent states, Slurm jobs, workspace/tab/pane counts, directory, host, time and load as space permits. Disk usage refers to the home filesystem. CPU and RAM require Linux. Quotas refresh every 120 seconds, Slurm every 60 seconds and other metrics every 15 seconds.

On TRUBA login hosts, the second line starts with fully idle GPU servers divided by all reported servers of each model. Mixed, reserved and unavailable nodes count only toward totals. A question mark means missing data. Every minute the panel runs sinfo locally and via noninteractive SSH to cuda-ui or arf-ui3 with strict host verification. Jobs counts your local Slurm jobs. CPU, RAM and disk describe the login host.

## Requirements

- Herdr 0.9.5 or later and Python 3.9+ with `curses`. Tested on Linux.
- For Claude and Codex, install the [CodexBar CLI](https://github.com/steipete/CodexBar/blob/main/docs/cli.md) and sign in to each provider. Fable appears only when Claude reports a separate quota for it.
- For Gemini, install the [Antigravity CLI](https://antigravity.google/docs/cli/commands/usage/) and sign in. The panel reads the Gemini Models group from `agy usage --json`.

## Install and open

```sh
herdr plugin install savastakan/herdr-quota
herdr plugin action invoke show --plugin stakan.quota
```

You can also select **AI Quota** from Herdr’s actions. Running the action again leaves the existing panel in place. Focus the panel to refresh with `r` or close with `q` or Esc.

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
