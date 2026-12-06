"""compound.py 점검 (검색 DB 없이). 실행: python server/test_compound.py"""
import os
import sys
from dataclasses import dataclass

sys.path.insert(0, os.path.dirname(__file__))
import compound as C


@dataclass
class H:
    text: str
    score: float


def check(name, cond):
    print(("통과 " if cond else "실패 ") + name)
    if not cond:
        global FAIL
        FAIL += 1


FAIL = 0
POS = [
    ("헬스장 몇 시까지 하고 한 달 이용료는 얼마야?", 2),
    ("학사경고는 평점이 몇 미만이면 받고 몇 번 받으면 제적돼?", 2),
    ("육아휴학은 최대 얼마나 하고 군대 때문에 휴학한 기간은 휴학 4년에 포함돼?", 2),
    ("광교중앙역에서 학교버스 어디서 타고 수원역 첫차는 몇 시야?", 2),
    ("졸업하려면 평점이 몇 이상이어야 해? 그리고 학부는 몇 년 다녀야 졸업해?", 2),
    ("아파서 휴학하려면 어떤 서류가 필요하고 휴학 신청은 어디서 해?", 2),
    ("무인카페는 어디 있어? 코너스톤은 어디 있어?", 2),
    ("교환학생 담당 부서는 어디고 또 어학연수생은 어디서 관리해?", 2),
]
NEG = [
    "학사경고는 평점이 몇 미만이면 받아?",             # 단일
    "휴학하고 복학하려면 어떻게 해?",                  # 동사 두 개지만 질문은 하나
    "아르바이트 하고 있는데 장학금 받을 수 있어?",      # 앞 토막은 질문이 아님
    "그럼 복학은?",                                    # 짧은 꼬리질문
    "예고 없이 휴학해도 돼?",                          # '고' 뒤에 공백이 없거나 질문 아님
    "What GPA puts me on academic warning?",
]
for q, n in POS:
    got = C.split(q)
    check(f"나눔 {n}토막: {q} -> {got}", len(got) == n)
for q in NEG:
    got = C.split(q)
    check(f"안 나눔: {q} -> {got}", len(got) == 1)

check("앞 토막 '고' 유지", C.split("헬스장 몇 시까지 하고 한 달 이용료는 얼마야?")[0].endswith("하고"))
check("그리고 접속어는 토막에서 빠짐", all("그리고" not in p for p in C.split("졸업하려면 평점이 몇 이상이어야 해? 그리고 학부는 몇 년 다녀야 졸업해?")))
check("환경변수 기본 꺼짐", not C.enabled(None))
check("요청 값 우선", C.enabled(True) and not C.enabled(False))

# 합치기: 두 토막이 각자 다른 문서를 찾아도 둘 다 남는지
DB = {"헬스": [H("헬스장 07~22시", 0.83), H("체육관 안내", 0.6)],
      "이용료": [H("체력단련실 월 20,000원", 0.8), H("헬스장 07~22시", 0.7)]}
def fake_search(q, top_k=5):
    for k, v in DB.items():
        if k in q:
            return v[:top_k]
    return []
hits, mn = C.multi_search(fake_search, ["헬스장 몇 시까지 하고", "한 달 이용료는 얼마야?"])
texts = [h.text for h in hits]
check("두 토막 문서가 모두 남음", "헬스장 07~22시" in texts and "체력단련실 월 20,000원" in texts)
check("같은 문서는 한 번만", len(texts) == len(set(texts)))
check("점수는 토막별 최고의 최솟값", abs(mn - 0.8) < 1e-9)
# 한 토막이 낮으면 관문 점수가 낮아져 재작성으로 간다 (헷갈리면 재작성)
DB["이용료"] = [H("무관한 문서", 0.4)]
_, mn2 = C.multi_search(fake_search, ["헬스장 몇 시까지 하고", "한 달 이용료는 얼마야?"])
check("한 토막이 낮으면 최솟값이 낮음", abs(mn2 - 0.4) < 1e-9)

# v2: 원문 전체 점수가 더 높으면 관문 점수는 그 값 이상 (원래 건너뛰던 질문을 더 재작성하지 않는다)
hits3, g3 = C.multi_search(fake_search, ["헬스장 몇 시까지 하고", "한 달 이용료는 얼마야?"], whole=[H("전체 검색 문서", 0.78)])
check("관문 점수 = max(전체, 토막 최솟값)", abs(g3 - 0.78) < 1e-9)
check("원문 검색 결과도 합쳐짐", "전체 검색 문서" in [h.text for h in hits3])
check("머리말 금지 지시문", "머리말" in C.NOTE and C.EXTRA_SENTENCES == 1)

print("\n실패 없음" if not FAIL else f"\n실패 {FAIL}개")
sys.exit(1 if FAIL else 0)
