"""Record the STEP Inspector demo video with Playwright.

The story: a supplier sends a machined housing. The designer gets the facts, verifies the walls
against the 1 mm rule, saves that check as a workflow, re-runs it on the supplier's revision B
with no model in the loop, pulls a hole table, and finally checks a 1,169-part fuselage panel for
parts whose shape and part number disagree. Claude supplies measured facts; the designer decides.

The app must already be running (see CLAUDE.md), and the fuselage panel must be built
(tools/generate_fuselage_panel.py). The script drives the real app: it loads the generated parts,
types the prompts, waits for Claude's real answers, and overlays cards and captions. A full take
spends real Claude usage (roughly $0.50).

    uv run --with playwright python demo/record_demo.py                # the whole story
    uv run --with playwright python demo/record_demo.py --only 2 3     # some scenes (dry runs)
    uv run --with playwright python demo/record_demo.py --url http://localhost:8001

While recording, the saved /thin-walls workflow is moved aside so the wall check is saved fresh
on camera; afterwards it is put back and the workflow saved on camera is removed.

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
WORKFLOWS = ROOT / "workflows"
LOGO = (Path(__file__).resolve().parent / "logo" / "b-cube-bubble.svg").read_text()
REPO_URL = "github.com/maherjames89/step-inspector"
SAVED_NAME = "wall-check"        # the workflow saved on camera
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
    #demoFlow { position: fixed; inset: 0; z-index: 9999; display: flex; flex-direction: column;
      align-items: center; justify-content: center; gap: 46px; background: #1d1d1b; color: #f6f6f4;
      font-family: -apple-system, "Segoe UI", system-ui, sans-serif; opacity: 0; transition: opacity .6s;
      pointer-events: none; }
    #demoFlow.on { opacity: 1; }
    #demoFlow .head { text-align: center; }
    #demoFlow .k { font-size: 16px; letter-spacing: .18em; text-transform: uppercase; color: #c96442; }
    #demoFlow .t { font-size: 40px; font-weight: 700; margin-top: 8px; }
    #demoFlow .row { display: flex; align-items: stretch; gap: 0; }
    #demoFlow .node { width: 196px; padding: 16px 16px 18px; border-radius: 14px; border: 2px solid #3a3a36;
      background: #262624; opacity: .25; transform: translateY(8px); transition: opacity .5s, transform .5s, border-color .5s; }
    #demoFlow .node.lit { opacity: 1; transform: none; }
    #demoFlow .node.claude.lit { border-color: #d97757; }
    #demoFlow .node.kernel.lit { border-color: #5b8dbf; }
    #demoFlow .node.off.lit { opacity: .45; border-style: dashed; }
    #demoFlow .node.off .h { text-decoration: line-through; }
    #demoFlow .h { font-size: 19px; font-weight: 700; margin-bottom: 4px; }
    #demoFlow .who { font-size: 12px; letter-spacing: .12em; text-transform: uppercase; color: #9a988f; margin-bottom: 10px; }
    #demoFlow .d { font-size: 14px; line-height: 1.4; color: #d6d4cc; }
    #demoFlow .d code { font: 600 13px ui-monospace, Menlo, monospace; color: #f0b199; word-break: break-word; }
    #demoFlow .node.kernel .d code { color: #9cc0e6; }
    #demoFlow .arrow { width: 38px; display: flex; align-items: center; justify-content: center; color: #6d6b64;
      font-size: 24px; opacity: 0; transition: opacity .4s; }
    #demoFlow .arrow.lit { opacity: 1; }
    #demoFlow .foot { font-size: 22px; color: #c9c8c1; opacity: 0; transition: opacity .6s; }
    #demoFlow .foot.lit { opacity: 1; }
  `;
  document.head.appendChild(css);
  const card = document.createElement('div'); card.id = 'demoCard';
  card.innerHTML = '<div class="logo"></div><div class="k"></div><div class="t"></div><div class="s"></div>';
  const cap = document.createElement('div'); cap.id = 'demoCap';
  const fast = document.createElement('div'); fast.id = 'demoFast'; fast.textContent = '⏩ %dx speed';
  const flow = document.createElement('div'); flow.id = 'demoFlow';
  document.body.append(card, cap, fast, flow);
  // A flow diagram: nodes light up left to right, `step` ms apart, then the footer.
  window.demoFlow = (spec, step) => {
    flow.innerHTML = '';
    const head = document.createElement('div'); head.className = 'head';
    head.innerHTML = '<div class="k"></div><div class="t"></div>';
    head.querySelector('.k').textContent = spec.kicker; head.querySelector('.t').textContent = spec.title;
    const row = document.createElement('div'); row.className = 'row';
    const lit = [];
    spec.nodes.forEach((n, i) => {
      if (i) { const a = document.createElement('div'); a.className = 'arrow'; a.textContent = '→'; row.append(a); lit.push(a); }
      const el = document.createElement('div'); el.className = 'node ' + (n.kind || '');
      el.innerHTML = '<div class="h"></div><div class="who"></div><div class="d"></div>';
      el.querySelector('.h').textContent = n.h; el.querySelector('.who').textContent = n.who || '';
      el.querySelector('.d').innerHTML = n.d;        // trusted: written in this script
      row.append(el); lit.push(el);
    });
    const foot = document.createElement('div'); foot.className = 'foot'; foot.textContent = spec.foot || '';
    flow.append(head, row, foot); lit.push(foot);
    flow.classList.add('on');
    // arrows light with the node after them
    let k = 0;
    lit.forEach((el, i) => { if (!el.classList.contains('arrow')) k++;
      setTimeout(() => el.classList.add('lit'), 500 + (el.classList.contains('arrow') ? k : k - 1) * step); });
  };
  window.demoFlowOff = () => flow.classList.remove('on');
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
        self.loaded = None      # file currently in the app
        self.tools = []         # tool calls of the last answer, in order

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

    def flow(self, spec, step=1.1, hold=3.0):
        """The tool-call flow diagram: nodes light up one by one, then it fades out."""
        self.page.evaluate("([s, ms]) => demoFlow(s, ms)", [spec, int(step * 1000)])
        n = len(spec["nodes"])
        time.sleep(0.6 + 0.5 + n * step + hold)
        self.page.evaluate("() => demoFlowOff()")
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
                                    timeout=120000)          # the fuselage panel takes ~15 s
        self.page.wait_for_function("() => !document.getElementById('stats').hidden", timeout=120000)
        self.loaded = name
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
        n_tools = self.page.locator(".tool").count()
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
        self.tools = self.page.evaluate(
            "(k) => [...document.querySelectorAll('.tool summary code')].slice(k).map(c => c.textContent.trim())",
            n_tools)
        return self.page.locator(".meta").last.inner_text()

    def show_tools(self, seconds=3.0):
        """Caption naming the tools Claude chose for the last answer, in order."""
        if self.tools:
            self.caption("Claude chose: " + " → ".join(self.tools))
            time.sleep(seconds)


def select_in_tree(d: Demo, label):
    row = d.page.locator("#treeBody .label", has_text=label).first
    row.scroll_into_view_if_needed()
    row.click()


def select_part(d: Demo, label):
    """Open the model tree, select a part, close the tree again."""
    if d.page.is_visible("#treeExpand"):
        d.page.click("#treeExpand")
    select_in_tree(d, label)
    time.sleep(1.0)
    if d.page.is_visible("#treeCollapse"):
        d.page.click("#treeCollapse")


HOUSING, REV_B, FUSELAGE = "sensor_housing.step", "sensor_housing_rev_b.step", "fuselage_panel.step"
HOUSING_PART = "SENSOR-HOUSING-120x80"


def ensure(d: Demo, name, part=None):
    """For scenes recorded on their own: load what the scene expects, behind no show."""
    if d.loaded != name:
        d.load(name, silent=True)
        if part:
            select_part(d, part)


ASK_FLOW = {
    "kicker": "Under the hood", "title": "How that question ran",
    "nodes": [
        {"h": "You ask", "who": "designer",
         "d": "“What are the overall size, volume and mass in aluminium 6061?”"},
        {"h": "Claude picks a tool", "who": "LLM", "kind": "claude",
         "d": "<code>estimate_mass</code><br><code>{material: aluminium_6061}</code>"},
        {"h": "Tool server", "who": "MCP", "kind": "kernel",
         "d": "Forwards the call to the app: local only, token checked"},
        {"h": "Open Cascade", "who": "CAD kernel", "kind": "kernel",
         "d": "Measures the exact B-rep:<br><code>120 × 80 × 40 mm<br>138,435 mm³<br>373.8 g</code>"},
        {"h": "Answer", "who": "LLM + viewer", "kind": "claude",
         "d": "Claude writes up the measured numbers; the 3D view shows what they're about"},
    ],
    "foot": "The LLM chooses the tools. Every number comes from the kernel.",
}

REPLAY_FLOW = {
    "kicker": "The replay", "title": f"/{SAVED_NAME} on revision B",
    "nodes": [
        {"h": "You run it", "who": "designer", "d": f"<code>/{SAVED_NAME}</code><br>on the selected part"},
        {"h": "Claude", "who": "not used", "kind": "claude off", "d": "The steps were composed once, when it was saved"},
        {"h": "Saved steps", "who": "workflow file", "kind": "kernel",
         "d": "<code>wall_thickness</code><br><code>{of: part, highlight_max: 1}</code>"},
        {"h": "Open Cascade", "who": "CAD kernel", "kind": "kernel", "d": "Same measurement, same result every time"},
        {"h": "Result", "who": "table + viewer", "kind": "kernel",
         "d": "A small model only writes the two-line summary: $0.002"},
    ],
    "foot": "Composed once by the LLM. Replayed without it.",
}


def scene_1(d: Demo):
    """Hook, then the facts about the part."""
    d.scenario_open("Design review", "A supplier part just arrived.",
                    "Check it against our rules before sign-off.")
    d.load(HOUSING, in_tree=lambda: select_in_tree(d, HOUSING_PART))
    d.orbit(dx=380, dy=40, seconds=3)
    d.caption("Drop in the STEP file and ask. No CAD licence needed.")
    meta = d.ask("What are the overall size, volume and mass in aluminium 6061?")
    d.caption("Every number is measured on the exact geometry.")
    time.sleep(3)
    d.caption(None)
    d.flow(ASK_FLOW)
    return [meta]


def scene_2(d: Demo):
    """Verify the walls against the 1 mm rule."""
    ensure(d, HOUSING, HOUSING_PART)
    d.caption("Rule: minimum wall 1.0 mm.")
    meta = d.ask("Show the wall thickness and highlight anything under 1 mm.")
    d.show_tools()
    d.caption("Rib 2 measures 0.8 mm: under the 1.0 mm limit.")
    time.sleep(2.0)
    d.hover(0.5, 0.5)
    time.sleep(1.5)
    d.orbit(dx=-260, dy=30, seconds=3)
    time.sleep(1.5)
    d.caption(None)
    return [meta]


def scene_3(d: Demo):
    """Save the check as a workflow."""
    ensure(d, HOUSING, HOUSING_PART)
    if "s2" not in d.marks:
        scene_2(d)                    # saving needs the check in the conversation
    d.caption("Do it once, then save it as a reusable check.")
    meta = d.ask(f"Save that as a workflow called {SAVED_NAME}: the part is an input, "
                 "keep 1 mm as the default limit.", timeout=240)
    d.caption(f"/{SAVED_NAME} is saved: replayed and verified before storing.")
    time.sleep(3.0)
    d.caption(None)
    return [meta]


def scene_4(d: Demo):
    """The supplier's revision B: re-run the saved check with no model in the loop."""
    d.card("Two days later", "Revision B arrives.", "Re-run the saved check.", hold=2.0)
    d.load(REV_B, in_tree=lambda: select_in_tree(d, HOUSING_PART))
    d.caption("Same steps, no model in the loop: the same input always gives the same result.")
    meta = d.ask(f"/{SAVED_NAME}")
    d.page.keyboard.press("Escape")
    d.caption("Revision B: no wall under 1.0 mm.")
    time.sleep(3.5)
    d.caption(None)
    d.flow(REPLAY_FLOW)
    return [meta]


