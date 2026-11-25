"""Record the hackathon demo video of Geometry Copilot (STEP Inspector) with Playwright.

The app must already be running (see CLAUDE.md). This script drives the real app: it loads
the generated sample parts, types the prompts, waits for Claude's real answers, and overlays a
title card, scenario cards and captions. Each run spends real Claude usage (about $0.35 for a
full take; see DEMO_SCRIPT.md).

    uv run --with playwright python demo/record_demo.py                # all scenarios
    uv run --with playwright python demo/record_demo.py --only 1       # scenario 1 only
    uv run --with playwright python demo/record_demo.py --url http://localhost:8001

The video is written to demo/out/ as .mp4 (1920x1080). Waits for Claude are sped up FAST x
in the edit, with a badge on screen while they play fast; the raw .webm is kept next to it.
"""

import argparse
import shutil
import subprocess
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parent.parent
SAMPLES = ROOT / "samples" / "generated"
LOGO = (Path(__file__).resolve().parent / "logo" / "b-cube-bubble.svg").read_text()
OUT = Path(__file__).resolve().parent / "out"
W, H = 1280, 720            # browser viewport: smaller than the video, so text reads larger
VIDEO = (1920, 1080)
FAST = 4                    # speed-up for the stretches where Claude is working

OVERLAY_JS = """
() => {
  if (document.getElementById('demoCard')) return;
  const css = document.createElement('style');
  css.textContent = `
    #demoCard { position: fixed; inset: 0; z-index: 9999; display: flex; flex-direction: column;
      align-items: center; justify-content: center; gap: 14px; background: #1d1d1b; color: #f6f6f4;
      font-family: -apple-system, "Segoe UI", system-ui, sans-serif; opacity: 0; transition: opacity .6s;
      pointer-events: none; text-align: center; padding: 0 80px; }
    #demoCard.on { opacity: 1; }
    #demoCard .logo { width: 132px; height: 132px; display: none; margin-bottom: 6px; }
    #demoCard .logo.on { display: block; }
    #demoCard .logo svg { width: 100%; height: 100%; }
    #demoCard .k { font-size: 18px; letter-spacing: .18em; text-transform: uppercase; color: #c96442; }
    #demoCard .t { font-size: 64px; font-weight: 700; letter-spacing: -.01em; }
    #demoCard .s { font-size: 26px; color: #c9c8c1; max-width: 900px; line-height: 1.35; }
    #demoCap { position: fixed; left: 50%; bottom: 48px; transform: translateX(-50%) translateY(10px);
      z-index: 9998; max-width: 1000px; padding: 14px 26px; border-radius: 12px; background: rgba(20,20,18,.88);
      color: #fff; font: 600 24px/1.35 -apple-system, "Segoe UI", system-ui, sans-serif; text-align: center;
      opacity: 0; transition: opacity .4s, transform .4s; pointer-events: none; box-shadow: 0 6px 24px rgba(0,0,0,.25); }
    #demoCap.on { opacity: 1; transform: translateX(-50%) translateY(0); }
    #demoFast { position: fixed; top: 14px; right: 14px; z-index: 9998; padding: 6px 12px; border-radius: 8px;
      background: rgba(20,20,18,.85); color: #fff; font: 600 15px -apple-system, system-ui, sans-serif;
      opacity: 0; transition: opacity .2s; pointer-events: none; }
    #demoFast.on { opacity: 1; }
  `;
  document.head.appendChild(css);
  const card = document.createElement('div'); card.id = 'demoCard';
  card.innerHTML = '<div class="logo"></div><div class="k"></div><div class="t"></div><div class="s"></div>';
  const cap = document.createElement('div'); cap.id = 'demoCap';
  const fast = document.createElement('div'); fast.id = 'demoFast'; fast.textContent = '⏩ %dx speed';
  document.body.append(card, cap, fast);
  window.demoFast = (on) => fast.classList.toggle('on', on);
  window.demoCard = (k, t, s, logo) => {
    const l = card.querySelector('.logo'); l.innerHTML = logo || ''; l.classList.toggle('on', !!logo);
    card.querySelector('.k').textContent = k || ''; card.querySelector('.t').textContent = t || '';
    card.querySelector('.s').textContent = s || ''; card.classList.add('on');
  };
  window.demoCardOff = () => card.classList.remove('on');
  window.demoCardInstant = () => { card.style.transition = 'none'; card.classList.add('on');
    card.offsetHeight; card.style.transition = ''; };
  window.demoCaption = (text) => { if (text) { cap.textContent = text; cap.classList.add('on'); } else cap.classList.remove('on'); };
}
"""


