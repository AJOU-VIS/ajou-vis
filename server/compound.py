"""복합 질문(한 번에 두 가지를 묻는 질문) 분리 검색 (실험).

파일럿 피드백: "한 번에 두 가지를 물으면 느리다". 서버 코드에서 찾은 원인은 두 가지다.
  ① 재작성 관문(rewrite_gate)이 질문 전체로 검색하는데, 두 주제를 섞으면 임베딩이 뭉개져 최고 점수가 기준(τ)
     아래로 떨어진다 → 독립 질문인데도 재작성 LLM 호출(약 0.9초)이 일어난다.
  ② 한 번의 검색(상위 5개)이 두 주제를 다 덮지 못해 답이 한쪽만 하거나 보류로 샌다.
이 모듈은 질문을 두 토막으로 나눠(split) 토막마다 따로 검색하고(multi_search) 관문 점수는 토막별 점수의 최솟값으로 본다.
원칙은 rewrite_gate와 같다: 헷갈리면 나누지 않는다. 두 토막 모두 '질문처럼' 보일 때만 나눈다.

켜는 법: 환경변수 COMPOUND_SPLIT=1. 요청 본문의 compound_split(true/false)이 있으면 그 값이 우선한다(전후 비교용).
"""
from __future__ import annotations

import os
import re
from typing import Callable

MIN_PART = 6        # 공백·기호를 뺀 글자 수가 이보다 짧은 토막은 질문으로 보지 않는다
MAX_PARTS = 3
PER_PART_K = 3      # 토막마다 가져오는 검색 결과 수
CAP = 6             # 합친 뒤 남기는 최대 개수

# 질문 단어·서술어 (토막이 '무언가를 묻는 말'인지 보는 신호)
QWORDS = ("몇", "얼마", "어디", "언제", "어떻게", "어떤", "어느", "무엇", "뭐", "누구", "왜", "가능", "돼", "되나", "있어", "없어",
          "알려", "할 수", "해야", "필요", "까지", "기간", "조건", "방법", "서류", "비용", "시간", "인가", "인지")
_Q_END = re.compile(r"(야|어|까|나요|죠|니|래|요|돼|해|줘)\s*[?？]?$")

_QMARK = re.compile(r"(?<=[?？])\s+")
_AND = re.compile(r"\s+(?:그리고|그리고요|또한|또|아니면)\s+")
_LEAD = re.compile(r"^(?:그리고요?|또한|또|아니면)\s+")
_GO = re.compile(r"(?<=[가-힣])고\s+(?=\S)")


def enabled(flag: bool | None = None) -> bool:
    """요청의 compound_split 값이 있으면 그 값, 없으면 환경변수 COMPOUND_SPLIT."""
    if flag is not None:
        return bool(flag)
    return os.getenv("COMPOUND_SPLIT", "0").strip().lower() in ("1", "true", "yes", "on")


def _compact(text: str) -> str:
    return re.sub(r"[\s\W_]+", "", text)


def _looks_question(part: str, final: bool) -> bool:
    """토막이 질문처럼 보이는가. 앞 토막은 질문 단어가 있어야 하고, 마지막 토막은 질문 어미로 끝나도 된다."""
    if len(_compact(part)) < MIN_PART:
        return False
    if part.rstrip().endswith(("?", "？")) or any(w in part for w in QWORDS):
        return True
    return final and bool(_Q_END.search(part.strip()))


def _candidates(s: str) -> list[tuple[str, str]]:
    """(앞 토막, 뒤 토막) 후보를 왼쪽 경계부터 돌려준다."""
    out: list[tuple[int, str, str]] = []
    for m in _QMARK.finditer(s):
        out.append((m.start(), s[:m.start()], s[m.end():]))
    for m in _AND.finditer(s):
        out.append((m.start(), s[:m.start()], s[m.end():]))
    for m in _GO.finditer(s):
        out.append((m.start(), s[:m.end()].strip(), s[m.end():]))   # "…하고"의 '고'는 앞 토막에 남긴다
    out.sort(key=lambda x: x[0])
    return [(a.strip(), b.strip()) for _, a, b in out]


def split(utterance: str, _depth: int = 1) -> list[str]:
    """복합 질문이면 토막 목록(2~3개), 아니면 [원문]."""
    s = utterance.strip()
    for left, right in _candidates(s):
        right = _LEAD.sub("", right)
        rest = split(right, _depth + 1) if _depth < MAX_PARTS - 1 else [right]
        parts = [left] + rest
        if all(_looks_question(p, final=(i == len(parts) - 1)) for i, p in enumerate(parts)):
            return parts
        # 뒤 토막이 다시 쪼개져 검증에 실패했으면 뒤를 통째로 한 토막으로 본다
        if _looks_question(left, final=False) and _looks_question(right, final=True):
            return [left, right]
    return [s]


def is_compound(utterance: str) -> bool:
    return len(split(utterance)) > 1


def _merge(per_part: list[list]) -> list:
    """토막별 검색 결과를 합친다: 같은 문서는 높은 점수 하나만, 토막마다 최고 결과는 반드시 남기고, 점수순으로 CAP개."""
    best: dict[str, object] = {}
    keep: set[str] = set()
    for hits in per_part:
        for i, h in enumerate(hits):
            if h.text not in best or h.score > best[h.text].score:
                best[h.text] = h
            if i == 0:
                keep.add(h.text)
    ordered = sorted(best.values(), key=lambda h: -h.score)
    must = [h for h in ordered if h.text in keep]
    rest = [h for h in ordered if h.text not in keep]
    return sorted((must + rest)[:max(CAP, len(must))], key=lambda h: -h.score)


# 두 가지를 묻는 질문에 붙이는 지시 (v2): 머리말이 한 문장을 먹어 둘째 답이 문장 상한에 잘리는 것을 막는다
NOTE = ("\n\n[참고] 이 질문은 서로 다른 두 가지를 묻는다. '두 가지를 답해드릴게요' 같은 머리말 없이 첫 문장부터 "
        "바로 답하고, 두 질문 모두에 답한다. 각 질문은 한 문장으로 짧게 답한다.")
EXTRA_SENTENCES = 1   # 복합 질문은 문장 상한을 1개 늘린다 (기본 3 → 4)


def multi_search(search: Callable[..., list], parts: list[str], per: int = PER_PART_K,
                 whole: list | None = None) -> tuple[list, float]:
    """(합친 검색 결과, 관문 점수). 토막이 하나면 평소 검색과 같다.

    v2: 관문 점수 = max(원문 전체 점수, 토막별 최고 점수의 최솟값). v1은 최솟값만 써서, 짧은 토막이 전체보다 낮게 나와
    원래 건너뛰던 질문까지 재작성하게 만들었다(생략 10/24 → 6/24). 이제는 기준보다 나빠지지 않는다.
    원문 검색 결과도 합쳐 두어 검색 품질이 기준(끔)보다 떨어지지 않게 한다.
    """
    per_part = [search(p, top_k=per) for p in parts]
    tops = [max((h.score for h in hits), default=0.0) for hits in per_part]
    gate = min(tops) if tops else 0.0
    if whole:
        per_part.append(whole)
        gate = max(gate, max(h.score for h in whole))
    return _merge(per_part), gate
