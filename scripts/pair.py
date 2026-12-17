"""Cut two manually aligned windows to stereo 48 kHz float WAV without normalization."""
import argparse
from decimal import Decimal
from pathlib import Path
import subprocess
import tempfile

def main():
    p = argparse.ArgumentParser(description=__doc__)
    for name in ("reference", "remake"):
        p.add_argument(name, type=Path)
        p.add_argument(name+"_start", type=Decimal)
    p.add_argument("duration", type=Decimal)
    p.add_argument("directory", type=Path)
    a = p.parse_args()
    times = [a.reference_start,a.remake_start,a.duration]
    if not all(x.is_finite() and x >= 0 for x in times) or round(a.duration*48000)<1:
        p.error("need nonnegative starts and positive duration")
    if a.directory.exists():
        p.error("choose a new directory")
    samples = round(a.duration*48000)
    with tempfile.TemporaryDirectory(dir=a.directory.parent) as td:
        for name in ("reference","remake"):
            src = getattr(a,name).resolve()
            start = getattr(a,name+"_start")
            dst = Path(td)/(name+".wav")
            subprocess.run(["ffmpeg","-nostdin","-v","error","-xerror","-ss",str(start),
                "-i",str(src),"-map","0:a:0","-af",f"aresample=48000,atrim=end_sample={samples}",
                "-ac","2","-c:a","pcm_f32le",str(dst)],check=True)
            length = subprocess.check_output(["ffprobe","-v","error","-select_streams","a:0",
                "-show_entries","stream=duration_ts","-of","csv=p=0",str(dst)])
            if int(length)!=samples:
                p.error(f"{name} is too short, check playback window")
        a.directory.mkdir()
        for path in Path(td).glob("*.wav"):
            path.rename(a.directory/path.name)
    print(samples,"samples per channel")

if __name__=="__main__":
    main()