class Demo:
    def __init__(self, page, t0):
        self.page = page
        self.t0 = t0            # wall-clock time the video started
        self.fast = []          # (start, end) seconds of the video to speed up
        self.marks = {}         # named moments (seconds into the raw video)

    def overlay(self):
        self.page.evaluate(OVERLAY_JS.replace("%d", str(FAST)))

    def now(self):
        return time.time() - self.t0

    def card(self, kicker, title, sub="", hold=3.0, logo=False, keep=False, instant=False):
        """A full-screen card. keep=True leaves it up so the next card swaps text without
        flashing the app in between; instant=True skips the fade-in (the opening card)."""
        if instant:
            self.page.evaluate("() => demoCardInstant()")
        self.page.evaluate("([k,t,s,l]) => demoCard(k,t,s,l)", [kicker, title, sub, LOGO if logo else ""])
        time.sleep((0 if instant else 0.6) + hold)
        if not keep:
            self.page.evaluate("() => demoCardOff()")
            time.sleep(0.7)

    def caption(self, text):
        self.page.evaluate("(t) => demoCaption(t)", text)

    def scenario_open(self, kicker, title, sub, setup=None, hold=2.5):
        """A scenario's card. When it opens the take (no title before it), it appears instantly
        and the video starts on it; `setup` runs while the card hides the app."""
        first = "start" not in self.marks
        if first:
            self.card(kicker, title, sub, hold=0, keep=True, instant=True)
            self.marks["start"] = self.now() + 0.2
        else:
            self.card(kicker, title, sub, hold=0, keep=True)
        t = time.time()
        if setup:
            setup()
        time.sleep(max(0.0, hold - (time.time() - t)))
        self.page.evaluate("() => demoCardOff()")
        time.sleep(0.7)

    def load(self, name, silent=False, in_tree=None):
        """Looks like a drag and drop: the drop overlay shows, then the file loads.
        silent=True loads it with no show (behind a card, continuing from the last scenario)."""
        if not silent:
            self.page.evaluate("() => document.body.classList.add('dragging')")
            time.sleep(1.0)
        self.page.set_input_files("#picker", str(SAMPLES / name))
        self.page.evaluate("() => document.body.classList.remove('dragging')")
        self.page.wait_for_function("(n) => document.getElementById('fileLabel').textContent === n", arg=name,
                                    timeout=60000)
        self.page.wait_for_function("() => !document.getElementById('stats').hidden", timeout=60000)
        if silent:
            if self.page.is_visible("#treeCollapse"):
                self.page.click("#treeCollapse")
            return
        time.sleep(1.5)
        # Show the model tree for a moment (it's a capability too), then collapse it to its strip
        # so the whole part is in view.
        if self.page.is_visible("#treeExpand"):
            self.page.click("#treeExpand")
        time.sleep(1.2)
        if in_tree:                           # e.g. select a part in the tree while it's open
            in_tree()
        time.sleep(1.2)
        if self.page.is_visible("#treeCollapse"):
            self.page.click("#treeCollapse")
        time.sleep(0.5)

    def orbit(self, dx=420, dy=60, seconds=3.0):
        """Slow drag on the 3D view (left button rotates)."""
        box = self.page.locator("#viewer canvas").bounding_box()
        x0, y0 = box["x"] + box["width"] * 0.5, box["y"] + box["height"] * 0.45
        steps = int(seconds * 30)
        self.page.mouse.move(x0, y0)
        self.page.mouse.down()
        for i in range(1, steps + 1):
            t = i / steps
            self.page.mouse.move(x0 + dx * t, y0 + dy * t)
            time.sleep(seconds / steps)
        self.page.mouse.up()

    def zoom(self, clicks=4, fx=0.5, fy=0.5):
        """Mouse-wheel zoom on the 3D view."""
        box = self.page.locator("#viewer canvas").bounding_box()
        self.page.mouse.move(box["x"] + box["width"] * fx, box["y"] + box["height"] * fy)
        for _ in range(abs(clicks)):
            self.page.mouse.wheel(0, -120 if clicks > 0 else 120)   # negative = zoom in
            time.sleep(0.25)

    def hover(self, fx, fy, seconds=0.8):
        """Glide the mouse to a point of the 3D view (fractions of its size)."""
        box = self.page.locator("#viewer canvas").bounding_box()
        self.page.mouse.move(box["x"] + box["width"] * fx, box["y"] + box["height"] * fy,
                             steps=max(1, int(seconds * 30)))

    def ask(self, text, timeout=120):
        """Type like a person, send, and wait until Claude's answer is finished."""
        n = self.page.locator(".meta").count()
        self.page.click("#input")
        self.page.type("#input", text, delay=45)
        time.sleep(0.4)
        self.page.keyboard.press("Enter")
        time.sleep(0.6)
        if self.page.input_value("#input").strip():   # a /command: Enter picked it from the menu
            self.page.keyboard.press("Enter")
        time.sleep(0.6)                       # the question going out plays at normal speed
        self.page.evaluate("() => demoFast(true)")
        start = time.time() - self.t0
        self.page.wait_for_function("(n) => document.querySelectorAll('.meta').length > n", arg=n,
                                    timeout=timeout * 1000)
        self.page.evaluate("() => demoFast(false)")
        self.fast.append((start, time.time() - self.t0))
        time.sleep(1.0)
        return self.page.locator(".meta").last.inner_text()


