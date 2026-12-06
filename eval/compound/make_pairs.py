"""질문 은행(CSV)에서 복합 질문 쌍을 만든다: 같은 영역의 한국어 '일반' 질문 두 개를 '그리고'로 잇는다.
각 쌍에는 두 질문의 '핵심 사실'을 같이 담는다. 사용: python make_pairs.py bank.csv --n 12 --out pairs.json
"""
import argparse, csv, json, random

ap = argparse.ArgumentParser()
ap.add_argument("csv"); ap.add_argument("--n", type=int, default=12); ap.add_argument("--out", default="pairs.json")
ap.add_argument("--seed", type=int, default=7)
a = ap.parse_args()
rows = [r for r in csv.DictReader(open(a.csv, encoding="utf-8-sig"))
        if r["언어"] == "ko" and r["유형"] == "일반" and r["질문"].strip().endswith("?")
        and 8 <= len(r["질문"]) <= 40 and r["기대 정답·핵심 사실"].strip()]
random.seed(a.seed)
by = {}
for r in rows:
    by.setdefault(r["영역"], []).append(r)
pairs = []
areas = sorted(by)
while len(pairs) < a.n and any(len(v) >= 2 for v in by.values()):
    for ar in areas:
        v = by[ar]
        if len(v) >= 2 and len(pairs) < a.n:
            x, y = random.sample(v, 2)
            v.remove(x); v.remove(y)
            pairs.append({"id": f"C{len(pairs)+1:02d}", "area": ar,
                          "question": f"{x['질문'].strip()} 그리고 {y['질문'].strip()}",
                          "facts": [x["기대 정답·핵심 사실"], y["기대 정답·핵심 사실"]],
                          "single": [x["질문"], y["질문"]]})
json.dump(pairs, open(a.out, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
for p in pairs: print(p["id"], p["question"])
