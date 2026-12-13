# Herdr AI Quota

[Herdr TUI](https://herdr.dev/tui/) içinde Claude, Claude Fable, Codex ve Gemini kullanımını tek panelde izleyin. Panel 120 saniyede bir yenilenir. Yüzdeler **kullanılan kotayı**, süreler sıfırlanmaya kalan zamanı gösterir.

Örnek görünüm

```text
Claude 7d  40% ████░░░░░░ 2d 3h   Codex 5h  20% ██░░░░░░░░ 3h 10m   Gemini 5h  10% █░░░░░░░░░ 4h 12m
Fable      50% █████░░░░░ 2d 3h   Codex 7d  10% █░░░░░░░░░ 5d 01h   Gemini 7d  30% ███░░░░░░░ 1d 03h
```

## Gereksinimler

- Herdr 0.9.5 veya üzeri ve Python 3.9+ (`curses` dahil). Linux üzerinde test edildi.
- Claude ve Codex için [CodexBar CLI](https://github.com/steipete/CodexBar/blob/main/docs/cli.md) ve ilgili hesaplarda açık oturum. Fable yalnızca sağlayıcı ayrı kota bildirdiğinde görünür.
- Gemini için [Antigravity CLI](https://antigravity.google/docs/cli/commands/usage/) ve aktif oturum. Panel `agy usage --json` çıktısındaki Gemini Models grubunu kullanır.

## Kurulum

```sh
herdr plugin install savastakan/herdr-quota
herdr plugin pane open --plugin stakan.quota --entrypoint dashboard
```

Herdr içinden **AI Quota** eylemini de seçebilirsiniz. Panelde `r` verileri yeniler. `q` veya Esc paneli kapatır.

## Küçük alt panel

Herdr içindeki bir terminalde çalıştırın. Her çalıştırma yeni bir panel açar.

```sh
herdr plugin pane open --plugin stakan.quota --entrypoint dashboard --placement split --direction down --target-pane "$HERDR_PANE_ID" --no-focus
herdr pane resize --pane "$HERDR_PANE_ID" --direction down --amount 0.40
```

## Yerel geliştirme

GitHub üzerinden kurulum yerine depoyu klonlayıp yerel eklenti olarak bağlayabilirsiniz.

```sh
git clone https://github.com/savastakan/herdr-quota.git
cd herdr-quota
python3 -m unittest -v
herdr plugin link "$PWD"
./ai-quota --panel
```

`python3 quota.py --once` canlı verileri bir kez sorgular. Eklenti hesap oturumlarını ilgili CLI araçlarına bırakır ve kota verilerini diske kaydetmez.

GitHub kurulumunu kaldırmak için `herdr plugin uninstall stakan.quota`, yerel bağlantıyı kaldırmak için `herdr plugin unlink stakan.quota` kullanın.