def scenario_1(d: Demo):
    d.card("Scenario 1", "Part overview", "Drop in a STEP file and ask about it.", hold=2.5)
    d.load("floor_panel.step")
    d.orbit(dx=380, dy=40, seconds=3)
    d.caption("Ask instead of clicking through CAD menus.")
    meta = d.ask("Tell me about this part")
    time.sleep(4)
    d.caption(None)
    meta2 = d.ask("Zoom in on one of the pads so I can see its hole")
    time.sleep(1.5)
    d.orbit(dx=-260, dy=-30, seconds=3)
    time.sleep(2)
    return [meta, meta2]


def scenario_2(d: Demo):
    d.scenario_open("Scenario 2", "Wall thickness", "Where is the part thinnest?",
                    setup=lambda: d.load("floor_panel.step", silent=True))
    d.caption("Every point is measured with an exact ray through the part, not estimated.")
    meta = d.ask("Show me a wall thickness heat map. Where is it thinnest?")
    time.sleep(2.5)
    d.caption(None)
    # Claude zooms to the thin region, so it sits in the middle: read the value there.
    d.hover(0.45, 0.5)
    time.sleep(1.5)
    d.hover(0.55, 0.45, seconds=1.5)
    time.sleep(1.5)
    d.orbit(dx=-300, dy=40, seconds=3)
    d.hover(0.5, 0.5)
    time.sleep(2.5)
    return [meta]


