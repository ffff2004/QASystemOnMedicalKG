"""Local web demo: a FastAPI transport over the terminal QA."""

import argparse
import json
import os
import queue
import sys
import threading
import traceback
from pathlib import Path
from typing import Literal

from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from openai import OpenAI
from pydantic import BaseModel, field_validator

import graph_explore
from consultation_insight import build_consultation_report, stream_consultation_advice
from cypher_graph import CypherGraph, GraphQueryError
from llm_qa import MAX_QUESTION_CHARS, QA, QAError
from session_record import EFFORTS
from web_conversations import ConversationError, Conversations, LiveTurn, turn_view
from web_explore import create_explore_router

_WEB_ROOT = Path(__file__).with_name("web")
_SESSIONS = Path(__file__).with_name("sessions")
_LOCAL_HOSTS = ("127.0.0.1", "localhost", "::1")
# Everything is rendered as text; this is the second line behind it. The page loads scripts
# and styles only from this origin, and the only data: URL is the icon.
_CSP = "default-src 'self'; img-src 'self' data:"


class _Assets(StaticFiles):
    """Static files the browser revalidates on every load, so an update is never hidden by a cache."""

    def file_response(self, *args, **kwargs):
        response = super().file_response(*args, **kwargs)
        response.headers["Cache-Control"] = "no-cache"
        response.headers["Content-Security-Policy"] = _CSP
        return response


def _trusted(request) -> bool:
    """The UI is only ever served from this machine, so only this machine's own pages may call it.

    Without this a page on another site could post to 127.0.0.1 and spend the DeepSeek key.
    """
    host = request.headers.get("host", "").lower()
    hostname = host[1:host.find("]")] if host.startswith("[") else host.rsplit(":", 1)[0]
    if hostname not in _LOCAL_HOSTS:
        return False
    origin = request.headers.get("origin")
    if origin is not None and origin != f"{request.url.scheme}://{host}":
        return False
    site = request.headers.get("sec-fetch-site")
    return site is None or site in ("same-origin", "none")


class NewConversation(BaseModel):
    mode: Literal["workflow", "agent"] = "workflow"
    effort: Literal["none", "low", "high", "max"] = "none"


class NewTurn(BaseModel):
    question: str

    @field_validator("question")
    @classmethod
    def _usable(cls, value):
        value = value.strip()
        if not value:
            raise ValueError("问题不能为空。")
        if len(value) > MAX_QUESTION_CHARS:
            raise ValueError(f"问题过长，请缩短到 {MAX_QUESTION_CHARS} 个字符以内。")
        return value


class InferRequest(BaseModel):
    conversation_ids: list[str] = []
    extra_text: str = ""

    @field_validator("conversation_ids")
    @classmethod
    def _cap_ids(cls, value):
        if len(value) > 20:
            raise ValueError("一次最多选择 20 条历史会话。")
        return value

    @field_validator("extra_text")
    @classmethod
    def _cap_extra(cls, value):
        value = value.strip()
        if len(value) > 1000:
            raise ValueError("补充说明请控制在 1000 字以内。")
        return value


