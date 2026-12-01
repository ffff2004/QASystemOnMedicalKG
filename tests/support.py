"""Test doubles shared by the test modules: a fake read-only graph and streamed model responses.

Nothing here is production code. The fakes mirror the real contracts on purpose:
``search_table`` only projects a ``rank`` column for the combined search query, and
``streaming`` emits tool calls as deltas without content, the way DeepSeek does.
"""

import os
import io
import re
import time
from types import SimpleNamespace




def assert_private(testcase, path):
    """A record file is private to its user. POSIX states that in mode bits; Windows states it in
    access-control lists, which the 0o600 argument of os.open does not touch, so there is nothing
    to measure there and the file simply inherits the protection of its folder."""
    if os.name == "posix":
        testcase.assertEqual(path.stat().st_mode & 0o077, 0)


class FakeGraph:
    """Stands in for CypherGraph.read(): canned rows keyed by a regex over the Cypher text.

    A callable table receives (cypher, parameters), so tests can pin what each query is given.
    """

    def __init__(self, *tables):
        self.tables = tables
        self.calls = []

    def read(self, cypher, parameters, *, max_rows=200):
        self.calls.append((cypher, dict(parameters)))
        for pattern, rows in self.tables:
            if re.search(pattern, cypher):
                rows = rows(cypher, parameters) if callable(rows) else rows
                return [dict(row) for row in rows][:max_rows]
        return []


def search_table(*vocabulary):
    """Emulate the search Cypher: '=' , 'STARTS WITH' and 'CONTAINS' as they appear in the query."""
    def rows(cypher, parameters):
        keyword, found = parameters["kw"], []
        only = re.search(r"MATCH \(n:(\w+)\)", cypher)
        for name, name_label in vocabulary:
            if only and name_label != only[1]:
                continue
            rank = None
            if "= $kw" in cypher and name == keyword:
                rank = 0
            elif "STARTS WITH" in cypher and name.startswith(keyword):
                rank = 1
            elif "CONTAINS" in cypher and keyword in name:
                rank = 2
            if rank is not None:
                found.append({"name": name, "label": name_label, **({"rank": rank} if "AS rank" in cypher else {})})
        return sorted(found, key=lambda row: (row.get("rank", 2), len(row["name"]), row["name"]))[:80]
    return r"MATCH \(n(?::\w+)?\) WHERE n\.name", rows


# The neighbourhood query, as the real graph_explore Cypher spells it.
NEIGHBOURS = re.escape(" {name: $name})-[r]-(n)")


def neighbour_table(groups):
    """Emulate the neighbourhood Cypher: hits first, then at most ``per`` names in a group."""
    def rows(cypher, parameters):
        per = parameters.get("per", 10)
        found = []
        for group in groups.get(parameters["name"], []):
            if parameters.get("types") and group["type"] not in parameters["types"]:
                continue  # the quiz reveal asks for one relationship only
            hits = set(parameters.get("hits", ()))
            ordered = [name for name in group["names"] if name in hits]
            ordered += [name for name in group["names"] if name not in hits][: max(0, per - len(ordered))]
            found.append(dict(group, names=ordered[:per]))
        return found
    return NEIGHBOURS, rows


def group(kind, target, names, *, direction="out", total=None):
    return {"type": kind, "outgoing": int(direction == "out"), "label": target,
            "total": total or len(names), "names": list(names)}


POOL = [{"disease": disease, "symptom": symptom, "diseases": 1 + index}
        for disease, symptoms in (("甲病", ["s1", "s2", "s3", "s4", "s5", "甲病综合征"]),
                                  ("乙病", ["t1", "t2", "t3", "t4", "t5"]),
                                  ("丙病", ["u1", "u2", "u3", "u4"]), ("丁病", ["v1", "v2", "v3", "v4"]))
        for index, symptom in enumerate(symptoms)]
SIMILAR = [{"name": "乙病", "shared": ["s2", "s3"]}, {"name": "丙病", "shared": ["s3"]},
           {"name": "丁病", "shared": []}, {"name": "戊病", "shared": ["s1"]}]


