"""Local voice enrollment storage and CLI."""
import argparse
import hashlib
import json
import math
import os
import subprocess
import sys
import tempfile
from datetime import datetime
from pathlib import Path

import numpy as np

from .config import DATA, ENROLLMENT
from .speakers import cosine_similarity

EXPECTED_PEOPLE = ("Shreyansh", "Shivangi")
TARGET_SECONDS = 90
STORE = ENROLLMENT


def _normalized(embedding):
    vector = np.asarray(embedding, dtype=np.float64).reshape(-1)
    norm = float(np.linalg.norm(vector))
    if not vector.size or not math.isfinite(norm) or norm <= 1e-12:
        raise ValueError("embedding must be a non-zero finite vector")
    return (vector / norm).tolist()


def load_enrollment():
    path = Path(STORE)
    if not path.exists():
        return {"people": {}, "renames": []}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise ValueError(f"Cannot read enrollment store {path}: {error}") from error
    if not isinstance(data, dict) or not isinstance(data.get("people", {}), dict):
        raise ValueError(f"Invalid enrollment store: {path}")
    data.setdefault("people", {})
    data.setdefault("renames", [])
    return data


def save_enrollment(data):
    path = Path(STORE)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp",
                                     dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as output:
            json.dump(data, output, ensure_ascii=False, indent=2)
            output.write("\n")
            output.flush()
            os.fsync(output.fileno())
        os.replace(temporary, path)
    except BaseException:
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass
        raise


def enroll(name, embedding, seconds, source="file"):
    name = str(name).strip()
    seconds = float(seconds)
    if not name or not math.isfinite(seconds) or seconds <= 0:
        raise ValueError("name and positive finite enrollment duration are required")
    vector = _normalized(embedding)
    source_path = Path(source)
    if source_path.is_file():
        digest = hashlib.sha256()
        with source_path.open("rb") as source_file:
            for block in iter(lambda: source_file.read(1024 * 1024), b""):
                digest.update(block)
        source_hash = digest.hexdigest()
    else:
        payload = json.dumps(
            [str(source), round(seconds, 3), vector], separators=(",", ":")
        ).encode("utf-8")
        source_hash = hashlib.sha256(payload).hexdigest()

    record = {
        "name": name,
        "embedding": vector,
        "enrolled_seconds": seconds,
        "source": str(source),
        "updated_at": datetime.now().astimezone().isoformat(),
        "samples": 1,
        "source_hashes": [source_hash],
        "role": "enrolled_main" if name in EXPECTED_PEOPLE else "enrolled_guest",
    }
    data = load_enrollment()
    prior = data["people"].get(name)
    if prior and prior.get("embedding"):
        if source_hash in prior.get("source_hashes", []):
            return prior
        previous = _normalized(prior["embedding"])
        count = max(1, int(prior.get("samples", 1)))
        vector = _normalized(np.asarray(previous) * count + np.asarray(record["embedding"]))
        record["embedding"] = vector
        record["enrolled_seconds"] += float(prior.get("enrolled_seconds", 0))
        record["samples"] = count + 1
        record["source_hashes"] = [*prior.get("source_hashes", []), source_hash]
    data["people"][name] = record
    save_enrollment(data)
    return record


def enrollment_status():
    people = load_enrollment()["people"]
    names = list(EXPECTED_PEOPLE) + sorted(
        name for name in people if name not in EXPECTED_PEOPLE
    )
    return [{
        "name": name,
        "enrolled": name in people,
        "seconds": round(float(people.get(name, {}).get("enrolled_seconds", 0)), 2),
        "target_seconds": TARGET_SECONDS,
        "complete": float(people.get(name, {}).get("enrolled_seconds", 0)) >= TARGET_SECONDS,
    } for name in names]


def identify(embedding, threshold=0.62):
    vector = _normalized(embedding)
    candidates = []
    for name, person in load_enrollment()["people"].items():
        score = cosine_similarity(vector, person["embedding"])
        candidates.append((score, name))
    if not candidates:
        return None
    similarity, name = max(candidates, key=lambda item: (item[0], item[1]))
    if similarity < threshold:
        return None
    return {"name": name, "similarity": float(similarity)}


def identify_main(embedding, threshold=0.62, margin=0.08):
    """Identify only after both expected household voices have full calibration."""
    people = load_enrollment()["people"]
    if any(
        name not in people
        or float(people[name].get("enrolled_seconds", 0)) < TARGET_SECONDS
        for name in EXPECTED_PEOPLE
    ):
        return None
    vector = _normalized(embedding)
    candidates = sorted(
        ((cosine_similarity(vector, people[name]["embedding"]), name)
         for name in EXPECTED_PEOPLE),
        key=lambda item: (-item[0], item[1]),
    )
    best, second = candidates
    if best[0] < threshold or best[0] - second[0] < margin:
        return None
    return {"name": best[1], "similarity": float(best[0])}