def scene_5(d: Demo):
    """Pull a hole table: facts the designer can check against the drill-depth rule."""
    ensure(d, REV_B, HOUSING_PART)
    d.caption("Pull the facts: every hole, as a table.")
    meta = d.ask("List every hole with its diameter, depth and depth-to-diameter ratio, "
                 "and export the table as a CSV.", timeout=240)
    d.show_tools()
    d.caption("Side port: Ø2.5 mm, 30 mm deep, 12D. Table exported as CSV.")
    time.sleep(4.0)
    d.caption(None)
    return [meta]


def scene_6(d: Demo):
    """At assembly scale: shape vs part number."""
    d.scenario_open("Assembly check", "1,169 parts.", "Do shapes and part numbers agree?",
                    setup=lambda: d.load(FUSELAGE, silent=True))
    select_part(d, "CLIP-101_001")
    d.caption("A curved fuselage panel. One clip, CLIP-101, is selected.")
    time.sleep(2.0)
    d.caption(None)
    meta = d.ask("Find all parts like this one and show only those.")
    d.show_tools(2.5)
    d.caption("45 parts share this shape, matched without names. One is numbered CLIP-102.")
    d.zoom(clicks=2)
    time.sleep(1.5)
    d.caption(None)
    meta2 = d.ask("Do all the CLIP-101 parts have the same volume? List any that don't, "
                  "and compare their wall thickness with this clip.", timeout=240)
    d.show_tools()
    d.caption("Same part number, different part: two CLIP-101s are 2.0 mm sheet, the rest 1.6 mm.")
    time.sleep(5.0)
    d.caption(None)
    d.card("", "STEP Inspector", "Claude reads the question. The tools measure. You decide.",
           hold=3.0, logo=True, keep=True)
    d.card("Open source · MIT", "STEP Inspector", REPO_URL, hold=3.5, logo=True, keep=True)
    return [meta, meta2]


