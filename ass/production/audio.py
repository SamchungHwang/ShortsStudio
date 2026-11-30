"""10장: 오디오 — 내레이션(Gemini TTS), 배경 음악(Lyria), 섞기(FFmpeg).

    # 내레이션 한 줄 (음성 생성 가이드의 Interactions 예제 꼴)
    client.interactions.create(
        model="gemini-3.8-flash-tts",
        input=[{"type": "user_input", "content": [{"type": "text", "text": "…",
                "annotations": [{"type": "speech_metadata", "style": "…"}]}]}],
        response_format={"type": "audio"},
        generation_config={"speech_config": [{"voice": "Kore"}]},
    )
    # 음악 (음악 생성 가이드의 Interactions 예제 꼴)
    client.interactions.create(model="lyria-3.5", input="…", response_format={"type": "audio"})
    base64.b64decode(interaction.output_audio.data)

공식 문서에서 확인한 것(2026-11-30): 위 요청의 꼴, 음성의 기본 출력이 WAV(audio/wav)라는 것, text 는 읽을 글 그대로이고
말투는 speech_metadata.style 에 적는다는 것, 음악의 기본 출력이 MP3 이고 클립 모델은 늘 30초라는 것, 전체 길이 곡의
길이는 프롬프트로 유도할 뿐 정할 수 없다는 것, 연주곡은 프롬프트에 "Instrumental only, no vocals." 를 적어 얻는다는 것.
확인하지 못한 것: 말하는 빠르기나 길이를 정하는 설정값(문서에 없다), 한국어 품질, lyria-3.5 가 같은 꼴을 받는가
(가이드의 예제는 lyria-3-clip-preview 와 lyria-3-pro-preview 다).
"""
from __future__ import annotations

import base64
import hashlib
import json
import subprocess
import time
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from ass.production import assembler


class AudioError(Exception):
    """소리를 만들거나 섞을 수 없다."""


class Line(BaseModel):
    """내레이션 한 줄. 장면 사양의 구간 하나에서 나온다."""
    id: str                        # serum_s01_b0
    scene_id: str
    start_s: float                 # 장면 안에서의 시작
    end_s: float
    text: str
    key: str = ""                  # 글, 목소리, 말투, 모델이 같으면 같은 값. 같으면 다시 만들지 않는다
    path: str | None = None        # 만든 음성 파일
    duration_s: float | None = None
    at_s: float | None = None      # 한 편 안에서의 시작

    @property
    def slot_s(self) -> float:
        return self.end_s - self.start_s

    @property
    def over_s(self) -> float:
        return 0.0 if self.duration_s is None else round(max(0.0, self.duration_s - self.slot_s), 2)

    @property
    def chars(self) -> int:
        return len("".join(self.text.split()))


class AudioResult(BaseModel):
    path: str
    bytes_written: int
    elapsed_s: float
    interaction_id: str | None = None
    text: str | None = None        # 음악 모델이 함께 돌려주는 글(가사, 구성)


def line_key(text: str, voice: str, style: str, model: str) -> str:
    return hashlib.sha256("\n".join((model, voice, style, text)).encode("utf-8")).hexdigest()[:12]


def narration_lines(scenes: list[Any], policy: dict[str, Any], model: str) -> list[Line]:
    voice, style = policy["voice"]["voice"], policy["voice"]["style_en"]
    lines = []
    for scene in scenes:
        for i, beat in enumerate(scene.beats):
            if beat.narration_ko:
                lines.append(Line(id=f"{scene.scene_id}_b{i}", scene_id=scene.scene_id, start_s=beat.start_s, end_s=beat.end_s,
                                  text=beat.narration_ko, key=line_key(beat.narration_ko, voice, style, model)))
    return lines


def speech_request(text: str, *, model: str, voice: str, style: str) -> dict[str, Any]:
    """text 는 읽을 글 그대로다. 말투는 글에 섞지 않고 speech_metadata.style 에 적는다."""
    if not model:
        raise ValueError("음성 모델의 ID 가 없다. configs/models.yaml 의 speech.id 를 확인한다")
    return {
        "model": model,
        "input": [{"type": "user_input", "content": [{
            "type": "text", "text": text, "annotations": [{"type": "speech_metadata", "style": style}]}]}],
        "response_format": {"type": "audio"},
        "generation_config": {"speech_config": [{"voice": voice}]},
    }


def music_prompt(policy: dict[str, Any], total_s: float) -> str:
    music = policy["music"]
    return f"{music['prompt_en'].format(seconds=round(total_s))} {music['instrumental_en']}"


