"""첫 쉼표에서 TTS로 먼저 넘기기 (실험 A) — 첫 문장이 끝나기 전에 첫 덩어리를 내보낸다.

음성 파이프라인은 LLM이 보낸 글을 문장 끝(. ? !)에서 끊어 TTS에 넘긴다. 그래서 답의 첫 문장이 길면
그 문장이 끝날 때까지(측정 중앙값 약 0.46초) TTS가 시작하지 못한다. 이 모듈은 답의 **첫 절**이 쉼표로
끝나는 자리에서 쉼표를 마침표로 바꿔, 파이프라인이 그 자리에서 먼저 끊도록 한다. 한 답에 한 번만 쓴다.

규칙 (헷갈리면 바꾸지 않는다)
  - 첫 문장 안에서, 공백을 뺀 글자 수가 MIN_CHARS 이상일 때 나오는 첫 쉼표만 대상이다.
  - 쉼표 바로 앞이 숫자이거나, 바로 뒤가 공백이 아니면("1,000", "3,5") 바꾸지 않는다.
  - 첫 문장이 먼저 끝났으면 아무것도 하지 않는다.
  - 화면에 보이는 답(turns 기록)은 건드리지 않는다. 이 변환은 TTS로 가는 스트림에만 건다.
켜는 법: 환경변수 EARLY_SPLIT=1. 요청 본문의 early_split 필드(true/false)가 있으면 그 값이 우선한다(전후 비교용).
최소 글자 수: 환경변수 EARLY_SPLIT_MIN_CHARS (기본 12).
"""
from __future__ import annotations

import os
from typing import Callable, Iterable, Iterator

DEFAULT_MIN_CHARS = 12
_ENDS = ".?!。"
_COMMAS = ",，"


def enabled(request_value: bool | None = None) -> bool:
    if request_value is not None:
        return bool(request_value)
    return os.environ.get("EARLY_SPLIT", "0") == "1"


def min_chars() -> int:
    try:
        return int(os.environ.get("EARLY_SPLIT_MIN_CHARS", DEFAULT_MIN_CHARS))
    except ValueError:
        return DEFAULT_MIN_CHARS


def split_first_clause(pieces: Iterable[str], on: bool = True, min_n: int | None = None,
                       on_first_boundary: Callable[[bool], None] | None = None) -> Iterator[str]:
    """토큰 조각을 흘려보내다가 첫 절 끝 쉼표를 마침표로 바꾼다.

    on_first_boundary(split) : 첫 덩어리의 끝(첫 문장 끝 또는 앞당긴 쉼표)이 나온 순간 한 번 부른다.
    on=False 이면 글은 바꾸지 않고 첫 문장 끝 시각만 알려 준다(켠/끈 비교용 측정).
    """
    min_n = min_chars() if min_n is None else min_n
    done = False      # 첫 경계를 처리했으면 이후 조각은 그대로 통과
    count = 0         # 지금까지 나온 공백 아닌 글자 수
    last = ""         # 바로 앞 글자
    hold = False      # 쉼표를 만나 다음 글자를 기다리는 중
    for piece in pieces:
        if done:
            yield piece
            continue
        out = []
        for ch in piece:
            if done:
                out.append(ch)
                continue
            if hold:
                hold = False
                if ch.isspace():
                    out.append(". ".rstrip(" ") if ch == " " else ".")
                    out.append(ch)
                    done = True
                    if on_first_boundary:
                        on_first_boundary(True)
                    last = ch
                    continue
                out.append(",")          # 쉼표 뒤가 공백이 아니면 원래대로
                count += 1
                last = ","
            if ch in _ENDS:
                out.append(ch)
                done = True
                if on_first_boundary:
                    on_first_boundary(False)
                continue
            if on and ch in _COMMAS and count >= min_n and not last.isdigit():
                hold = True
                continue
            out.append(ch)
            if not ch.isspace():
                count += 1
            last = ch
        if out:
            yield "".join(out)
    if hold:
        yield ","