SCENES = {1: scene_1, 2: scene_2, 3: scene_3, 4: scene_4, 5: scene_5, 6: scene_6}


class SavedWorkflowsSetAside:
    """Move /thin-walls aside (the wall check is saved on camera) and drop any earlier
    /wall-check; restore /thin-walls and remove the on-camera save afterwards."""

    def __enter__(self):
        self.hidden = OUT / "hidden-thin-walls.json"
        src = WORKFLOWS / "thin-walls.json"
        if src.exists():
            shutil.move(src, self.hidden)
        (WORKFLOWS / f"{SAVED_NAME}.json").unlink(missing_ok=True)
        return self

    def __exit__(self, *exc):
        if self.hidden.exists():
            shutil.move(self.hidden, WORKFLOWS / "thin-walls.json")
        saved = WORKFLOWS / f"{SAVED_NAME}.json"
        if saved.exists():
            shutil.move(saved, OUT / f"{SAVED_NAME}-saved-on-camera.json")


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


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://localhost:8000")
    ap.add_argument("--only", type=int, nargs="*", help="scene numbers to record (dry runs)")
    ap.add_argument("--no-title", action="store_true")
    args = ap.parse_args()
    OUT.mkdir(exist_ok=True)
    which = args.only or sorted(SCENES)
    with sync_playwright() as p, SavedWorkflowsSetAside():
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
            d.card("", "STEP Inspector", "Ask a CAD model questions. Get measured answers.",
                   hold=0, logo=True, keep=True, instant=True)
            d.marks["start"] = d.now() + 0.2      # the video starts on the title card
            time.sleep(3.0)
        log = []
        for n in which:
            log += SCENES[n](d)
            d.marks[f"s{n}"] = d.now()
        video = page.video.path()
        ctx.close()
        browser.close()
    stamp = time.strftime("%Y%m%d-%H%M%S")
    raw = OUT / f"demo-{'-'.join(map(str, which))}-{stamp}.webm"
    shutil.move(video, raw)
    mp4 = raw.with_suffix(".mp4")
    start = d.marks.get("start", 0.0)
    speed_up(raw, mp4, d.fast, start=start)
    print("video:", mp4, "(raw:", raw.name + ")")
    print("sped up:", [(round(a, 1), round(b, 1)) for a, b in d.fast])
    for m in log:
        print("turn:", m)


if __name__ == "__main__":
    main()