def streaming(*responses):
    """A create() side effect that answers streamed requests with chunks, like the real API."""
    queue = list(responses)

    def create(**request):
        response = queue.pop(0)
        if isinstance(response, Exception):
            raise response
        if not request.get("stream"):
            return response
        message = response.choices[0].message
        if message.tool_calls:
            deltas = [call_delta(index=index, id=call.id, name=call.function.name,
                                 arguments=call.function.arguments)
                      for index, call in enumerate(message.tool_calls)]
            return iter([chunk(tool_calls=deltas, reasoning=message.reasoning_content, finish="tool_calls")])
        return iter([
            chunk(),
            chunk(content=message.content or "", reasoning=message.reasoning_content, finish="stop"),
            SimpleNamespace(choices=[], usage=response.usage),
        ])
    return create


def chunk(*, content=None, reasoning=None, tool_calls=None, finish=None, usage=None):
    delta = SimpleNamespace(content=content, reasoning_content=reasoning, tool_calls=tool_calls)
    empty = finish is None and content is None and reasoning is None and tool_calls is None
    return SimpleNamespace(choices=[] if empty else [SimpleNamespace(delta=delta, finish_reason=finish)],
                           usage=usage)


def call_delta(*, index=0, id=None, name=None, arguments=None):
    return SimpleNamespace(index=index, id=id, function=SimpleNamespace(name=name, arguments=arguments))


def search_call(call_id, keyword, label=None):
    import json
    arguments = {"keyword": keyword}
    if label:
        arguments["label"] = label
    return SimpleNamespace(id=call_id, type="function",
                           function=SimpleNamespace(name="search_nodes", arguments=json.dumps(arguments)))


class Terminal(io.StringIO):
    """One screen for whatever stdout and stderr write to the same console.

    It behaves the way a terminal does: a carriage return returns to column 0, the escape
    sequence \x1b[K erases the rest of the line, a newline starts a new one, and colour
    sequences only style (they print nothing). Whatever the program leaves on this screen at
    the end is what a person would have read.
    """

    encoding = "utf-8"

    def __init__(self):
        super().__init__()
        self.lines = [[]]
        self.column = 0

    def isatty(self):
        return True

    def write(self, text):
        index = 0
        while index < len(text):
            if text.startswith("\x1b[", index):
                end = index + 2
                while end < len(text) and not text[end].isalpha():
                    end += 1
                if end < len(text) and text[end] == "K":
                    del self.lines[-1][self.column:]
                index = end + 1
            elif text[index] == "\r":
                self.column = 0
                index += 1
            elif text[index] == "\n":
                self.lines.append([])
                self.column = 0
                index += 1
            else:
                line = self.lines[-1]
                if self.column < len(line):
                    line[self.column] = text[index]
                else:
                    line.extend([" "] * (self.column - len(line)))
                    line.append(text[index])
                self.column += 1
                index += 1
        return len(text)

    def screen(self):
        return "\n".join("".join(line).rstrip() for line in self.lines)


def slow_stream(plan, *deltas, pause=0.3):
    """Like streaming(), but slow enough that the progress line is redrawn between the deltas."""
    def create(**request):
        if not request.get("stream"):
            time.sleep(pause)
            return plan
        def chunks():
            yield chunk()
            for index, delta in enumerate(deltas):
                time.sleep(pause)
                yield chunk(content=delta, reasoning="推理", finish="stop" if index == len(deltas) - 1 else None)
            yield SimpleNamespace(choices=[], usage=USAGE)
        return chunks()
    return create


def slow(create, pause=0.3):
    """Delay every model answer so that a progress line has time to be drawn first."""
    def run(**request):
        time.sleep(pause)
        return create(**request)
    return run


def chunks(*deltas, reasoning=None, finish=None, usage=None):
    return chunk(content=deltas, reasoning=reasoning, finish=finish, usage=usage)
