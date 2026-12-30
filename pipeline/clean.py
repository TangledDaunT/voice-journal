"""Silero VAD cleaning with cleaned->original timestamp map."""
import json,subprocess
import numpy as np, soundfile as sf, onnxruntime as ort
from .config import MODELS,CLEANED
def vad_segments(x,sr=16000,threshold=0.5):
    sess=ort.InferenceSession(str(MODELS/"silero_vad.onnx"),providers=["CPUExecutionProvider"])
    state=np.zeros((2,1,128),dtype=np.float32); ctx=np.zeros(64,dtype=np.float32); probs=[]
    for i in range(0,len(x)-512,512):
        chunk=np.concatenate([ctx,x[i:i+512]]).reshape(1,-1)
        out,state=sess.run(None,{"input":chunk,"state":state,"sr":np.array(sr,dtype=np.int64)})
        probs.append(float(out[0][0])); ctx=x[i+448:i+512]
    speech=np.array(probs)>threshold; segs=[]; i=0
    while i<len(speech):
        if speech[i]:
            j=i
            while j<len(speech) and (speech[j] or (j+20<len(speech) and speech[j:j+20].any())): j+=1
            if (j-i)*512/sr>0.3: segs.append((max(0,i*512/sr-0.15),min(len(x)/sr,j*512/sr+0.15)))
            i=j
        else: i+=1
    return segs
def clean_file(src):
    x,sr=sf.read(src); x=x.astype(np.float32)
    if x.ndim>1: x=x.mean(axis=1)
    segs=vad_segments(x,sr)
    CLEANED.mkdir(parents=True,exist_ok=True)
    stem=src.stem if hasattr(src,"stem") else str(src).split("/")[-1].rsplit(".",1)[0]
    wav=CLEANED/(stem+"-clean.wav"); mp3=CLEANED/(stem+"-clean.mp3")
    out=np.concatenate([x[int(a*sr):int(b*sr)] for a,b in segs]) if segs else np.zeros(0,dtype=np.float32)
    sf.write(wav,out,sr)
    subprocess.run(["ffmpeg","-y","-i",str(wav),"-codec:a","libmp3lame","-b:a","64k",str(mp3)],check=True,capture_output=True)
    # timestamp map: cleaned offset -> original offset
    tmap=[]; off=0.0
    for a,b in segs:
        tmap.append({"clean_start":round(off,3),"clean_end":round(off+b-a,3),"orig_start":round(a,3),"orig_end":round(b,3)}); off+=b-a
    meta={"source":str(src),"cleaned":str(mp3),"orig_seconds":len(x)/sr,"clean_seconds":len(out)/sr,"segments":tmap}
    (CLEANED/(stem+"-clean.json")).write_text(json.dumps(meta,indent=1)); return meta
