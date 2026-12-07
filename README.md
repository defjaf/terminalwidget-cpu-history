# terminalwidget-cpu-history

A per-core CPU history graph for [TerminalWidget](https://terminalwidget.app) on macOS, styled after the Activity Monitor dock icon's **Show CPU History** view.

![Example render: 20 cores in a 7×3 grid](docs/screenshot.png)

Each core gets its own panel on a black background. Time runs left to right, with the newest sample at the right edge:

- **red** is system (kernel) time, drawn at the bottom
- **green** is user and nice time, stacked on top

With `--combined` it draws a single panel for the whole machine, like the dock icon itself. That panel shows total CPU: time summed over all cores, so the top of the panel means every core is fully busy. For the closest match to the dock icon, use a small square widget with wider bars and no border:

```bash
./install.sh --combined --size small --bar 6 --frame 000000
```

![Single-panel render: about a minute of total CPU history](docs/screenshot-combined.png)

## How it works

TerminalWidget has no plugin format. You place a widget, give it a *target name*, and send it content with the `terminal-widget` command-line tool. Its built-in charts can't draw one stacked panel per core, so `cpu_history.py` draws the picture itself and sends it as an image:

1. Once a second it reads each core's cumulative user, system, idle and nice time from the Mach call `host_processor_info`, and keeps a rolling history.
2. Every few seconds it draws a PNG at 2× the widget's point size and sends it with
   `terminal-widget --target cpu --image - --fullsize --background`.

It runs on the Python that ships with macOS (`/usr/bin/python3`) and needs no packages and no `sudo`. The PNG is written with `zlib` and `struct` from the standard library, and a frame takes about 15 ms to draw.

## Requirements

- macOS with [TerminalWidget](https://terminalwidget.app) installed in `/Applications`
- The `terminal-widget` command, for example:
  ```bash
  ln -sf /Applications/TerminalWidget.app/Contents/MacOS/TerminalWidget ~/.local/bin/terminal-widget
  ```
  The script looks for it in `~/.local/bin`, `~/bin`, `/opt/homebrew/bin` and `/usr/local/bin`, then inside the app bundle, then on `PATH`.

## Setup

1. Add a TerminalWidget widget to the desktop or Notification Centre (medium by default).
2. Open the TerminalWidget menu bar app, choose **Edit Widget**, and set **Target name** to `cpu`.
3. Install the background job:
   ```bash
   ./install.sh                              # defaults: target "cpu", medium widget
   ./install.sh --size large --perf-first    # any cpu_history.py options are passed through
   ```

`install.sh` copies the script to `~/Library/Application Support/TerminalWidget-CPUHistory/` and installs the launchd agent `io.github.defjaf.cpuhistory`. The agent starts at login and restarts if it stops. Errors go to `/tmp/io.github.defjaf.cpuhistory.err`.

To change options, run `./install.sh` again with the new options. To remove it:

```bash
./install.sh --uninstall
```

## Options

| Option | Default | Meaning |
|---|---|---|
| `--target NAME` | `cpu` | TerminalWidget target name |
| `--size small\|medium\|large\|xlarge` | `medium` | Widget size to draw for |
| `--scale N` | `2` | Pixels per point |
| `--sample SECS` | `1` | Seconds between CPU samples |
| `--push SECS` | `5` | Seconds between widget updates |
| `--combined` | off | One panel showing total CPU across all cores, like the dock icon |
| `--cols N`, `--rows N` | auto | Grid layout of core panels |
| `--bar PX` | `--scale` | Pixel width of one sample |
| `--gap PX` | `--scale` | Gap between panels |
| `--perf-first` | off | On Apple silicon, show performance cores before efficiency cores |
| `--bg`, `--frame` | `000000`, `3a3a3a` | Background and panel-border colours (set `--frame` equal to `--bg` to hide borders) |
| `--system-color`, `--user-color` | `ff2a1f`, `2ee62e` | Bar colours |
| `--system-alpha A` | `0.85` | Opacity of the system bars (0–1); see below |
| `--divider PX` | `0` | Transparent gap between the system and user parts of each bar; see below |
| `--opaque` | off | Paint the background into the image (the widget goes blank in the background; see below) |
| `--open-app BUNDLE_ID` | `com.apple.ActivityMonitor` | App to open when the widget is clicked; `""` for no click action |
| `--version` | | Print the version and exit |
| `--once` | | Sample briefly, draw one frame, exit |
| `-o FILE` | | Write the PNG to a file instead of sending it |

To try a frame without the widget:

```bash
/usr/bin/python3 cpu_history.py --once -o /tmp/cpu.png && open /tmp/cpu.png
```

## Limitations

- **It isn't real-time.** macOS limits how often widgets can redraw, so the widget updates every few seconds at best, not every second like the dock icon. Setting `--push` lower than 5 may not make it update any faster.
- **In the background, the widget is single-colour.** When another app is in front, macOS draws desktop widgets in a faded, single-colour style where only each pixel's opacity counts. So the image has a transparent background (an opaque one turns the whole widget into a blank light square), and the system bars are partly transparent (85% opaque) so they stay a little distinct from the user bars. That also makes the red slightly darker in full colour. Lower `--system-alpha` gives more contrast in the background but a browner red; `--system-alpha 1` gives the bright red, but red and green then look the same in the background. `--divider 4` instead leaves a thin gap where the two meet.
- **The core order is the kernel's.** On Apple silicon the efficiency cores usually come first; `--perf-first` moves them to the end.
- Widget pixel sizes are approximate. If the image looks cropped or letterboxed, adjust `--size`, `--cols` and `--rows`.

## Disclaimer

This is an independent project. It is not affiliated with or endorsed by TerminalWidget or Apple. "Activity Monitor" is a trademark of Apple Inc.

## License

[MIT](LICENSE)
