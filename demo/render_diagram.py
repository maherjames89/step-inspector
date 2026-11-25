"""Render the architecture diagram: slide images (PNG, 1920x1080) and the animated video clip.

    uv run --with playwright python demo/render_diagram.py            # stills + clip
    uv run --with playwright python demo/render_diagram.py --stills   # stills only
"""
import argparse
import shutil
import subprocess
from pathlib import Path

from playwright.sync_api import sync_playwright

HERE = Path(__file__).resolve().parent
PAGE = (HERE / "architecture.html").as_uri()
SIM = (HERE / "similarity.html").as_uri()
OUT = HERE / "out"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--stills", action="store_true")
    ap.add_argument("--size", default="1920x1080", help="video size, matches the demo recording")
    args = ap.parse_args()
    (OUT / "slides").mkdir(parents=True, exist_ok=True)
    w, h = map(int, args.size.split("x"))
    with sync_playwright() as p:
        b = p.chromium.launch()
        pg = b.new_page(viewport={"width": 1600, "height": 900}, device_scale_factor=1.2)
        for n in (1, 2, 3):
            pg.goto(f"{PAGE}?step={n}&still=1")
            pg.wait_for_timeout(1200)
            pg.screenshot(path=str(OUT / "slides" / f"architecture-{n}.png"))
        if not args.stills:
            # One clip per step: step 1 opens the video, steps 2 and 3 introduce scenarios 2 and 3.
            for n in (1, 2, 3):
                ctx = b.new_context(viewport={"width": w, "height": h}, record_video_dir=str(OUT / "raw"),
                                    record_video_size={"width": w, "height": h})
                pg = ctx.new_page()
                pg.goto(f"{PAGE}?step=0")
                pg.wait_for_timeout(300)
                t0 = pg.evaluate("() => performance.now()")
                pg.evaluate(f"async () => {{ await playStep({n}); }}")
                pg.wait_for_timeout(400)
                raw = pg.video.path()
                ctx.close()
                webm = OUT / f"architecture-{n}.webm"
                shutil.move(raw, webm)
                # drop the blank lead-in before the animation starts
                subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-ss", "0.3", "-i", str(webm),
                                "-c:v", "libx264", "-pix_fmt", "yuv420p", "-r", "30",
                                str(OUT / f"architecture-{n}.mp4")], check=True)
                print("clip:", OUT / f"architecture-{n}.mp4")
        # The similar-parts flow: one still and one clip.
        pg = b.new_page(viewport={"width": 1600, "height": 900}, device_scale_factor=1.2)
        pg.goto(f"{SIM}?still=1")
        pg.wait_for_timeout(1500)
        pg.screenshot(path=str(OUT / "slides" / "similarity.png"))
        if not args.stills:
            ctx = b.new_context(viewport={"width": w, "height": h}, record_video_dir=str(OUT / "raw"),
                                record_video_size={"width": w, "height": h})
            pg = ctx.new_page()
            pg.goto(f"{SIM}?step=0")
            pg.wait_for_timeout(300)
            pg.evaluate("async () => { await playAll(); }")
            pg.wait_for_timeout(400)
            raw = pg.video.path()
            ctx.close()
            webm = OUT / "similarity.webm"
            shutil.move(raw, webm)
            subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-ss", "0.3", "-i", str(webm),
                            "-c:v", "libx264", "-pix_fmt", "yuv420p", "-r", "30", str(OUT / "similarity.mp4")],
                           check=True)
            print("clip:", OUT / "similarity.mp4")
        b.close()
    print("slides:", sorted(str(p) for p in (OUT / "slides").glob("*.png")))


if __name__ == "__main__":
    main()