def rename(old, new):
    old, new = str(old).strip(), str(new).strip()
    if not old or not new:
        raise ValueError("old and new names are required")
    data = load_enrollment()
    if old not in data["people"]:
        raise ValueError(f"No enrollment exists for {old!r}")
    if new in data["people"] and new != old:
        raise ValueError(f"Enrollment already exists for {new!r}")
    person = data["people"].pop(old)
    person["name"] = new
    person["updated_at"] = datetime.now().astimezone().isoformat()
    data["people"][new] = person
    data.setdefault("renames", []).append({
        "old": old, "new": new, "updated_at": person["updated_at"],
    })
    save_enrollment(data)
    return person


def extract_embedding(wav_path):
    import soundfile as sf
    from .diarize import _embedding

    audio, sample_rate = sf.read(wav_path, dtype="float32")
    if audio.ndim > 1:
        audio = audio.mean(axis=1)
    if len(audio) < sample_rate:
        raise ValueError("WAV must contain at least one second of audio")
    return _embedding(audio, sample_rate)


def _file_duration(wav_path):
    import soundfile as sf

    info = sf.info(wav_path)
    if info.format != "WAV":
        raise ValueError("enroll-file requires a WAV recording")
    return info.duration


def _record(name, seconds, device=None):
    destination = DATA / "enrollment"
    destination.mkdir(parents=True, exist_ok=True)
    safe_name = "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in name)
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    wav_path = destination / f"{safe_name}-{timestamp}.wav"
    command = ["arecord", "-q", "-f", "S16_LE", "-r", "16000", "-c", "1",
               "-d", str(seconds)]
    if device:
        command.extend(["-D", device])
    command.append(str(wav_path))
    print("Record in a quiet room, in your normal voice. Read, count, or chat using "
          "a Hindi+English mix; avoid music and other speakers.")
    try:
        subprocess.run(command, check=True, capture_output=True, text=True)
    except FileNotFoundError as error:
        raise RuntimeError("arecord is not installed; install ALSA utilities to record enrollment") from error
    except subprocess.CalledProcessError as error:
        detail = (error.stderr or "").strip()
        raise RuntimeError(f"arecord failed: {detail or 'recording could not be completed'}") from error
    print(f"Recorded {wav_path}; enrolling the captured voice.")
    _enroll_file(name, wav_path, allow_short=True)


def _enroll_file(name, wav_path, allow_short=False):
    seconds = _file_duration(wav_path)
    if seconds < 60 and not allow_short:
        raise ValueError(
            f"Recording is {seconds:.1f}s; at least 60s is required. "
            "Use --allow-short to override; aim for 90s of clean speech."
        )
    print(f"Using {seconds:.1f}s from {wav_path}; target is {TARGET_SECONDS}s "
          "of clean speech.")
    enroll(name, extract_embedding(wav_path), seconds, source=str(wav_path))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("status")
    file_parser = commands.add_parser("enroll-file")
    file_parser.add_argument("name")
    file_parser.add_argument("wav")
    file_parser.add_argument("--allow-short", action="store_true")
    record_parser = commands.add_parser("record")
    record_parser.add_argument("name")
    record_parser.add_argument("--seconds", type=int, default=TARGET_SECONDS)
    record_parser.add_argument("--device")
    rename_parser = commands.add_parser("rename")
    rename_parser.add_argument("old")
    rename_parser.add_argument("new")
    identify_parser = commands.add_parser("identify-file")
    identify_parser.add_argument("wav")
    args = parser.parse_args(argv)
    try:
        if args.command == "status":
            print(json.dumps(enrollment_status(), indent=2))
        elif args.command == "enroll-file":
            _enroll_file(args.name, args.wav, args.allow_short)
            print(f"Enrolled {args.name}.")
        elif args.command == "record":
            if args.seconds <= 0:
                raise ValueError("--seconds must be positive")
            _record(args.name, args.seconds, args.device)
        elif args.command == "rename":
            rename(args.old, args.new)
            print(f"Renamed enrollment {args.old} to {args.new}.")
        elif args.command == "identify-file":
            result = identify(extract_embedding(args.wav))
            print(json.dumps(result, ensure_ascii=False))
    except (OSError, RuntimeError, ValueError) as error:
        print(f"ERROR: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