def music_request(prompt: str, *, model: str) -> dict[str, Any]:
    if not model:
        raise ValueError("음악 모델의 ID 가 없다. configs/models.yaml 의 music 을 확인한다")
    return {"model": model, "input": prompt, "response_format": {"type": "audio"}}


def generate(request: dict[str, Any], output_path: Path, *, client: Any | None = None, api_version: str | None = None) -> AudioResult:
    """한 번 부르고 소리를 파일로 쓴다. 다시 시도하지 않는다."""
    if client is None:
        from ass.production.omni_client import DEFAULT_API_VERSION, make_client

        client = make_client(api_version or DEFAULT_API_VERSION)
    started = time.monotonic()
    interaction = client.interactions.create(**request)
    elapsed = round(time.monotonic() - started, 2)
    audio = getattr(interaction, "output_audio", None)
    data = getattr(audio, "data", None)
    if not data:
        raise RuntimeError("응답에 소리가 없다 (output_audio 가 비어 있다)")
    raw = base64.b64decode(data) if isinstance(data, str) else bytes(data)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_bytes(raw)
    return AudioResult(path=str(output_path), bytes_written=len(raw), elapsed_s=elapsed,
                       interaction_id=getattr(interaction, "id", None), text=getattr(interaction, "output_text", None) or None)


def duration_of(path: Path) -> float:
    """소리 파일의 길이(초). ffprobe 로 잰다."""
    result = subprocess.run([assembler._tool("ffprobe"), "-v", "error", "-show_entries", "format=duration", "-of", "json", str(path)],
                            capture_output=True, text=True)
    try:
        return round(float(json.loads(result.stdout)["format"]["duration"]), 2)
    except (ValueError, KeyError, json.JSONDecodeError):
        raise AudioError(f"{path.name}: 길이를 재지 못했다") from None


def place(lines: list[Line], offsets: dict[str, float]) -> list[Line]:
    """줄마다 한 편 안에서의 시작 시각을 정한다. 장면의 시작 + 구간의 시작."""
    for line in lines:
        if line.scene_id in offsets:
            line.at_s = round(offsets[line.scene_id] + line.start_s, 2)
    return lines


def chars_per_second(lines: list[Line]) -> float | None:
    """실제로 읽은 빠르기: 공백을 뺀 글자 수 / 음성 길이. production_spec 의 narration_max_chars_per_s 를 정하는 근거."""
    made = [l for l in lines if l.duration_s]
    seconds = sum(l.duration_s for l in made)
    return round(sum(l.chars for l in made) / seconds, 2) if seconds else None


def mix_command(video: Path, has_audio: bool, lines: list[Line], music: Path | None, out: Path, total_s: float,
                policy: dict[str, Any], recipe: dict[str, Any], ffmpeg: str = "ffmpeg") -> list[str]:
    """조립한 한 편의 그림은 그대로 두고(-c:v copy) 소리만 다시 만든다."""
    mix, audio = policy["mix"], recipe["audio"]
    placed = [l for l in lines if l.path and l.at_s is not None]
    if not placed and music is None:
        raise AudioError("섞을 소리가 없다. ass voice 나 ass music 을 먼저 실행한다")
    command = [ffmpeg, "-y", "-hide_banner", "-loglevel", "error", "-i", str(video)]
    parts, labels = [], []
    fmt = f"aresample={audio['sample_rate']},aformat=channel_layouts={audio['channel_layout']}"
    if has_audio:
        parts.append(f"[0:a]{fmt},volume={mix['scene_audio_db']}dB[s]")
        labels.append("[s]")
    for n, line in enumerate(placed, 1):
        command += ["-i", line.path]
        parts.append(f"[{n}:a]{fmt},adelay={round(line.at_s * 1000)}:all=1,volume={mix['narration_db']}dB[n{n}]")
        labels.append(f"[n{n}]")
    if music is not None:
        command += ["-i", str(music)]
        fade = float(policy["music"]["fade_out_s"])
        parts.append(f"[{len(placed) + 1}:a]{fmt},atrim=0:{total_s:g},afade=t=out:st={max(0.0, total_s - fade):g}:d={fade:g},"
                     f"volume={mix['music_db']}dB[m]")
        labels.append("[m]")
    parts.append(f"{''.join(labels)}amix=inputs={len(labels)}:duration=longest:normalize=0,atrim=0:{total_s:g}[a]")
    return command + ["-filter_complex", ";".join(parts), "-map", "0:v", "-map", "[a]", "-c:v", "copy",
                      "-c:a", audio["codec"], "-b:a", audio["bitrate"], "-movflags", "+faststart", str(out)]
