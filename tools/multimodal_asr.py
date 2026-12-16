"""Isolated offline ASR worker; dependencies and models are external to the exe."""
from __future__ import annotations

import argparse
import json
import math
import os
from pathlib import Path
import sys


def main() -> dict:
    parser = argparse.ArgumentParser()
    parser.add_argument("--audio", required=True)
    parser.add_argument("--model", required=True)
    parser.add_argument("--language", default="zh")
    args = parser.parse_args()
    os.environ["HF_HUB_OFFLINE"] = "1"
    os.environ["TRANSFORMERS_OFFLINE"] = "1"
    os.environ["HF_HUB_DISABLE_TELEMETRY"] = "1"
    model_path = Path(args.model).resolve(strict=True)
    audio = Path(args.audio).resolve(strict=True)
    if not (model_path / "model.bin").is_file():
        return {"status": "unavailable", "error": "offline_model_missing"}
    from faster_whisper import WhisperModel
    model = WhisperModel(str(model_path), device="cpu", compute_type="int8", cpu_threads=4,
                         local_files_only=True, num_workers=1)
    segments, info = model.transcribe(str(audio), language=args.language or None, beam_size=3,
                                      vad_filter=True, condition_on_previous_text=False)
    rows = [{"start": segment.start, "end": segment.end, "text": segment.text.strip(),
             "confidence": min(1.0, math.exp(segment.avg_logprob)), "avg_logprob": segment.avg_logprob,
             "no_speech_probability": segment.no_speech_prob} for segment in segments]
    return {"status": "ready", "text": "".join(row["text"] for row in rows), "segments": rows,
            "language": info.language, "language_probability": info.language_probability,
            "engine": "faster_whisper_base", "confidence_kind": "exp_avg_token_logprob_not_accuracy"}


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    try:
        result = main()
    except Exception as error:
        result = {"status": "error", "error": type(error).__name__}
    print(json.dumps(result, ensure_ascii=False))
