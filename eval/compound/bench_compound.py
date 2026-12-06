"""복합 질문 분리 검색(COMPOUND_SPLIT) 전후 비교: 끔/켬을 질문마다 번갈아 보낸다 (음성 필요 없음).

측정: 요청→첫 덩어리(첫 문장 끝), 전체 시간, 재작성 생략 여부(X-Rewrite-Skip 헤더), 답이 두 사실을 모두 담았는가(키워드 대조, 1차 선별).
--history를 주면 앞에 한 턴의 대화 기록을 붙여 재작성 관문이 실제로 켜지는 상황(파일럿 때와 같은 대화 중)을 만든다.
서버는 REWRITE_GATE=1 로 띄운다. Claude API를 실제로 호출한다 (질문 N개 x 2설정 x repeat).

  python eval/compound/make_pairs.py bank.csv --n 12 --out eval/compound/pairs.json
  python eval/compound/bench_compound.py --url http://127.0.0.1:8100/v1/chat/completions --history --repeat 2 --out compound_result.json
"""
from __future__ import annotations
import argparse, json, re, statistics, time, urllib.request
from pathlib import Path

END = re.compile(r"[.?!。](?=\s|$)")
STOP = {"그리고", "또는", "경우", "있다", "한다", "된다", "이상", "이하", "때문에", "또는"}
HIST = [{"role": "user", "content": "휴학은 어떻게 신청해?"},
        {"role": "assistant", "content": "포탈의 학적 메뉴에서 휴학 신청을 하면 돼요."}]


def ask(url, messages, flag, timeout=60.0):
    body = {"model": "ajou-vis", "stream": True, "compound_split": flag, "messages": messages}
    req = urllib.request.Request(url, data=json.dumps(body).encode("utf-8"), headers={"Content-Type": "application/json"})
    t0 = time.perf_counter(); chunk = None; text = ""
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        skip = resp.headers.get("X-Rewrite-Skip", "0") == "1"
        for raw in resp:
            line = raw.decode("utf-8", "replace").strip()
            if not line.startswith("data:"): continue
            d = line[5:].strip()
            if d == "[DONE]": break
            try: delta = json.loads(d)["choices"][0]["delta"].get("content") or ""
            except (KeyError, IndexError, ValueError): continue
            text += delta
            if chunk is None and END.search(text): chunk = time.perf_counter() - t0
    total = time.perf_counter() - t0
    return {"chunk": chunk if chunk is not None else total, "total": total, "skip": skip, "text": text}


def covered(fact, text):
    toks = [t for t in re.findall(r"\d[\d.,]*|[가-힣A-Za-z]{2,}", fact) if t not in STOP]
    if not toks: return False
    nums = [t for t in toks if t[0].isdigit()]
    use = nums or toks
    return sum(t in text for t in use) / len(use) >= 0.5


def med(xs):
    xs = [x for x in xs if x is not None]
    return statistics.median(xs) if xs else None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://127.0.0.1:8100/v1/chat/completions")
    ap.add_argument("--pairs", default=str(Path(__file__).with_name("pairs.json")))
    ap.add_argument("--history", action="store_true"); ap.add_argument("--repeat", type=int, default=1)
    ap.add_argument("--warmup", type=int, default=2); ap.add_argument("--out")
    ap.add_argument("--review", default="review_compound.txt")
    a = ap.parse_args()
    pairs = json.loads(Path(a.pairs).read_text(encoding="utf-8"))
    mk = lambda q: (HIST if a.history else []) + [{"role": "user", "content": q}]
    for p in pairs[:a.warmup]: ask(a.url, mk(p["question"]), False)
    rows, k = [], 0
    for rep in range(a.repeat):
        for p in pairs:
            order = (False, True) if k % 2 == 0 else (True, False); k += 1
            r = {"id": p["id"], "rep": rep, "question": p["question"]}
            for f in order:
                try:
                    o = ask(a.url, mk(p["question"]), f)
                    o["cov"] = [covered(x, o["text"]) for x in p["facts"]]
                except Exception as e:
                    o = {"chunk": None, "total": None, "skip": False, "text": f"(오류 {type(e).__name__})", "cov": [False, False]}
                r["on" if f else "off"] = o
            rows.append(r)
            print(f"  {p['id']} 끔 {r['off']['chunk'] or 0:.2f}s 생략={r['off']['skip']} 덮음={sum(r['off']['cov'])}/2 | 켬 {r['on']['chunk'] or 0:.2f}s 생략={r['on']['skip']} 덮음={sum(r['on']['cov'])}/2")
    ok = [r for r in rows if r["off"]["chunk"] and r["on"]["chunk"]]
    print("\n=== 복합 질문 전후 (중앙값) ===")
    for lab, key in (("요청→첫 덩어리(초)", "chunk"), ("전체 시간(초)", "total")):
        x, y = med([r["off"][key] for r in ok]), med([r["on"][key] for r in ok])
        print(f"{lab:<18} 끔 {x:.2f} → 켬 {y:.2f}  ({y - x:+.2f})")
    n = len(ok)
    print(f"재작성 생략 비율     끔 {sum(r['off']['skip'] for r in ok)}/{n} → 켬 {sum(r['on']['skip'] for r in ok)}/{n}")
    print(f"두 사실 모두 담김    끔 {sum(all(r['off']['cov']) for r in ok)}/{n} → 켬 {sum(all(r['on']['cov']) for r in ok)}/{n}  (키워드 대조라 1차 선별, 아래 파일로 눈 확인)")
    print(f"켬이 0.2초 넘게 빠른 질문: {sum(r['on']['chunk'] < r['off']['chunk'] - 0.2 for r in ok)}/{n}")
    lines = ["# 눈 확인용: 끔/켬 답변을 나란히 본다. 두 질문 모두에 답했는지, 틀린 사실이 없는지.", ""]
    for r in rows:
        lines += [f"[{r['id']}] {r['question']}", f"  끔: {r['off']['text'][:200]}", f"  켬: {r['on']['text'][:200]}", ""]
    Path(a.review).write_text("\n".join(lines), encoding="utf-8")
    if a.out: Path(a.out).write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding="utf-8")
    print("저장:", a.review, a.out or "")


if __name__ == "__main__":
    main()