def scenario_3(d: Demo):
    # The workflow is created on camera, so start without it.
    (ROOT / "workflows" / "hole-diameters.json").unlink(missing_ok=True)
    d.scenario_open("Scenario 3", "Reusable workflows", "Work it out with Claude once, save it, reuse it anywhere.")
    d.load("hole_plate.step",
           in_tree=lambda: d.page.locator("#treeBody .label", has_text="PLATE-300x150").first.click())
    d.caption("First time: Claude builds the extraction from the geometry tools.")
    meta = d.ask("List every hole with its diameter and centre position, and export the table as a CSV.",
                 timeout=240)
    time.sleep(2.0)
    d.caption("Save it: the same steps become a workflow, with the part as an input.")
    meta2 = d.ask("Save that as a workflow called hole-diameters, with the part as an input.", timeout=240)
    time.sleep(2.0)
    d.caption(None)
    d.load("floor_panel.step",
           in_tree=lambda: d.page.locator("#treeBody .label", has_text="FLOOR-PANEL-600x400").first.click())
    d.caption("Run it on a different part: same steps, no model in the loop, under 1¢.")
    meta3 = d.ask("/hole-diameters")
    d.page.keyboard.press("Escape")
    time.sleep(4.0)
    d.caption(None)
    time.sleep(1.0)
    return [meta, meta2, meta3]


def select_in_tree(d: Demo, label):
    row = d.page.locator("#treeBody .label", has_text=label).first
    row.scroll_into_view_if_needed()
    row.click()


def scenario_4(d: Demo):
    d.scenario_open("Scenario 4", "Assemblies and similar parts", "Find parts by their shape, not their name.")
    d.load("stringer_frame_panel.step", in_tree=lambda: select_in_tree(d, "TIE-201_001"))
    d.caption("A 464-part fuselage panel. One shear tie is selected.")
    time.sleep(2.0)
    d.caption(None)
    meta = d.ask("Find all parts like this one and show only those.")
    d.caption("Matched by shape alone: the part names are never used.")
    d.zoom(clicks=2)
    time.sleep(1.5)
    d.orbit(dx=180, dy=0, seconds=2.5)
    d.caption(None)
    meta2 = d.ask("Are they all exactly the same?")
    d.caption("10 identical, 2 near misses.")
    time.sleep(3.0)
    d.caption(None)
    meta3 = d.ask("What's different about the two near misses?")
    d.caption("Same part number, different part: 2.0 mm sheet instead of 1.6 mm.")
    time.sleep(4.5)
    d.caption(None)
    d.card("", "Geometry Copilot", "Claude reasons. The tools measure. Workflows make it repeatable.",
           hold=4.0, logo=True, keep=True)
    return [meta, meta2, meta3]


SCENARIOS = {1: scenario_1, 2: scenario_2, 3: scenario_3, 4: scenario_4}
# Diagram clip played before a scenario when the take starts with it (speed).
INTROS = {2: ("architecture-2.mp4", 1.25), 3: ("architecture-3.mp4", 1.25)}


def speed_up(src, dest, fast, factor=FAST, start=0.0):
    """Re-encode to H.264 mp4 from `start`, playing the (start, end) stretches `factor` times faster."""
    cuts, t = [], start
    for a, b in sorted(fast):
        if a > t:
            cuts.append((t, a, 1))
        cuts.append((a, b, factor))
        t = b
    cuts.append((t, None, 1))
    parts, labels = [], []
    for i, (a, b, f) in enumerate(cuts):
        end = f":end={b:.3f}" if b is not None else ""
        parts.append(f"[0:v]trim=start={a:.3f}{end},setpts=(PTS-STARTPTS)/{f}[v{i}]")
        labels.append(f"[v{i}]")
    graph = ";".join(parts) + f";{''.join(labels)}concat=n={len(cuts)}:v=1:a=0,fps=30,scale={VIDEO[0]}:{VIDEO[1]}:flags=lanczos[out]"
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(src), "-filter_complex", graph,
                    "-map", "[out]", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-crf", "18", str(dest)],
                   check=True)


