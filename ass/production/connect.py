"""9장: 장면 연결과 연장.

연결: 앞 장면의 마지막 프레임을 뽑아 다음 장면의 첫 프레임으로 쓴다 (첫 프레임 모드, 7장).
연장: 생성한 영상의 interaction id 를 가리켜 뒤를 3~10초 이어 붙인다 (previous_interaction_id).

네트워크를 쓰지 않는다. 호출은 cli 의 render 가 한다.
"""
from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any

from ass.production import assembler


class ConnectError(Exception):
    """연결하거나 연장할 수 없다."""


def parse_from(text: str) -> tuple[int, str | None]:
    """"1" → (1, None), "1=20261128-102620" → (1, "20261128-102620")."""
    head, _, run = text.strip().partition("=")
    if not head.isdigit() or int(head) < 1:
        raise ConnectError(f"장면 번호로 적는다: 1 또는 1=<run_id>. 받은 것: {text}")
    return int(head), (run.strip() or None)


def last_frame_command(video: Path, out: Path, ffmpeg: str = "ffmpeg") -> list[str]:
    """끝에서 1초를 읽으며 같은 파일에 덮어쓴다. 남는 것이 마지막 프레임이다."""
    return [ffmpeg, "-y", "-v", "error", "-sseof", "-1", "-i", str(video), "-update", "1", "-q:v", "2", str(out)]


def extract_last_frame(video: Path, out: Path) -> Path:
    out.parent.mkdir(parents=True, exist_ok=True)
    result = subprocess.run(last_frame_command(video, out, assembler._tool("ffmpeg")), capture_output=True, text=True)
    if result.returncode != 0 or not out.is_file():
        raise ConnectError(f"{video.name}: 마지막 프레임을 뽑지 못했다 — {result.stderr.strip().splitlines()[-1:]}")
    return out


def extend_prompt(policy: dict[str, Any], extra: str | None = None) -> str:
    """연장 요청의 글. 정책의 기본 줄 뒤에 사람이 적은 말을 붙인다."""
    lines = [policy["extend"]["prompt_en"].strip()]
    if extra and extra.strip():
        lines.append(extra.strip())
    return "\n".join(lines)


def check_seconds(seconds: int, policy: dict[str, Any]) -> None:
    low, high = policy["extend"]["min_s"], policy["extend"]["max_s"]
    if not low <= seconds <= high:
        raise ConnectError(f"연장은 한 번에 {low}~{high}초다: {seconds}")
