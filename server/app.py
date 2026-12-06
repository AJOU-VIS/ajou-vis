"""AJOU-VIS RAG 서버 — OpenAI 호환 /v1/chat/completions.

speech-to-speech 파이프라인의 chat-completions 백엔드가 이 서버를 가리키면
파이프라인 수정 없이 RAG가 연결된다. 흐름: rewrite → search → gate →
user_turn 조립 → 상위 LLM 호출 (docs/prompt_design.md 계약 ①~④).

스트리밍(SSE)을 지원한다 — 파이프라인이 stream=True로 호출하면 답변 토큰이
생성되는 대로 내려보내 TTS가 첫 문장부터 합성을 시작할 수 있다.
"""
from __future__ import annotations

import json
import time
import uuid
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()  # gate/llm이 import 시점에 환경변수를 읽으므로 먼저 로드

from fastapi import FastAPI
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

import crisis
import gate
import early_split
import latency_log
import llm
import prompts_loader
import compound
import rewrite_gate
import rewriter
import sentence_limit
import smalltalk
import realtime
import turns
from rag import ChromaRetriever, StubRetriever, format_context

app = FastAPI(title="AJOU-VIS RAG Server")

# corpus/chroma_db가 구축되어 있으면 실제 검색, 없으면 스텁(전부 보류 응답)
_CHROMA_DIR = Path(__file__).resolve().parent.parent / "corpus" / "chroma_db"
retriever = ChromaRetriever(_CHROMA_DIR) if _CHROMA_DIR.exists() else StubRetriever()

MAX_HISTORY_TURNS = 3  # 계약 ④: 최근 2~3턴만


class Message(BaseModel):
    role: str
    content: str


class ChatRequest(BaseModel):
    model: str = "ajou-vis"
    messages: list[Message]
    max_tokens: int | None = None
    temperature: float | None = None  # 무시 (상위 LLM이 미지원)
    stream: bool = False
    rewrite_gate: bool | None = None  # 실험: 재작성 우회 관문을 요청 단위로 켜고 끔 (없으면 환경변수 REWRITE_GATE)
    rewrite_gate_tau: float | None = None  # 실험: 이 요청에서만 기준 점수(τ)를 바꿔 본다 (없으면 환경변수 REWRITE_GATE_TAU)
    compound_split: bool | None = None  # 실험: 한 번에 두 가지를 묻는 질문을 나눠 검색하기를 요청 단위로 켜고 끔 (없으면 환경변수 COMPOUND_SPLIT)
    early_split: bool | None = None  # 실험: 첫 쉼표에서 TTS로 먼저 넘기기를 요청 단위로 켜고 끔 (없으면 환경변수 EARLY_SPLIT)


def _split_request(messages: list[Message]) -> tuple[str, str]:
    """요청 메시지에서 (최근 대화기록, 현재 발화)를 뽑는다.

    파이프라인이 보내는 system 메시지는 무시한다 — 시스템 프롬프트는
    이 서버가 system_ko/en.md로 관리한다(계약 ③).
    """
    turns = [m for m in messages if m.role in ("user", "assistant")]
    if not turns or turns[-1].role != "user":
        return "", ""
    current = turns[-1].content
    recent = turns[:-1][-(MAX_HISTORY_TURNS * 2):]
    label = {"user": "사용자", "assistant": "치토"}
    history = "\n".join(f"{label[m.role]}: {m.content}" for m in recent)
    return history, current


# ── OpenAI 형식 응답 (비스트리밍 / SSE 청크) ──────────────────────────

def _openai_response(text: str, model: str) -> dict:
    return {
        "id": f"chatcmpl-{uuid.uuid4().hex[:24]}",
        "object": "chat.completion",
        "created": int(time.time()),
        "model": model,
        "choices": [{
            "index": 0,
            "message": {"role": "assistant", "content": text},
            "finish_reason": "stop",
        }],
    }


def _sse_chunk(id_: str, model: str, delta: dict, finish: str | None = None) -> str:
    payload = {
        "id": id_,
        "object": "chat.completion.chunk",
        "created": int(time.time()),
        "model": model,
        "choices": [{"index": 0, "delta": delta, "finish_reason": finish}],
    }
    return "data: " + json.dumps(payload, ensure_ascii=False) + "\n\n"


def _stream_pieces(pieces, model: str):
    """텍스트 조각 이터러블을 OpenAI 스트리밍 형식(SSE)으로 변환."""
    id_ = f"chatcmpl-{uuid.uuid4().hex[:24]}"
    yield _sse_chunk(id_, model, {"role": "assistant", "content": ""})
    for piece in pieces:
        if piece:
            yield _sse_chunk(id_, model, {"content": piece})
    yield _sse_chunk(id_, model, {}, finish="stop")
    yield "data: [DONE]\n\n"