def splice(video, at, insert, dest, insert_speed=1.5):
    """dest = video[0:at] + insert (played insert_speed x faster) + video[at:]."""
    graph = (f"[0:v]split[v0][v1];[v0]trim=end={at:.3f},setpts=PTS-STARTPTS,setsar=1[a];"
             f"[1:v]setpts=(PTS-STARTPTS)/{insert_speed},fps=30,scale={VIDEO[0]}:{VIDEO[1]},setsar=1[m];"
             f"[v1]trim=start={at:.3f},setpts=PTS-STARTPTS,setsar=1[b];[a][m][b]concat=n=3:v=1:a=0[out]")
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(video), "-i", str(insert),
                    "-filter_complex", graph, "-map", "[out]", "-c:v", "libx264", "-pix_fmt", "yuv420p",
                    "-crf", "18", str(dest)], check=True)


def prepend(intro, speed, video, dest):
    """dest = intro (played `speed` x faster) + video."""
    graph = (f"[0:v]setpts=(PTS-STARTPTS)/{speed},fps=30,scale={VIDEO[0]}:{VIDEO[1]},setsar=1[a];"
             f"[1:v]setpts=PTS-STARTPTS,setsar=1[b];[a][b]concat=n=2:v=1:a=0[out]")
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(intro), "-i", str(video),
                    "-filter_complex", graph, "-map", "[out]", "-c:v", "libx264", "-pix_fmt", "yuv420p",
                    "-crf", "18", str(dest)], check=True)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://localhost:8000")
    ap.add_argument("--only", type=int, nargs="*", help="scenario numbers to record")
    ap.add_argument("--no-title", action="store_true")
    ap.add_argument("--no-architecture", action="store_true",
                    help="don't splice demo/out/architecture-1.mp4 in after the title card")
    args = ap.parse_args()
    OUT.mkdir(exist_ok=True)
    which = args.only or sorted(SCENARIOS)
    with sync_playwright() as p:
        browser = p.chromium.launch(args=["--use-angle=metal", "--enable-gpu", "--ignore-gpu-blocklist"])
        ctx = browser.new_context(viewport={"width": W, "height": H}, color_scheme="light",
                                  record_video_dir=str(OUT / "raw"),
                                  record_video_size={"width": W, "height": H})   # upscaled in the edit
        page = ctx.new_page()
        t0 = time.time()
        page.goto(args.url)
        page.wait_for_load_state("networkidle")
        d = Demo(page, t0)
        d.overlay()
        if not args.no_title:
            d.card("", "Geometry Copilot", "A STEP file analyzer that lets you ask questions about a 3D model.",
                   hold=0, logo=True, keep=True, instant=True)
            d.marks["start"] = d.now() + 0.2      # the video starts on the title card
            time.sleep(3.0)
            d.marks["title_end"] = d.now()        # splice point, with a margin: the video clock
            time.sleep(0.8)                       # runs a little ahead of ours
        log = []
        for n in which:
            log += SCENARIOS[n](d)
        video = page.video.path()
        ctx.close()
        browser.close()
    stamp = time.strftime("%Y%m%d-%H%M%S")
    raw = OUT / f"demo-{'-'.join(map(str, which))}-{stamp}.webm"
    shutil.move(video, raw)
    mp4 = raw.with_suffix(".mp4")
    start = d.marks.get("start", 0.0)
    speed_up(raw, mp4, d.fast, start=start)
    arch = OUT / "architecture-1.mp4"
    if "title_end" in d.marks and arch.exists() and not args.no_architecture:
        spliced = mp4.with_name(mp4.stem + "-full.mp4")
        splice(mp4, d.marks["title_end"] - start, arch, spliced, insert_speed=1.0)
        mp4 = spliced
    first = which[0]
    if args.no_title and first in INTROS and not args.no_architecture and (OUT / INTROS[first][0]).exists():
        clip, speed = INTROS[first]
        full = mp4.with_name(mp4.stem + "-full.mp4")
        prepend(OUT / clip, speed, mp4, full)
        mp4 = full
    print("video:", mp4, "(raw:", raw.name + ")")
    print("sped up:", [(round(a, 1), round(b, 1)) for a, b in d.fast])
    for m in log:
        print("turn:", m)


if __name__ == "__main__":
    main()
