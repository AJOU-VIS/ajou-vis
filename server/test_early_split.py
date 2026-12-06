"""early_split 시험 (모델·서버 불필요). 실행: python3 server/test_early_split.py"""
import early_split as es

fails = 0
def check(name, ok):
    global fails
    print(("ok   " if ok else "FAIL ") + name)
    fails += 0 if ok else 1

def run(pieces, min_n=6, on=True):
    events = []
    out = "".join(es.split_first_clause(pieces, on=on, min_n=min_n, on_first_boundary=events.append))
    return out, events

out, ev = run(["휴학은 일반휴학과 군휴학이 있고, ", "일반휴학은 한 번에 1년이에요."])
check("첫 쉼표를 마침표로 바꾼다", out == "휴학은 일반휴학과 군휴학이 있고. 일반휴학은 한 번에 1년이에요." and ev == [True])

out, ev = run(list("휴학은 일반휴학과 군휴학이 있고, 일반휴학은 한 번에 1년이에요."))
check("글자 단위 스트림에서도 같다", out == "휴학은 일반휴학과 군휴학이 있고. 일반휴학은 한 번에 1년이에요.")

out, ev = run(["학점은 총 140학점이에요. 다만, 학과마다 달라요."])
check("첫 문장이 먼저 끝나면 바꾸지 않는다", out == "학점은 총 140학점이에요. 다만, 학과마다 달라요." and ev == [False])

out, ev = run(["수업료는 1,000원이고, 나머지는 따로 내요."])
check("숫자 사이 쉼표는 바꾸지 않고 뒤 쉼표는 바꾼다", out == "수업료는 1,000원이고. 나머지는 따로 내요." and ev == [True])

out, ev = run(["그럼, 이건 짧아요."], min_n=6)
check("최소 글자 수 미만이면 바꾸지 않는다", out == "그럼, 이건 짧아요.")

out, ev = run(["일정은 3,5월 두 번이에요."], min_n=2)
check("쉼표 뒤가 공백이 아니면 바꾸지 않는다", out == "일정은 3,5월 두 번이에요.")

out, ev = run(["길게 이어지는 문장이 끝나고,"], min_n=6)
check("스트림이 쉼표에서 끝나면 쉼표를 그대로 낸다", out == "길게 이어지는 문장이 끝나고,")

out, ev = run(["a b c, d e."], on=False)
check("꺼져 있으면 그대로 통과하고 첫 문장 끝만 알린다", out == "a b c, d e." and ev == [False])

out, ev = run(["Applications open in March, and close in April."], min_n=10)
check("영어도 같은 규칙", out == "Applications open in March. and close in April.")

check("환경변수 기본값은 꺼짐", es.enabled(None) is False and es.enabled(True) is True)
raise SystemExit(1 if fails else 0)