def create_app(*, client, graph, sessions_dir, search=None, quiz_rng=None):
    """``search(keyword, label=None)`` resolves colloquial names for the model; without it the
    agent has no search tool and the workflow corrects failed queries without name hints."""
    conversations = Conversations(sessions_dir)
    app = FastAPI(title="医疗知识图谱问答", docs_url=None, redoc_url=None, openapi_url=None)
    app.state.conversations = conversations
    app.mount("/assets", _Assets(directory=_WEB_ROOT), name="assets")
    app.include_router(create_explore_router(graph, rng=quiz_rng))

    @app.middleware("http")
    async def local_only(request, call_next):
        if not _trusted(request):
            return JSONResponse({"detail": "只接受来自本机页面本身的请求。"}, status_code=403)
        return await call_next(request)

    @app.get("/")
    def index():
        return FileResponse(
            _WEB_ROOT / "index.html",
            headers={"Cache-Control": "no-cache", "Content-Security-Policy": _CSP},
        )

    @app.get("/api/config")
    def config():
        effort = os.getenv("DEEPSEEK_REASONING_EFFORT", "none").strip().lower()
        return {"default_effort": effort if effort in EFFORTS else "none"}

    @app.get("/api/conversations")
    def list_conversations():
        return {"conversations": conversations.list()}

    @app.get("/api/consultations")
    def list_consultations():
        return {"consultations": conversations.consultations()}

    @app.post("/api/infer")
    def infer_consultation(body: InferRequest):
        try:
            ids = body.conversation_ids
            if not ids and not body.extra_text:
                ids = [item["id"] for item in conversations.consultations()[:5]]
            turns = conversations.turns_of(ids) if ids else []
        except ConversationError as error:
            raise HTTPException(error.status, str(error)) from None
        if not turns and not body.extra_text:
            raise HTTPException(422, "暂无历史咨询记录，请先提问或输入症状描述。")

        events = queue.Queue()

        def work():
            try:
                report = build_consultation_report(
                    client, graph, turns=turns, extra_text=body.extra_text,
                    on_status=lambda text: events.put(("status", {"text": text})),
                )
                events.put(("report", report))
                events.put(("status", {"text": "正在生成就医与生活指导建议"}))
                stream_consultation_advice(
                    client, report,
                    on_text=lambda delta: events.put(("text", {"delta": delta})),
                )
                events.put(("done", {"ok": True}))
            except GraphQueryError as error:
                events.put(("error", {"message": str(error)}))
            except QAError as error:
                events.put(("error", {"message": str(error), "kind": getattr(error, "kind", "response")}))
            except Exception:
                traceback.print_exc()
                events.put(("error", {"message": "反向推测意外中断，请重试。"}))
            finally:
                events.put(("close", None))

        threading.Thread(target=work, daemon=True).start()

        def stream():
            while True:
                kind, payload = events.get()
                if kind == "close":
                    return
                yield f"event: {kind}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"

        return StreamingResponse(stream(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

    @app.post("/api/conversations", status_code=201)
    def create_conversation(body: NewConversation):
        try:
            return {"conversation": conversations.create(body.mode, body.effort)}
        except ConversationError as error:
            raise HTTPException(error.status, str(error)) from None

    @app.get("/api/conversations/{conversation_id}")
    def read_conversation(conversation_id: str):
        try:
            return {"conversation": conversations.get(conversation_id)}
        except ConversationError as error:
            raise HTTPException(error.status, str(error)) from None

    @app.delete("/api/conversations/{conversation_id}", status_code=204)
    def delete_conversation(conversation_id: str):
        try:
            conversations.delete(conversation_id)
        except ConversationError as error:
            raise HTTPException(error.status, str(error)) from None
        return Response(status_code=204)

    @app.get("/api/conversations/{conversation_id}/turns/{turn_index}/graph")
    def turn_graph(conversation_id: str, turn_index: int):
        """The subgraph behind a recorded turn, recomputed from the queries it kept."""
        try:
            turn = conversations.turn(conversation_id, turn_index)
        except ConversationError as error:
            raise HTTPException(error.status, str(error)) from None
        try:
            return {"graph": graph_explore.evidence_graph(graph, turn.get("queries"))}
        except GraphQueryError as error:
            raise HTTPException(503, str(error)) from None

    @app.post("/api/conversations/{conversation_id}/turns")
    def create_turn(conversation_id: str, body: NewTurn):
        try:
            conversation = conversations.get(conversation_id)
            if not conversation["resumable"]:
                raise ConversationError(conversation["resume_error"] or "无法继续此对话。")
            history = conversations.history(conversation_id)
            conversations.begin(conversation_id, body.question)
        except ConversationError as error:
            raise HTTPException(error.status, str(error)) from None

        events = queue.Queue()
        ended = []

        def evidence(event):
            try:
                return graph_explore.evidence_graph(graph, event.get("queries"))
            except GraphQueryError as error:
                return {"hubs": [], "nodes": [], "edges": [], "truncated": [], "error": str(error)}

        def on_record(event):
            ended.append(event)
            try:
                conversations.append(conversation_id, conversation["mode"], conversation["effort"], event)
            except ConversationError as error:
                events.put(("error", {"message": str(error)}))
            if event.get("event") == "turn":
                events.put(("graph", evidence(event)))
            events.put(("turn", turn_view(event, mode=conversation["mode"])))

        live = LiveTurn(events.put)
        try:
            qa = QA(client, graph, mode=conversation["mode"], reasoning_effort=conversation["effort"],
                    multi_turn=conversation["mode"] == "agent", history=history,
                    on_query=live.query, on_reasoning=live.reasoning, on_record=on_record,
                    search=search, on_search=live.search, on_status=live.status,
                    on_text=live.text, on_text_end=live.text_end, live_text=True)
        except Exception:
            conversations.end(conversation_id)
            raise

        def work():
            try:
                qa.ask(body.question)
            except QAError as error:
                if not ended:
                    events.put(("error", {"message": str(error), "kind": getattr(error, "kind", "response")}))
            except Exception:
                traceback.print_exc()
                if not ended:
                    events.put(("error", {"message": "问答意外中断，请重试。"}))
            finally:
                events.put(("close", None))
                conversations.end(conversation_id)

        # The turn runs from here, not from inside the body generator: a client that disappears
        # before the server starts sending would leave that generator unstarted for good, and
        # the conversation would stay busy until restart.
        try:
            threading.Thread(target=work, daemon=True).start()
        except Exception:
            conversations.end(conversation_id)
            raise

        def stream():
            while True:
                kind, payload = events.get()
                if kind == "close":
                    return
                yield f"event: {kind}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"

        return StreamingResponse(stream(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

    return app


def main(argv=None):
    parser = argparse.ArgumentParser(description="本地 Web 版医疗图谱问答（仅监听 127.0.0.1）")
    parser.add_argument("--port", type=int, default=8000, help="监听端口，默认 8000")
    args = parser.parse_args(argv)

    load_dotenv(Path(__file__).with_name(".env"), override=False)
    api_key = os.getenv("DEEPSEEK_API_KEY", "").strip()
    if not api_key:
        print("请在 .env 或环境变量中配置 DEEPSEEK_API_KEY。", file=sys.stderr)
        return 1
    try:
        graph = CypherGraph()
    except GraphQueryError as error:
        print(f"问答失败：{error}", file=sys.stderr)
        return 1
    try:
        graph.ensure_read_only()
    except GraphQueryError as error:
        graph.close()
        print(f"问答失败：{error}", file=sys.stderr)
        return 1

    base_url = os.getenv("DEEPSEEK_BASE_URL", "").strip() or "https://api.deepseek.com"
    client = OpenAI(api_key=api_key, base_url=base_url, timeout=60, max_retries=1)
    app = create_app(
        client=client, graph=graph, sessions_dir=_SESSIONS,
        search=lambda keyword, label=None: graph_explore.search_nodes(graph, keyword, label))
    import uvicorn

    try:
        uvicorn.run(app, host="127.0.0.1", port=args.port, log_level="info")
    finally:
        client.close()
        graph.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
