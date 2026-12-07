#!/usr/bin/env python3
"""
cpu_history.py — an Activity Monitor "Show CPU History" dock-icon look-alike
for TerminalWidget (https://terminalwidget.app).

Samples per-core CPU load via Mach `host_processor_info` (no sudo, no deps),
keeps a rolling history in memory, renders a PNG (pure stdlib: zlib + struct)
and pushes it to a TerminalWidget target:

    terminal-widget --target cpu --image - --fullsize --background

Each core gets its own little panel (or, with --combined, one panel for the
whole machine); time runs left→right (newest at the
right edge), red = system time (bottom), green = user+nice time (stacked on top),
black background — just like the dock icon.

Usage:
    cpu_history.py                       # run forever (for launchd)
    cpu_history.py --once -o out.png     # render one frame to a file (testing)
    cpu_history.py --help
"""
import argparse
import ctypes
import ctypes.util
import os
import struct
import subprocess
import sys
import time
import zlib
from collections import deque

__version__ = "1.0.0"

# --------------------------------------------------------------------------
# Per-core CPU ticks via Mach
# --------------------------------------------------------------------------
_libc = ctypes.CDLL(ctypes.util.find_library("c"))
_libc.mach_host_self.restype = ctypes.c_uint
_libc.host_processor_info.argtypes = [
    ctypes.c_uint, ctypes.c_int,
    ctypes.POINTER(ctypes.c_uint),
    ctypes.POINTER(ctypes.POINTER(ctypes.c_uint)),
    ctypes.POINTER(ctypes.c_uint),
]
_libc.host_processor_info.restype = ctypes.c_int
_libc.vm_deallocate.argtypes = [ctypes.c_uint, ctypes.c_size_t, ctypes.c_size_t]
_libc.vm_deallocate.restype = ctypes.c_int
_TASK_SELF = ctypes.c_uint.in_dll(_libc, "mach_task_self_").value
_HOST = _libc.mach_host_self()

PROCESSOR_CPU_LOAD_INFO = 2
CPU_STATE_USER, CPU_STATE_SYSTEM, CPU_STATE_IDLE, CPU_STATE_NICE = range(4)


def cpu_ticks():
    """Return list of (user, system, idle, nice) cumulative ticks per core."""
    ncpu = ctypes.c_uint()
    info = ctypes.POINTER(ctypes.c_uint)()
    count = ctypes.c_uint()
    kr = _libc.host_processor_info(_HOST, PROCESSOR_CPU_LOAD_INFO,
                                   ctypes.byref(ncpu), ctypes.byref(info),
                                   ctypes.byref(count))
    if kr != 0:
        raise OSError("host_processor_info failed: kern_return %d" % kr)
    try:
        return [tuple(info[i * 4 + s] for s in range(4)) for i in range(ncpu.value)]
    finally:
        addr = ctypes.cast(info, ctypes.c_void_p).value
        _libc.vm_deallocate(_TASK_SELF, addr, count.value * ctypes.sizeof(ctypes.c_uint))


def _fractions(d):
    total = sum(d)
    if total == 0:
        return (0.0, 0.0)
    return (d[CPU_STATE_SYSTEM] / total,
            (d[CPU_STATE_USER] + d[CPU_STATE_NICE]) / total)


def core_loads(prev, cur, combined=False):
    """(system_frac, user_frac) per core between two tick snapshots.

    With combined=True, return a single-element list with the load of the
    whole machine: ticks summed over all cores, so 100% = every core busy.
    """
    deltas = [[(c[i] - p[i]) & 0xFFFFFFFF for i in range(4)]  # handle wrap
              for p, c in zip(prev, cur)]
    if combined:
        return [_fractions([sum(d[i] for d in deltas) for i in range(4)])]
    return [_fractions(d) for d in deltas]


# --------------------------------------------------------------------------
# Tiny PNG writer
# --------------------------------------------------------------------------
def png_bytes(width, height, rows):
    """rows: iterable of `height` bytes objects, each width*4 RGBA bytes."""
    raw = b"".join(b"\x00" + r for r in rows)

    def chunk(tag, data):
        c = struct.pack(">I", len(data)) + tag + data
        return c + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    return (b"\x89PNG\r\n\x1a\n"
            + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw, 6))
            + chunk(b"IEND", b""))


def hex_rgba(s, alpha=255):
    s = s.lstrip("#")
    return bytes([int(s[i:i + 2], 16) for i in (0, 2, 4)] + [alpha])


