"""Graph insight routes for the local web app: status, entity search, knowledge cards and the quiz.

Everything here reads the graph through ``graph_explore`` (application-owned Cypher); the
browser only ever sends names and questions, never Cypher.
"""

import random

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, field_validator

import graph_explore
from cypher_graph import GraphQueryError

_MAX_NAME = 50
_TOP_DISEASES = 10
_EMPTY_GRAPH = {"hubs": [], "nodes": [], "edges": [], "truncated": []}


class Answer(BaseModel):
    answer: str

    @field_validator("answer")
    @classmethod
    def _usable(cls, value):
        value = value.strip()
        if not value or len(value) > _MAX_NAME:
            raise ValueError("答案不能为空。")
        return value


def _guard(function, *args, **kwargs):
    try:
        return function(*args, **kwargs)
    except GraphQueryError as error:
        raise HTTPException(503, str(error)) from None


def _label(value):
    if value is not None and value not in graph_explore.LABELS:
        raise HTTPException(422, "label 必须是图谱中的一类节点。")
    return value


class Quizzes:
    """Rounds in flight; a round's answer never leaves the server before the round is checked."""

    def __init__(self, rng=None, limit=200):
        self._rounds, self._order, self._limit = {}, [], limit
        self._rng = rng if rng is not None else random.Random()

    def new(self, graph):
        quiz = _guard(graph_explore.build_quiz, graph, self._rng)
        self._rounds[quiz["id"]] = quiz
        self._order.append(quiz["id"])
        while len(self._order) > self._limit:
            self._rounds.pop(self._order.pop(0), None)
        return quiz

    def get(self, quiz_id):
        quiz = self._rounds.get(quiz_id) if isinstance(quiz_id, str) else None
        if quiz is None:
            raise HTTPException(404, "这一题不存在或已过期，请重新出题。")
        return quiz


def create_explore_router(graph, *, rng=None):
    quizzes = Quizzes(rng)
    router = APIRouter()
    cached = {}

    @router.get("/api/status")
    def status():
        if "value" not in cached:
            def load():
                graph.ensure_read_only()
                return {"graph": dict(graph_explore.graph_stats(graph), read_only=True),
                        "top_diseases": graph_explore.top_diseases(graph, _TOP_DISEASES)}
            cached["value"] = _guard(load)
        return cached["value"]

    @router.get("/api/search")
    def search(q: str = Query(min_length=1, max_length=_MAX_NAME), label: str | None = None,
               limit: int = Query(10, ge=1, le=20)):
        return {"candidates": _guard(graph_explore.search_nodes, graph, q.strip(), _label(label), limit)}

    @router.get("/api/node")
    def node(label: str = Query(min_length=1), name: str = Query(min_length=1, max_length=_MAX_NAME),
             per: int = Query(12, ge=1, le=20)):
        _label(label)
        card = _guard(graph_explore.node_card, graph, label, name)
        if card is None:
            raise HTTPException(404, "图谱中没有这个节点。")
        graph_data = _guard(graph_explore.hub_graph, graph, label, name, per_type=per)
        return {"card": card, "graph": graph_data}

    @router.get("/api/quiz")
    def new_quiz():
        quiz = quizzes.new(graph)
        return {"quiz": {"id": quiz["id"], "clues": quiz["clues"], "options": quiz["options"],
                         "symptom_count": quiz["symptom_count"]}}

    @router.post("/api/quiz/{quiz_id}/check")
    def check(quiz_id: str, body: Answer):
        quiz = quizzes.get(quiz_id)
        reveal = _guard(graph_explore.hub_graph, graph, "Disease", quiz["disease"],
                        hits=quiz["clues"], types=("has_symptom",), per_type=8)
        return {"result": graph_explore.check_quiz(quiz, body.answer), "graph": reveal or _EMPTY_GRAPH}

    return router
