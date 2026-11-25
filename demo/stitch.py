"""Join the chosen scenario takes into the final demo video.

    python demo/stitch.py demo/out/demo-1-...-full.mp4 demo/out/demo-2-...-full.mp4 ... -o demo/out/geometry-copilot-demo.mp4

Each take already starts on its own dark card (scenario 1 with the title and diagram step 1,
scenarios 2 and 3 with their diagram steps), so plain cuts join them invisibly.
"""
import argparse
import subprocess


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("takes", nargs="+")
    ap.add_argument("-o", "--out", required=True)
    a = ap.parse_args()
    ins, labels = [], []
    for i, t in enumerate(a.takes):
        ins += ["-i", t]
        labels.append(f"[{i}:v]fps=30,scale=1920:1080,setsar=1[v{i}]")
    graph = ";".join(labels) + ";" + "".join(f"[v{i}]" for i in range(len(a.takes))) + \
        f"concat=n={len(a.takes)}:v=1:a=0[out]"
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", *ins, "-filter_complex", graph, "-map", "[out]",
                    "-c:v", "libx264", "-pix_fmt", "yuv420p", "-crf", "18", "-movflags", "+faststart", a.out],
                   check=True)
    print("final:", a.out)


if __name__ == "__main__":
    main()