# --------------------------------------------------------------------------
# Layout + rendering
# --------------------------------------------------------------------------
def auto_grid(n, width, height, target_aspect=1.0):
    """Pick (cols, rows) so panels are roughly `target_aspect` (w/h)."""
    import math
    best = None
    for rows in range(1, n + 1):
        cols = -(-n // rows)
        empty = cols * rows - n
        aspect = (width / cols) / (height / rows)
        score = abs(math.log(aspect / target_aspect)) + 0.15 * empty
        if best is None or score < best[0]:
            best = (score, cols, rows)
    return best[1], best[2]


class Renderer:
    def __init__(self, ncpu, width, height, cols, rows, gap, bar_px,
                 bg, frame, sys_col, usr_col, order, transparent=True,
                 system_alpha=1.0, divider=0):
        self.w, self.h = width, height
        self.ncpu = ncpu
        if not cols or not rows:
            cols, rows = auto_grid(ncpu, width, height)
        self.cols, self.rows = cols, rows
        self.gap, self.bar = gap, bar_px
        # The background is fully transparent by default: when a desktop widget
        # is in the background, macOS draws it monochrome and turns every
        # opaque pixel into a flat light fill, so an opaque black background
        # makes the whole widget a blank light square. (The widget's own
        # background, set with --bg, still shows black in full colour.)
        self.bg = hex_rgba(bg, 0 if transparent else 255)
        self.frame = hex_rgba(frame)
        self.draw_frame = frame.lstrip("#").lower() != bg.lstrip("#").lower()
        # In the background (monochrome) style only opacity survives, so a
        # partly transparent system bar is how red and green stay distinct.
        self.sys_c = hex_rgba(sys_col, int(round(255 * system_alpha)))
        self.usr_c = hex_rgba(usr_col)
        self.divider = divider  # transparent rows between system and user bars
        self.order = order  # list of core indices in display order
        # panel rectangles (x0, y0, w, h) in pixels; inner area excludes 1px frame
        self.panels = []
        pw = (width - gap * (cols + 1)) / cols
        ph = (height - gap * (rows + 1)) / rows
        for k in range(ncpu):
            r, c = divmod(k, cols)
            x0 = int(round(gap + c * (pw + gap)))
            y0 = int(round(gap + r * (ph + gap)))
            x1 = int(round(gap + c * (pw + gap) + pw))
            y1 = int(round(gap + r * (ph + gap) + ph))
            self.panels.append((x0, y0, x1 - x0, y1 - y0))
        self.max_samples = max(1, max((p[2] - 2) // bar_px for p in self.panels))

    def render(self, history):
        """history: deque of per-core [(sys, usr), ...] samples, oldest first."""
        W, H = self.w, self.h
        bg, fr = self.bg, self.frame
        # framebuffer as list of row bytearrays
        fb = [bytearray(bg * W) for _ in range(H)]
        samples = list(history)
        for slot, core in enumerate(self.order):
            x0, y0, pw, ph = self.panels[slot]
            # 1px frame
            if self.draw_frame:
                fb[y0][x0 * 4:(x0 + pw) * 4] = fr * pw
                fb[y0 + ph - 1][x0 * 4:(x0 + pw) * 4] = fr * pw
                for y in range(y0, y0 + ph):
                    fb[y][x0 * 4:x0 * 4 + 4] = fr
                    fb[y][(x0 + pw - 1) * 4:(x0 + pw) * 4] = fr
            ix0, iy0, iw, ih = x0 + 1, y0 + 1, pw - 2, ph - 2
            n = min(len(samples), iw // self.bar)
            # newest sample at the right edge
            for j in range(n):
                s, u = samples[len(samples) - 1 - j][core]
                hs = int(round(s * ih))
                hu = int(round(min(1.0, s + u) * ih)) - hs
                if hs + hu == 0:
                    continue
                xr = ix0 + iw - (j + 1) * self.bar
                seg_s = self.sys_c * self.bar
                seg_u = self.usr_c * self.bar
                a, b = xr * 4, (xr + self.bar) * 4
                ybot = iy0 + ih  # exclusive
                # leave a transparent divider at the top of the system bar when
                # a user bar sits on it (only if some red is left below it)
                top_s = ybot - hs
                if hu and hs > self.divider:
                    top_s += self.divider
                for y in range(top_s, ybot):
                    fb[y][a:b] = seg_s
                for y in range(ybot - hs - hu, ybot - hs):
                    fb[y][a:b] = seg_u
        return png_bytes(W, H, (bytes(r) for r in fb))


# --------------------------------------------------------------------------
# Main loop
# --------------------------------------------------------------------------
WIDGET_SIZES = {  # approx. point sizes of macOS widgets; rendered at 2x
    "small": (170, 170),
    "medium": (364, 170),
    "large": (364, 382),
    "xlarge": (764, 382),
}


def find_cli():
    for p in (os.path.expanduser("~/.local/bin/terminal-widget"),
              os.path.expanduser("~/bin/terminal-widget"),
              "/opt/homebrew/bin/terminal-widget",
              "/usr/local/bin/terminal-widget",
              "/Applications/TerminalWidget.app/Contents/MacOS/TerminalWidget"):
        if os.path.exists(p):
            return p
    return "terminal-widget"


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--version", action="version", version="%(prog)s " + __version__)
    ap.add_argument("--target", default="cpu", help="TerminalWidget target name (default: cpu)")
    ap.add_argument("--size", choices=sorted(WIDGET_SIZES), default="medium")
    ap.add_argument("--scale", type=int, default=2, help="pixels per point (default 2)")
    ap.add_argument("--sample", type=float, default=1.0, help="seconds between samples (default 1)")
    ap.add_argument("--push", type=float, default=5.0,
                    help="seconds between widget pushes (default 5; WidgetKit may throttle faster)")
    ap.add_argument("--cols", type=int, default=0, help="panel columns (default: auto)")
    ap.add_argument("--rows", type=int, default=0, help="panel rows (default: auto)")
    ap.add_argument("--bar", type=int, default=0,
                    help="pixel width of one sample (default: --scale)")
    ap.add_argument("--gap", type=int, default=0, help="pixel gap between panels (default: --scale)")
    ap.add_argument("--combined", action="store_true",
                    help="one panel showing total CPU across all cores "
                         "(like the Activity Monitor dock icon)")
    ap.add_argument("--perf-first", action="store_true",
                    help="show performance cores before efficiency cores (Apple silicon)")
    ap.add_argument("--bg", default="000000")
    ap.add_argument("--divider", type=int, default=0,
                    help="pixel gap between the system and user parts of each bar "
                         "(another way to tell them apart in the background)")
    ap.add_argument("--opaque", action="store_true",
                    help="paint the background into the image (shows as a blank "
                         "light square when the desktop widget is in the background)")
    ap.add_argument("--frame", default="3a3a3a", help="panel border colour (= bg to hide)")
    ap.add_argument("--system-color", default="ff2a1f")
    ap.add_argument("--system-alpha", type=float, default=0.85,
                    help="opacity of the system (red) bars, 0-1 (default 0.85). Keeps "
                         "system and user time distinct when the desktop widget is "
                         "in the background; also darkens the red in full colour")
    ap.add_argument("--user-color", default="2ee62e")
    ap.add_argument("--open-app", default="com.apple.ActivityMonitor", metavar="BUNDLE_ID",
                    help="app to open when the widget is clicked (default: Activity "
                         "Monitor; \"\" for no click action)")
    ap.add_argument("--once", action="store_true",
                    help="sample for a few seconds, render once, exit")
    ap.add_argument("-o", "--output", help="write PNG here instead of pushing to the widget")
    args = ap.parse_args()

    pw, ph = WIDGET_SIZES[args.size]
    W, H = pw * args.scale, ph * args.scale
    bar = args.bar or args.scale
    gap = args.gap if args.gap else args.scale

    prev = cpu_ticks()
    ncpu = 1 if args.combined else len(prev)
    order = list(range(ncpu))
    if args.perf_first and not args.combined:
        try:
            ecores = int(subprocess.check_output(
                ["sysctl", "-n", "hw.perflevel1.logicalcpu"]).strip())
            # on Apple silicon the efficiency cores are enumerated first
            order = order[ecores:] + order[:ecores]
        except Exception:
            pass

    rend = Renderer(ncpu, W, H, args.cols, args.rows, gap, bar, args.bg, args.frame,
                    args.system_color, args.user_color, order,
                    transparent=not args.opaque,
                    system_alpha=max(0.0, min(1.0, args.system_alpha)),
                    divider=max(0, args.divider))
    history = deque(maxlen=rend.max_samples)
    cli = find_cli()

    def emit(png):
        if args.output:
            tmp = args.output + ".tmp"
            with open(tmp, "wb") as f:
                f.write(png)
            os.replace(tmp, args.output)
            return
        # Each push replaces the whole payload, so the widget's own background
        # would reset to the system theme (light, in light mode). WidgetKit
        # briefly shows that background while it swaps images, which looks
        # like a flash; painting it the same colour as the graph hides it.
        cmd = [cli, "--target", args.target, "--image", "-",
               "--fullsize", "--bg", args.bg, "--theme", "dark",
               "--background-mode"]
        # clicking the widget opens this app (TerminalWidget keeps the action
        # until it is changed, so with --open-app "" any old action is cleared)
        if args.open_app:
            cmd += ["--action-kind", "open-app", "--action-value", args.open_app]
        else:
            cmd += ["--clear-action"]
        r = subprocess.run(cmd,
                           input=png, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        if r.returncode != 0:
            sys.stderr.write("terminal-widget failed (%d): %s\n"
                             % (r.returncode, r.stderr.decode(errors="replace").strip()))

    if args.once:
        for _ in range(rend.max_samples if args.output else 5):
            time.sleep(min(args.sample, 0.05) if args.output else args.sample)
            cur = cpu_ticks()
            history.append(core_loads(prev, cur, args.combined))
            prev = cur
        emit(rend.render(history))
        return

    last_push = 0.0
    next_t = time.monotonic()
    while True:
        next_t += args.sample
        time.sleep(max(0.0, next_t - time.monotonic()))
        cur = cpu_ticks()
        history.append(core_loads(prev, cur, args.combined))
        prev = cur
        now = time.monotonic()
        if now - last_push >= args.push:
            last_push = now
            try:
                emit(rend.render(history))
            except Exception as e:  # keep the daemon alive
                sys.stderr.write("render/push error: %r\n" % (e,))


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
