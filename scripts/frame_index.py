"""Index every decoded frame and its mean absolute luma change in a region."""
import argparse
import csv
import math
from pathlib import Path
import re
import subprocess
import tempfile

def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("video", type=Path)
    p.add_argument("output", type=Path)
    p.add_argument("--start", type=float, default=0)
    p.add_argument("--end", type=float)
    p.add_argument("--crop", help="width:height:left:top, original pixels")
    a = p.parse_args()
    if not math.isfinite(a.start) or a.start < 0 or (a.end is not None and
            (not math.isfinite(a.end) or a.end <= a.start)):
        p.error("need 0 <= start < end")
    filters = ["settb=AVTB", "setpts=PTS-STARTPTS"]
    if a.end is not None:
        filters.append(f"trim=end={a.end}")
    if a.crop:
        if not re.fullmatch(r"[1-9]\d*:[1-9]\d*:\d+:\d+", a.crop):
            p.error("invalid crop")
        filters.append("crop=" + a.crop + ":exact=1")
    filters += ["format=yuv420p", "signalstats",
                "metadata=print:key=lavfi.signalstats.YDIF:file=-"]
    cmd = ["ffmpeg","-nostdin","-v","error","-xerror","-noautorotate","-i",
           str(a.video.resolve()),"-map","0:v:0","-vf",",".join(filters),
           "-fps_mode","passthrough","-f","null","-"]
    count = 0
    with tempfile.TemporaryFile(mode="w+t") as tmp:
        subprocess.run(cmd, stdout=tmp, check=True)
        tmp.seek(0)
        with tempfile.TemporaryFile(mode="w+t", newline="") as buf:
            writer = csv.writer(buf)
            writer.writerow(["frame","relative_pts_us","seconds","mean_luma_delta"])
            for n, line in enumerate(tmp):
                m = re.search(r"frame:\s*(\d+)\s+pts:\s*(-?\d+)\s+pts_time:\s*(\S+)", line)
                delta = next(tmp, "").strip().split("=")
                if not m or int(m[1]) != n or delta[0] != "lavfi.signalstats.YDIF":
                    raise ValueError("incomplete frame index")
                seconds = int(m[2]) / 1_000_000
                if seconds >= a.start:
                    writer.writerow([n,m[2],seconds,float(delta[1]) if count else ""])
                    count += 1
            if not count:
                p.error("no frames in range")
            buf.seek(0)
            with a.output.open("x", newline="") as out:
                out.writelines(buf)
    print(count, "frames")

if __name__ == "__main__":
    main()
