"""Report transient candidates and partials, not guessed notes, for a short excerpt."""
import argparse
import csv
import math
from pathlib import Path
import subprocess
import numpy as np

def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("audio",type=Path)
    p.add_argument("start",type=float)
    p.add_argument("seconds",type=float)
    p.add_argument("output",type=Path)
    p.add_argument("--channel",choices=("mid","side","left","right"),default="mid")
    p.add_argument("--window-ms",type=int,default=120)
    a=p.parse_args()
    if not (0<=a.start<math.inf and 0<a.seconds<=120 and 20<=a.window_ms<=1000):
        p.error("use a nonnegative start, up to 120 seconds, window 20–1000 ms")
    raw=subprocess.check_output(["ffmpeg","-v","error","-nostdin","-xerror","-ss",str(a.start),
        "-i",str(a.audio.resolve()),"-map","0:a:0","-t",str(a.seconds),"-ar","24000",
        "-ac","2","-f","f32le","-"])
    l,r=np.frombuffer(raw,dtype="<f4").reshape(-1,2).T
    x={"left":l,"right":r,"mid":(l+r)/2,"side":(l-r)/2}[a.channel]
    n=24*a.window_ms
    if len(x)<n or len(x)<round(a.seconds*24000)-1:
        p.error("short excerpt or unexpected end of audio")
    win=np.hanning(n)
    size=1<<(2*n-1).bit_length()
    prev=None
    with a.output.open("x",newline="") as f:
        out=csv.writer(f)
        out.writerow(["center_s","rms_dbfs","positive_flux","peaks_hz_by_strength"])
        for i in range(0,len(x)-n+1,240):
            clip=x[i:i+n]
            amp=abs(np.fft.rfft(clip*win,size))
            peaks=np.flatnonzero((amp[1:-1]>amp[:-2]) & (amp[1:-1]>=amp[2:]))+1
            peaks=peaks[(peaks*24000/size>=25)&(amp[peaks]>max(amp.max()*.01,1e-7))]
            peaks=peaks[np.argsort(-amp[peaks])[:10]]
            flux="" if prev is None else round(float(np.maximum(amp-prev,0).sum()/size),6)
            prev=amp
            rms=10*math.log10(max(float(np.mean(clip**2)),1e-16))
            out.writerow([round(a.start+(i+n/2)/24000,6),round(rms,2),flux,
                          " ".join(f"{k*24000/size:.2f}" for k in peaks)])
if __name__=="__main__":
    main()