def _respond(text: str, req: ChatRequest, turn: dict | None = None):
    """정형 응답(보류·오류 안내) — stream 요청이면 단일 청크 SSE로.
    turn이 있으면 웹 화면용 턴 기록에 남긴다 (server/turns.py)."""
    if turn:
        turns.record(answer=text, **turn)
    if req.stream:
        return StreamingResponse(_stream_pieces([text], req.model),
                                 media_type="text/event-stream")
    return _openai_response(text, req.model)


# ── 엔드포인트 ────────────────────────────────────────────────────

@app.get("/health")
def health():
    return {"status": "ok", "retriever": type(retriever).__name__}


@app.get("/warmup")
def warmup():
    """임베딩 모델(~10초)을 미리 로드해 첫 음성 질문의 지연을 없앤다. LLM 호출 없음."""
    hits = retriever.search("휴학", top_k=1)
    return {"status": "ok", "loaded_hits": len(hits)}


@app.get("/v1/turns/latest")
def turns_latest(after: int = 0):
    """웹 화면용 마지막 턴 정보(출처·처리 경로·표정 분류·연락처). 읽기 전용, LLM 호출 없음."""
    return {"turn": turns.latest(after)}


@app.post("/v1/chat/completions")
def chat_completions(req: ChatRequest):
    T = latency_log.start()
    history, utterance = _split_request(req.messages)
    if not utterance:
        return _respond("질문을 인식하지 못했어요. 다시 말씀해 주세요!", req)

    lang = prompts_loader.detect_lang(utterance)
    turn = {"lang": lang, "question": utterance}

    # 위기 발화는 검색·게이트·LLM보다 먼저, 정해진 상담 안내로 답한다 (server/crisis.py)
    if crisis.is_crisis(utterance):
        return _respond(crisis.message(lang), req, {**turn, "path": "crisis"})

    system = prompts_loader.system_prompt(lang)
    # 출력 상한에는 모델의 생각 토큰도 들어간다. 300이면 보이는 답이 94자인데도 상한에 닿아
    # 문장 중간에서 끊긴 적이 있다 (11/3 100문항 69-ko). 답 길이는 프롬프트와 sentence_limit가 정한다.
    max_tokens = req.max_tokens or 1024

    # 인사·잡담은 검색·게이트를 건너뛰고 치토가 바로 응대한다
    if smalltalk.is_smalltalk(utterance):
        user_msg = prompts_loader.user_turn(
            history=history, lang=lang, question=utterance, context="",
        ) + "\n\n" + smalltalk.NOTE.get(lang, smalltalk.NOTE["en"])
        T["path"] = "smalltalk"
        return _llm_respond(system, user_msg, max_tokens, req, {**turn, "path": "smalltalk"}, T)

    # ④ 좌석 질문은 벡터 검색 대신 도서관 API를 직접 호출한다 (분 단위로 바뀌는 값).
    # 원문에서 먼저 보고(LLM 호출 없이), 아니면 팔로업 재작성 결과에서도 본다
    # ("그럼 3층은?" 같은 꼬리질문이 좌석 질문일 수 있다).
    pre: dict = {}   # 재작성 관문이 미리 한 검색 결과 (재사용)
    is_seat = realtime.is_seat_question(utterance)
    if is_seat:
        question, need_search = utterance, True
    else:
        # 팔로업 재작성 → 검색 필요 여부 판정 (실험: 독립 질문이면 재작성 호출을 건너뛴다)
        do_rewrite = True
        parts = compound.split(utterance) if compound.enabled(req.compound_split) else [utterance]
        if len(parts) > 1:
            T["compound"] = len(parts)

        def _search_utt():
            """원문 검색. 복합 질문이면 토막별로 검색해 합치고, 관문 점수는 토막 점수의 최솟값."""
            if len(parts) > 1:
                return compound.multi_search(retriever.search, parts, whole=retriever.search(utterance))
            h = retriever.search(utterance)
            return h, max((x.score for x in h), default=0.0)

        if history.strip() and rewrite_gate.enabled(req.rewrite_gate):
            def _peek() -> float:
                pre["q"] = utterance
                pre["hits"], score = _search_utt()
                return score
            do_rewrite, why = rewrite_gate.decide(utterance, _peek, req.rewrite_gate_tau)
            T["rw_skip" if not do_rewrite else "rw_why"] = why
        if do_rewrite:
            question, need_search = rewriter.rewrite(history, utterance, llm.aux_chat)
        else:
            question, need_search = utterance, True
        is_seat = need_search and realtime.is_seat_question(question)
    latency_log.mark(T, "t_rewrite")

    hits = []
    if is_seat:
        T["path"] = "seats"
        context = realtime.format_seat_context()
        latency_log.mark(T, "t_search")
        if not context:
            latency_log.log(T)
            return _respond(gate.deferral_message(lang), req, {**turn, "path": "gate_block"})
    else:
        # ② 검색 → ③ 신뢰도 게이트 (영어 질문은 한국어 검색어로 옮겨 검색한다)
        search_q = rewriter.search_query(question, lang, llm.aux_chat) if need_search else ""
        if not need_search:
            hits = []
        elif pre.get("q") == search_q:
            hits = pre["hits"]   # 관문에서 이미 검색한 결과를 재사용
        elif T.get("compound") and search_q == utterance:
            hits = _search_utt()[0]   # 히스토리가 없어 관문을 안 탄 복합 질문
        else:
            hits = retriever.search(search_q)
        latency_log.mark(T, "t_search")
        if need_search and not gate.passes(hits):
            T["path"] = "gate_block"
            latency_log.log(T)
            return _respond(gate.deferral_message(lang), req, {**turn, "path": "gate_block", "hits": hits})
        context = format_context(hits)

    # ③ 사용자 턴 조립 → 고정 시스템 프롬프트로 상위 LLM 호출
    user_msg = prompts_loader.user_turn(
        history=history, lang=lang, question=question,
        context=context,
    )
    if T.get("compound") and question == utterance and lang == "ko":
        user_msg += compound.NOTE
    path = "seat" if is_seat else ("llm" if need_search else "no_search")
    return _llm_respond(system, user_msg, max_tokens, req, {**turn, "path": path, "hits": hits}, T)


