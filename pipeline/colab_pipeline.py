"""Google Colab pipeline (run in Colab, GPU): big Whisper + pyannote + 7B understanding.
Usage in Colab:  !python colab_pipeline.py cleaned.mp3 esp32_events.json
Models: whisper large-v3 (faster-whisper), pyannote/speaker-diarization-3.1,
Qwen/Qwen2.5-7B-Instruct for correction + day understanding with ESP32 context.
Why Colab: large-v3 + 7B do not fit HP i3/7.7GB. Diarization embeddings stay local
(sherpa-onnx) so speaker identity is persistent; Colab only refines.
"""
import json,sys
def main(audio,events_json):
    from faster_whisper import WhisperModel
    model=WhisperModel("large-v3",device="cuda",compute_type="float16")
    segs,info=model.transcribe(audio,beam_size=5,word_timestamps=True,condition_on_previous_text=False)
    lines=[{"start":s.start,"end":s.end,"text":s.text.strip()} for s in segs]
    events=json.load(open(events_json))
    from transformers import pipeline
    llm=pipeline("text-generation",model="Qwen/Qwen2.5-7B-Instruct",device_map="auto",torch_dtype="auto")
    prompt=("You are analysing one day of a voice journal. Transcript with timestamps:\n"
        +json.dumps(lines,ensure_ascii=False)+"\nESP32 events (cigarettes, sleep, light, motion):\n"
        +json.dumps(events,ensure_ascii=False)
        +"\nTasks: 1) correct unclear words using room context, mark corrections; "
          "2) timeline of what was happening; 3) cigarette count with times; "
          "4) sleep/wake times; 5) who was present; 6) summary and notable moments.")
    print(llm(prompt,max_new_tokens=2000)[0]["generated_text"])
    json.dump(lines,open("transcript-large.json","w"),ensure_ascii=False,indent=1)
if __name__=="__main__": main(sys.argv[1],sys.argv[2])