def _recording(pieces, turn: dict):
    """스트리밍 조각을 그대로 흘려보내고, 끝나면 이어 붙인 답을 턴 기록에 남긴다."""
    parts = []
    try:
        for piece in pieces:
            parts.append(piece)
            yield piece
    finally:
        turns.record(answer="".join(parts).strip(), **turn)


def _mark_chunk(T, split: bool) -> None:
    """첫 덩어리 끝(첫 문장 끝 또는 앞당긴 쉼표)이 나온 시각을 기록한다."""
    if T is not None and "t_first_chunk" not in T:
        latency_log.mark(T, "t_first_chunk")
        T["split_used"] = split
        latency_log.log(T)  # 첫 덩어리 시각까지 채운 줄을 한 번 더 남긴다 (앞 줄은 첫 조각 시점의 중간 기록)


def _llm_respond(system: str, user_msg: str, max_tokens: int, req: ChatRequest,
                 turn: dict | None = None, T=None):
    if req.stream:
        latency_log.mark(T, "t_llm_start")
        raw = latency_log.mark_first(
            llm.chat_stream(system=system, user=user_msg, max_tokens=max_tokens), T, "t_first_token")
        n_sent = sentence_limit.MAX_SENTENCES + (compound.EXTRA_SENTENCES if (T and T.get("compound") and sentence_limit.MAX_SENTENCES > 0) else 0)
        pieces = latency_log.mark_first(sentence_limit.limit_stream(raw, n_sent), T, "t_first_piece", log_it=True)
        if turn:
            pieces = _recording(pieces, turn)
        # 기록(화면 표시 텍스트)은 그대로 두고, TTS로 가는 스트림에만 첫 쉼표 분할을 건다
        on = early_split.enabled(req.early_split)
        if T is not None:
            T["early_split"] = on
        pieces = early_split.split_first_clause(
            pieces, on=on, on_first_boundary=lambda split: _mark_chunk(T, split))
        # 응답 헤더로 이번 요청이 재작성을 건너뛰었는지 알린다 (실험 스크립트가 읽는다)
        return StreamingResponse(_stream_pieces(pieces, req.model),
                                 media_type="text/event-stream",
                                 headers={"X-Rewrite-Skip": "1" if (T and T.get("rw_skip")) else "0"})

    n_sent = sentence_limit.MAX_SENTENCES + (compound.EXTRA_SENTENCES if (T and T.get("compound") and sentence_limit.MAX_SENTENCES > 0) else 0)
    answer = sentence_limit.limit_text(llm.chat(system=system, user=user_msg, max_tokens=max_tokens), n_sent)
    if turn:
        turns.record(answer=answer, **turn)
    return _openai_response(answer, req.model)
