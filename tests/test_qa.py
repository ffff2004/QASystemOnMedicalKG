import json
import unittest
from collections import deque
from copy import deepcopy
from types import SimpleNamespace

import httpx
import openai

from cypher_graph import GraphQueryError, _bounded_query
from llm_qa import QA, QAError


CYPHER = "MATCH (d:Disease {name: $name}) RETURN d.name AS name"
QUERY = {"cypher": CYPHER, "parameters": {"name": "示例疾病"}}
RESULT = {"rows": [{"name": "图谱证据"}], "truncated": True}


def completion(content=None, *, calls=None, reasoning=None, finish_reason="stop"):
    message = SimpleNamespace(content=content, tool_calls=calls, reasoning_content=reasoning)
    return SimpleNamespace(choices=[SimpleNamespace(message=message, finish_reason=finish_reason)])


def plan(*queries):
    return completion(json.dumps({"queries": list(queries)}, ensure_ascii=False))


def tool_call(call_id, query=QUERY):
    function = SimpleNamespace(name="query_graph", arguments=json.dumps(query, ensure_ascii=False))
    return SimpleNamespace(id=call_id, type="function", function=function)


class FakeOpenAI:
    def __init__(self, *responses):
        self.responses = deque(responses)
        self.requests = []
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self.create))

    def create(self, **request):
        self.requests.append(deepcopy(request))
        response = self.responses.popleft()
        if isinstance(response, Exception):
            raise response
        return iter(response) if request.get("stream") else response


class Chunks:
    """A queued streaming response; generators inside are not copied with the request."""

    def __init__(self, produce):
        self.produce = produce

    def __deepcopy__(self, memo):
        return self

    def __iter__(self):
        return iter(self.produce())


USAGE = SimpleNamespace(prompt_tokens=30, completion_tokens=10,
                        prompt_cache_hit_tokens=20, prompt_cache_miss_tokens=10)


def chunk(*, content=None, reasoning=None, call=None, finish=None, usage=None):
    delta = SimpleNamespace(content=content, reasoning_content=reasoning, tool_calls=[call] if call else None)
    empty = finish is None and content is None and reasoning is None and call is None
    return SimpleNamespace(choices=[] if empty else [SimpleNamespace(delta=delta, finish_reason=finish)],
                           usage=usage)


def call_delta(*, index=0, id=None, name=None, arguments=None):
    return SimpleNamespace(index=index, id=id, function=SimpleNamespace(name=name, arguments=arguments))


def search_call(call_id, keyword, label=None):
    arguments = {"keyword": keyword}
    if label:
        arguments["label"] = label
    return SimpleNamespace(id=call_id, type="function",
                           function=SimpleNamespace(name="search_nodes", arguments=json.dumps(arguments)))


class FailingGraph:
    def __init__(self, error):
        self.error, self.calls = error, []

    def query(self, cypher, parameters):
        self.calls.append((cypher, parameters))
        raise self.error


class FakeGraph:
    def __init__(self, *results):
        self.calls = []
        self.results = deque(results)

    def query(self, cypher, parameters):
        self.calls.append((cypher, deepcopy(parameters)))
        return self.results.popleft()


def user_text(request):
    return "\n".join(message["content"] for message in request["messages"]
                     if message["role"] == "user")


class WorkflowTests(unittest.TestCase):
    def test_parameterized_plan_supplies_graph_evidence_to_answer(self):
        question = "图谱中有哪些记录？"
        answer = "找到了部分记录，结果可能不完整。"
        client = FakeOpenAI(plan(QUERY), completion(answer))
        graph = FakeGraph(RESULT)
        reported = []
        qa = QA(client, graph, on_query=lambda *details: reported.append(details))

        self.assertEqual(qa.ask(question), answer)

        self.assertEqual(graph.calls, [(CYPHER, {"name": "示例疾病"})])
        self.assertEqual(reported, [(CYPHER, {"name": "示例疾病"}, RESULT)])
        planning, answering = client.requests
        self.assertIn(question, user_text(planning))
        self.assertEqual(planning["response_format"], {"type": "json_object"})
        self.assertEqual(planning["reasoning_effort"], "none")
        self.assertEqual(answering["reasoning_effort"], "none")
        self.assertIn(question, user_text(answering))
        self.assertIn("图谱证据", user_text(answering))
        self.assertRegex(user_text(answering), r'"truncated"\s*:\s*true')

    def test_invalid_plan_does_not_execute_even_a_valid_prefix(self):
        for response in (
            completion(" "),
            completion('{"queries": ['),
            plan(QUERY, {"cypher": CYPHER, "parameters": []}),
        ):
            with self.subTest(content=response.choices[0].message.content):
                client = FakeOpenAI(response)
                graph = FakeGraph()
                qa = QA(client, graph)

                with self.assertRaises(QAError):
                    qa.ask("查图谱")

                self.assertEqual(graph.calls, [])
                self.assertEqual(len(client.requests), 1)

    def test_empty_evidence_does_not_generate_an_unsupported_answer(self):
        # A plan that found nothing gets one correction round; it must not loosen this rule.
        for results, responses in (([], [plan()]), ([{"rows": [], "truncated": False}], [plan(QUERY), plan()])):
            with self.subTest(results=results):
                client = FakeOpenAI(*responses)
                qa = QA(client, FakeGraph(*results))

                answer = qa.ask("查无记录")

                self.assertIn("图谱证据", answer)
                self.assertEqual(len(client.requests), len(responses))

    def test_failed_or_incomplete_completions_raise_qaerror(self):
        for response in (
            RuntimeError("offline fake transport error"),
            SimpleNamespace(choices=[]),
            completion(json.dumps({"queries": []}), finish_reason="length"),
        ):
            with self.subTest(response=response):
                qa = QA(FakeOpenAI(response), FakeGraph())
                with self.assertRaises(QAError):
                    qa.ask("查图谱")


class AgentTests(unittest.TestCase):
    def test_agent_returns_tool_results_to_the_exact_calls_with_reasoning(self):
        second = {"cypher": CYPHER, "parameters": {"name": "第二个实体"}}
        second_result = {"rows": [{"name": "另一条证据"}], "truncated": False}
        first_call = tool_call("query_B-381")
        second_call = tool_call("query_A-592", second)
        reasoning = "先做两次查询。\n保留推理原文和空白。 "
        final_reasoning = "按结果作答。"
        client = FakeOpenAI(
            completion(calls=[first_call, second_call], reasoning=reasoning, finish_reason="tool_calls"),
            completion("查询完成。", reasoning=final_reasoning),
        )
        graph = FakeGraph(RESULT, second_result)
        reported_reasoning = []
        qa = QA(client, graph, mode="agent", reasoning_effort="high", on_reasoning=reported_reasoning.append)

        self.assertEqual(qa.ask("查询两个实体"), "查询完成。")

        first_request, continuation = client.requests
        self.assertIn("query_graph", [tool["function"]["name"] for tool in first_request["tools"]])
        self.assertEqual(first_request["reasoning_effort"], "high")
        self.assertEqual(continuation["reasoning_effort"], "high")
        self.assertEqual(graph.calls, [(CYPHER, QUERY["parameters"]), (CYPHER, second["parameters"])])
        self.assertEqual(reported_reasoning, [reasoning, final_reasoning])
        assistant, first_reply, second_reply = continuation["messages"][-3:]
        self.assertEqual(assistant["role"], "assistant")
        self.assertEqual(assistant["reasoning_content"], reasoning)
        self.assertEqual(
            [(call["id"], call["function"]["arguments"]) for call in assistant["tool_calls"]],
            [(call.id, call.function.arguments) for call in (first_call, second_call)],
        )
        for reply, call_id, result in ((first_reply, first_call.id, RESULT),
                                       (second_reply, second_call.id, second_result)):
            self.assertEqual(reply["role"], "tool")
            self.assertEqual(reply["tool_call_id"], call_id)
            self.assertEqual(json.loads(reply["content"]), result)

    def test_agent_executes_at_most_four_queries_across_tool_rounds(self):
        calls = [tool_call(f"call_{n}", {"cypher": CYPHER, "parameters": {"name": str(n)}})
                 for n in range(6)]
        client = FakeOpenAI(
            completion(calls=calls[:2], finish_reason="tool_calls"),
            completion(calls=calls[2:5], finish_reason="tool_calls"),
            completion(calls=calls[5:], finish_reason="tool_calls"),
        )
        graph = FakeGraph(RESULT, RESULT, RESULT, RESULT)
        qa = QA(client, graph, mode="agent")

        self.assertTrue(qa.ask("请依次查询各实体"))

        self.assertEqual(graph.calls, [(CYPHER, {"name": str(n)}) for n in range(4)])
        final_request = client.requests[2]
        self.assertEqual(final_request["tool_choice"], "none")
        replies = {message["tool_call_id"]: json.loads(message["content"])
                   for message in final_request["messages"] if message["role"] == "tool"}
        self.assertEqual(set(replies), {call.id for call in calls[:5]})
        self.assertIn("error", replies[calls[4].id])

    def test_agent_history_is_opt_in_and_reset_clears_it(self):
        first_question = "首次提及的实体"
        first_answer = "第一轮回答"
        tool_reasoning = "查图谱的推理"
        final_reasoning = "作答的推理，保留末尾空白。 "
        for multi_turn in (False, True):
            with self.subTest(multi_turn=multi_turn):
                client = FakeOpenAI(
                    completion(calls=[tool_call("old_call")], reasoning=tool_reasoning, finish_reason="tool_calls"),
                    completion(first_answer, reasoning=final_reasoning),
                    completion("未经查询的回答", reasoning="追问的推理"),
                    completion("仍未经查询的回答"),
                    completion("未经查询的回答"),
                )
                graph = FakeGraph(RESULT)
                qa = QA(client, graph, mode="agent", reasoning_effort="high", multi_turn=multi_turn)

                self.assertEqual(qa.ask(first_question), first_answer)
                refusal = qa.ask("它是什么？")
                self.assertIn("图谱证据", refusal)
                self.assertEqual(graph.calls, [(CYPHER, QUERY["parameters"])])

                follow_up = client.requests[2]["messages"]
                if multi_turn:
                    self.assertEqual(follow_up[:-2], client.requests[1]["messages"])
                    self.assertEqual(follow_up[-2], {
                        "role": "assistant", "content": first_answer, "reasoning_content": final_reasoning,
                    })
                else:
                    self.assertEqual([message["role"] for message in follow_up], ["system", "user"])
                self.assertEqual(json.loads(follow_up[-1]["content"])["question"], "它是什么？")

                qa.ask("再追问一次")
                next_follow_up = client.requests[3]["messages"]
                if multi_turn:
                    self.assertEqual(next_follow_up[:-2], follow_up)
                    self.assertEqual(next_follow_up[-2], {
                        "role": "assistant", "content": refusal, "reasoning_content": "追问的推理",
                    })

                qa.reset()
                qa.ask("重置后提问")

                after_reset = client.requests[4]["messages"]
                self.assertEqual([message["role"] for message in after_reset], ["system", "user"])
                self.assertEqual(json.loads(after_reset[-1]["content"])["question"], "重置后提问")


class ApiErrorTests(unittest.TestCase):
    @staticmethod
    def request():
        return httpx.Request("POST", "https://api.deepseek.com/chat/completions")

    def http(self, cls, status, message="boom"):
        return cls(message, response=httpx.Response(status, request=self.request()), body={"message": message})

    def failure(self, error):
        qa = QA(FakeOpenAI(error), FakeGraph())
        with self.assertRaises(QAError) as caught:
            qa.ask("查图谱")
        return caught.exception

    def test_api_errors_name_the_cause(self):
        cases = (
            (self.http(openai.AuthenticationError, 401), "密钥无效", "auth"),
            (self.http(openai.BadRequestError, 402), "余额不足", "balance"),
            (self.http(openai.RateLimitError, 429), "请求过于频繁", "rate_limit"),
            (self.http(openai.BadRequestError, 400, "Model Not Exist\x1b[0m\nsecond line"),
             "Model Not Exist", "request"),
            (openai.APITimeoutError(request=self.request()), "超时", "timeout"),
            (openai.APIConnectionError(request=self.request()), "无法连接 DeepSeek", "network"),
            (RuntimeError("offline fake transport error"), "模型请求失败", "request"),
        )
        for error, text, kind in cases:
            with self.subTest(kind=kind):
                failure = self.failure(error)
                self.assertEqual(failure.kind, kind)
                self.assertIn(text, str(failure))
                self.assertNotIn("\x1b", str(failure))
                self.assertNotIn("\n", str(failure))

    def test_plain_qaerrors_default_to_the_response_kind(self):
        self.assertEqual(QAError("模型没有返回有效响应。").kind, "response")


class ToolFeedbackTests(unittest.TestCase):
    REASON = "图谱查询执行失败：Neo.ClientError.Statement.SyntaxError：Variable `x` not defined"

    def test_failed_query_tells_the_model_why(self):
        graph = FailingGraph(GraphQueryError(self.REASON))
        client = FakeOpenAI(completion(None, calls=[tool_call("call-1")]), completion("x"))
        qa = QA(client, graph, mode="agent")
        self.assertIn("图谱查询失败", qa.ask("查图谱"))
        reply = json.loads(client.requests[1]["messages"][-1]["content"])
        self.assertEqual(reply, {"error": self.REASON})

    def test_validation_errors_reach_the_model_unchanged(self):
        graph = ValidatingGraph()
        cypher = "MATCH (n) SET n.name = 1 RETURN n.name AS name"
        client = FakeOpenAI(completion(None, calls=[tool_call("call-1", {"cypher": cypher, "parameters": {}})]),
                            completion("x"))
        qa = QA(client, graph, mode="agent")
        qa.ask("查图谱")
        reply = json.loads(client.requests[1]["messages"][-1]["content"])
        self.assertEqual(reply, {"error": "Cypher 含不支持的关键词。"})
        self.assertEqual(graph.calls, [])


class ValidatingGraph:
    """Applies the real model-facing Cypher filter before answering."""

    def __init__(self):
        self.calls = []

    def query(self, cypher, parameters):
        _bounded_query(cypher)
        self.calls.append((cypher, parameters))
        return {"rows": [], "truncated": False}


class AgentSearchTests(unittest.TestCase):
    def test_agent_can_resolve_a_name_with_the_search_tool(self):
        client = FakeOpenAI(
            completion(None, calls=[search_call("s1", "腰疼", "Symptom")], reasoning="先找名称"),
            completion(None, calls=[tool_call("q1", {"cypher": CYPHER, "parameters": {"name": "腰痛"}})],
                       reasoning="再查询"),
            completion("查询完成。", reasoning="作答"),
        )
        searched = []

        def search(keyword, label=None):
            searched.append((keyword, label))
            return [{"name": "腰痛", "label": "Symptom"}]

        graph = FakeGraph(RESULT)
        qa = QA(client, graph, mode="agent", reasoning_effort="low", search=search)
        self.assertEqual(qa.ask("腰疼是什么病的症状"), "查询完成。")
        self.assertEqual(searched, [("腰疼", "Symptom")])
        self.assertEqual(graph.calls, [(CYPHER, {"name": "腰痛"})])
        first, second, third = client.requests
        self.assertEqual([tool["function"]["name"] for tool in first["tools"]], ["query_graph", "search_nodes"])
        self.assertEqual(json.loads(second["messages"][-1]["content"]),
                         {"candidates": [{"name": "腰痛", "label": "Symptom"}]})
        self.assertEqual(third["messages"][-4]["tool_calls"][0]["function"]["name"], "search_nodes")

    def call_with(self, arguments, call_id="s1"):
        return SimpleNamespace(id=call_id, type="function",
                              function=SimpleNamespace(name="search_nodes", arguments=arguments))

    def test_a_search_call_without_keyword_is_reported_to_the_model(self):
        # Models do leave out a required argument; the schema alone does not prevent it.
        for arguments in ("{}", '{"label": "Symptom"}'):
            with self.subTest(arguments=arguments):
                client = FakeOpenAI(completion(None, calls=[self.call_with(arguments)]), completion("答案。"))
                qa = QA(client, FakeGraph({"rows": [{"disease": "乳腺癌"}], "truncated": False}),
                        mode="agent", search=MockSideEffect(AssertionError("must not be called")))
                # The turn completes; with no evidence the app answers with its own refusal.
                self.assertIn("未找到足够的图谱证据", qa.ask("查图谱"))
                reply = json.loads(client.requests[1]["messages"][-1]["content"])
                self.assertEqual(reply, {"error": "参数无效：需要 keyword 字符串，label 可选。"})

    def test_a_turn_that_dies_of_a_defect_is_still_recorded(self):
        records = []
        client = FakeOpenAI(completion(None, calls=[tool_call("call-1")]))
        qa = QA(client, FailingGraph(RuntimeError("boom")), mode="agent", on_record=records.append)
        with self.assertRaises(RuntimeError):
            qa.ask("查图谱")
        self.assertEqual(len(records), 1)
        self.assertEqual((records[0]["status"], records[0]["question"]), ("failed", "查图谱"))
        self.assertIn("boom", records[0]["error"])

    def test_without_a_search_function_the_tool_is_not_offered(self):
        client = FakeOpenAI(completion(None, calls=[search_call("s1", "腰疼")]), completion("x"))
        qa = QA(client, FakeGraph(RESULT), mode="agent")
        self.assertIn("图谱查询失败", qa.ask("查图谱"))
        self.assertEqual([tool["function"]["name"] for tool in client.requests[0]["tools"]], ["query_graph"])

    def test_search_has_its_own_budget_and_bad_arguments_are_reported(self):
        calls = [search_call(f"s{i}", f"词{i}") for i in range(3)]
        calls.append(SimpleNamespace(id="bad", type="function", function=SimpleNamespace(
            name="search_nodes", arguments='{"keyword": 123}')))
        calls += [search_call(f"s{i}", f"词{i}") for i in (4, 5)]
        client = FakeOpenAI(completion(None, calls=calls), completion(None, calls=[tool_call("q1")]),
                            completion("答案。"))
        searched = []

        def search(keyword, label=None):
            searched.append(keyword)
            return [{"name": keyword, "label": "Disease"}]

        graph = FakeGraph(RESULT)
        qa = QA(client, graph, mode="agent", search=search)
        self.assertEqual(qa.ask("查图谱"), "答案。")
        replies = [json.loads(message["content"]) for message in client.requests[1]["messages"]
                   if message["role"] == "tool"]
        # Three good lookups and the malformed one spend the budget; the last two are refused.
        self.assertEqual(replies[:3], [{"candidates": [{"name": f"词{i}", "label": "Disease"}]} for i in range(3)])
        self.assertEqual(replies[3], {"error": "参数无效：需要 keyword 字符串，label 可选。"})
        self.assertEqual(replies[4:6], [{"error": "本轮已达到实体搜索上限。"}] * 2)
        self.assertEqual(searched, ["词0", "词1", "词2"])
        # Searching never spends the graph-query budget.
        self.assertEqual(len(graph.calls), 1)

    def test_search_failures_do_not_count_as_failed_graph_queries(self):
        client = FakeOpenAI(completion(None, calls=[search_call("s1", "词")]), completion("没有证据的回答"))
        qa = QA(client, FakeGraph({"rows": [], "truncated": False}), mode="agent",
                search=MockSideEffect(GraphQueryError("图谱连接失败")))
        answer = qa.ask("查图谱")
        self.assertIn("未找到足够的图谱证据", answer)
        self.assertEqual(json.loads(client.requests[1]["messages"][-1]["content"]), {"error": "实体搜索失败：图谱连接失败"})


class MockSideEffect:
    def __init__(self, error):
        self.error = error

    def __call__(self, *args, **kwargs):
        raise self.error


MISS = "MATCH (d:Disease)-[:has_symptom]->(s:Symptom {name: $symptom}) RETURN d.name AS disease"
HIT = "MATCH (d:Disease)-[:has_symptom]->(s:Symptom) WHERE s.name IN $names RETURN d.name AS disease"
EMPTY = {"rows": [], "truncated": False}


class RepairTests(unittest.TestCase):
    def test_workflow_repairs_once_when_nothing_is_found(self):
        client = FakeOpenAI(plan({"cypher": MISS, "parameters": {"symptom": "腰疼"}}),
                            plan({"cypher": HIT, "parameters": {"names": ["腰痛"]}}),
                            completion("腰痛可能与肾积水有关。"))
        searched, statuses = [], []

        def search(keyword, label=None):
            searched.append((keyword, label))
            return [{"name": "腰痛", "label": "Symptom"}]

        graph = FakeGraph(EMPTY, {"rows": [{"disease": "肾积水"}], "truncated": False})
        qa = QA(client, graph, search=search, on_status=statuses.append)
        self.assertEqual(qa.ask("腰疼可能是哪些疾病的症状？"), "腰痛可能与肾积水有关。")
        self.assertEqual(graph.calls, [(MISS, {"symptom": "腰疼"}), (HIT, {"names": ["腰痛"]})])
        self.assertEqual(searched, [("腰疼", None)])
        self.assertEqual(len(client.requests), 3)
        repair = json.loads(client.requests[1]["messages"][-1]["content"])
        self.assertEqual(repair["candidates"], {"腰疼": [{"name": "腰痛", "label": "Symptom"}]})
        self.assertEqual(repair["attempts"], [{"cypher": MISS, "parameters": {"symptom": "腰疼"},
                                               "outcome": "没有返回任何行"}])
        self.assertEqual(client.requests[1]["response_format"], {"type": "json_object"})
        self.assertEqual(statuses, ["正在理解问题", "正在查询图谱", "未能直接查到，正在尝试相近的实体",
                                    "正在查询图谱", "正在组织回答"])

    def test_repair_round_is_recorded_with_its_hints(self):
        records = []
        client = FakeOpenAI(plan({"cypher": MISS, "parameters": {"symptom": "腰疼"}}),
                            plan({"cypher": HIT, "parameters": {"names": ["腰痛"]}}), completion("答案。"))
        qa = QA(client, FakeGraph(EMPTY, {"rows": [{"disease": "肾积水"}], "truncated": False}),
                search=lambda keyword, label=None: [{"name": "腰痛", "label": "Symptom"}],
                on_record=records.append)
        qa.ask("腰疼可能是哪些疾病的症状？")
        self.assertEqual(records[-1]["repair"], {
            "after": 1, "candidates": {"腰疼": [{"name": "腰痛", "label": "Symptom"}]},
            "attempts": [{"cypher": MISS, "parameters": {"symptom": "腰疼"}, "outcome": "没有返回任何行"}]})
        self.assertEqual([query["parameters"] for query in records[-1]["queries"]],
                         [{"symptom": "腰疼"}, {"names": ["腰痛"]}])

    def test_workflow_skips_repair_when_any_evidence_exists(self):
        client = FakeOpenAI(plan(QUERY), completion("答案。"))
        search = MockSideEffect(AssertionError("search must not be called"))
        qa = QA(client, FakeGraph(RESULT), search=search)
        self.assertEqual(qa.ask("查一个疾病名称"), "答案。")
        self.assertEqual(len(client.requests), 2)

    def test_workflow_does_not_repair_an_empty_plan(self):
        client = FakeOpenAI(plan(), completion("不应被请求。"))
        qa = QA(client, FakeGraph(), search=lambda keyword, label=None: [{"name": "x", "label": "Disease"}])
        self.assertIn("未找到足够的图谱证据", qa.ask("今天天气怎么样？"))
        self.assertEqual(len(client.requests), 1)

    def test_workflow_survives_an_unusable_repair_plan(self):
        for content in ('{"queries": [', '{"queries": [{"cypher": " ", "parameters": {}}]}'):
            with self.subTest(content=content):
                client = FakeOpenAI(plan(QUERY), completion(content), completion("不应被请求。"))
                qa = QA(client, FakeGraph(EMPTY))
                self.assertIn("未找到足够的图谱证据", qa.ask("查无记录"))
                self.assertEqual(len(client.requests), 2)

    def test_workflow_reports_why_each_query_failed_and_ignores_an_identical_repeat(self):
        reason = "图谱查询执行失败：Neo.ClientError.Statement.SyntaxError：Variable `x` not defined"
        graph = FailingGraph(GraphQueryError(reason))
        client = FakeOpenAI(plan(QUERY), plan(QUERY), completion("x"))
        qa = QA(client, graph)
        self.assertIn("图谱查询失败", qa.ask("查图谱"))
        repair = json.loads(client.requests[1]["messages"][-1]["content"])
        self.assertEqual(repair["attempts"], [{"cypher": QUERY["cypher"], "parameters": QUERY["parameters"],
                                               "outcome": reason}])
        self.assertEqual(len(graph.calls), 1)


class StreamTests(unittest.TestCase):
    def test_streamed_answer_text_is_forwarded_and_matches_the_final_answer(self):
        answer = Chunks(lambda: iter([
            chunk(content=None), chunk(content="这是"), chunk(content="最终"), chunk(content="答案\x1b[31m。"),
            chunk(finish="stop", usage=USAGE), chunk(usage=USAGE)]))
        client = FakeOpenAI(plan(QUERY), answer)
        deltas, ends, records = [], [], []
        qa = QA(client, FakeGraph(RESULT), on_text=deltas.append, on_text_end=ends.append, on_record=records.append)
        self.assertEqual(qa.ask("问题"), "这是最终答案。")
        self.assertEqual(deltas, ["这是", "最终", "答案。"])
        self.assertEqual(ends, [True])
        planning, answering = client.requests
        self.assertNotIn("stream", planning)
        self.assertIs(answering["stream"], True)
        self.assertEqual(answering["stream_options"], {"include_usage": True})
        self.assertEqual(records[-1]["requests"][1]["prompt_tokens"], 30)

    def test_without_a_text_sink_nothing_is_streamed(self):
        client = FakeOpenAI(plan(QUERY), completion("答案。"))
        QA(client, FakeGraph(RESULT)).ask("问题")
        self.assertNotIn("stream", client.requests[1])

    def test_agent_tool_call_stream_accumulates_arguments_and_reasoning(self):
        first = Chunks(lambda: iter([
            chunk(reasoning="先"), chunk(reasoning="查"),
            chunk(call=call_delta(id="call-1", name="query_graph", arguments="")),
            chunk(call=call_delta(arguments='{"cypher": "MATCH (d:Disease {name: $name}) RETURN d.name AS name",')),
            chunk(call=call_delta(arguments=' "parameters": {"name": "示例疾病"}}')),
            chunk(finish="tool_calls", usage=USAGE)]))
        second = Chunks(lambda: iter([chunk(content="查询"), chunk(content="完成。"), chunk(finish="stop", usage=USAGE)]))
        client = FakeOpenAI(first, second)
        deltas, ends = [], []
        qa = QA(client, FakeGraph(RESULT), mode="agent", reasoning_effort="high",
                on_text=deltas.append, on_text_end=ends.append)
        self.assertEqual(qa.ask("查询实体"), "查询完成。")
        self.assertEqual(deltas, ["查询", "完成。"])
        self.assertEqual(ends, [True])
        assistant = client.requests[1]["messages"][-2]
        self.assertEqual(assistant["reasoning_content"], "先查")
        self.assertEqual(assistant["tool_calls"][0]["function"]["arguments"],
                         json.dumps({"cypher": "MATCH (d:Disease {name: $name}) RETURN d.name AS name",
                                     "parameters": {"name": "示例疾病"}}, ensure_ascii=False))
        self.assertEqual(client.requests[1]["stream"], True)

    def test_streamed_text_is_demoted_when_tool_calls_follow(self):
        first = Chunks(lambda: iter([
            chunk(content="我先查一下"),
            chunk(call=call_delta(id="call-1", name="query_graph", arguments=json.dumps(QUERY, ensure_ascii=False))),
            chunk(finish="tool_calls", usage=USAGE)]))
        second = Chunks(lambda: iter([chunk(content="答"), chunk(content="案"), chunk(finish="stop", usage=USAGE)]))
        client = FakeOpenAI(first, second)
        for live_text, expected in ((True, (["我先查一下", "答", "案"], [False, True])),
                                    (False, (["答", "案"], [True]))):
            with self.subTest(live_text=live_text):
                client.responses = deque([deepcopy(first), deepcopy(second)])
                client.requests.clear()
                deltas, ends = [], []
                qa = QA(client, FakeGraph(RESULT, RESULT), mode="agent", live_text=live_text,
                        on_text=deltas.append, on_text_end=ends.append)
                self.assertEqual(qa.ask("查询实体"), "答案")
                self.assertEqual((deltas, ends), expected)

    def test_text_without_evidence_is_demoted_and_replaced_by_the_refusal(self):
        client = FakeOpenAI(Chunks(lambda: iter([chunk(content="我猜是感冒"), chunk(finish="stop", usage=USAGE)])))
        deltas, ends = [], []
        qa = QA(client, FakeGraph(), mode="agent", live_text=True, on_text=deltas.append, on_text_end=ends.append)
        answer = qa.ask("未经查询的回答")
        self.assertIn("未找到足够的图谱证据", answer)
        self.assertEqual(deltas, ["我猜是感冒"])
        self.assertEqual(ends, [False])

    def test_interrupted_answer_stream_fails_the_turn(self):
        def broken():
            yield chunk(content="写了一半")
            raise RuntimeError("connection reset")
        client = FakeOpenAI(plan(QUERY), Chunks(broken))
        deltas, ends, records = [], [], []
        qa = QA(client, FakeGraph(RESULT), on_text=deltas.append, on_text_end=ends.append, on_record=records.append)
        with self.assertRaises(QAError) as caught:
            qa.ask("问题")
        self.assertEqual((caught.exception.kind, str(caught.exception)), ("interrupted", "回答被中断，请重试。"))
        # What arrived is the answer as far as it got, not commentary: it is closed as kept, so
        # that a page which keeps partial answers does not drop it with the failure.
        self.assertEqual((deltas, ends), (["写了一半"], [True]))
        self.assertEqual(records[-1]["status"], "failed")

    def test_a_stream_that_never_reports_finishing_is_interrupted(self):
        client = FakeOpenAI(plan(QUERY), Chunks(lambda: iter([chunk(content="没有结束标记")])))
        deltas, ends = [], []
        qa = QA(client, FakeGraph(RESULT), on_text=deltas.append, on_text_end=ends.append)
        with self.assertRaises(QAError) as caught:
            qa.ask("问题")
        self.assertEqual(caught.exception.kind, "interrupted")
        self.assertEqual((deltas, ends), (["没有结束标记"], [True]))

    def test_in_a_stream_the_reasoning_is_reported_before_the_answer_text(self):
        # A person reads the reasoning first, then the answer it produced. The stream only
        # reveals that the reasoning has ended with the first piece of text, so that is the
        # moment to report it.
        chunks = [chunk(reasoning="先"), chunk(reasoning="想"), chunk(content="答"),
                  chunk(content="案", finish="stop", usage=USAGE)]
        order = []
        client = FakeOpenAI(plan(QUERY), Chunks(lambda: iter(chunks)))
        qa = QA(client, FakeGraph(RESULT), on_reasoning=lambda text: order.append("思考:" + text),
                on_text=lambda text: order.append("文字:" + text))
        self.assertEqual(qa.ask("问题"), "答案")
        self.assertEqual(order, ["思考:先想", "文字:答", "文字:案"])

    def test_a_control_sequence_split_across_deltas_is_removed_whole(self):
        cases = [
            (["\x1b", "[31m红", "色\x1b[0m"], "红色"),      # split right after ESC
            (["\x1b[3", "1m红色"], "红色"),                 # split inside the sequence
            (["\x1b]", "0;标题\x07文本"], "文本"),            # an OSC title split after ESC ]
            (["\x1b红", "色"], "红色"),                      # a stray ESC must not eat the next character
        ]
        for deltas, expected in cases:
            with self.subTest(deltas=deltas):
                chunks = [chunk()] + [chunk(content=part) for part in deltas[:-1]]
                chunks.append(chunk(content=deltas[-1], finish="stop", usage=USAGE))
                client = FakeOpenAI(plan(QUERY), Chunks(lambda: iter(chunks)))
                seen, ends = [], []
                qa = QA(client, FakeGraph(RESULT), on_text=seen.append, on_text_end=ends.append)
                self.assertEqual(qa.ask("问题"), expected)
                self.assertEqual("".join(seen), expected)
                self.assertEqual(ends, [True])

    def test_a_failure_before_the_first_chunk_keeps_its_own_cause(self):
        client = FakeOpenAI(plan(QUERY), openai.APIConnectionError(request=httpx.Request("POST", "https://x")))
        qa = QA(client, FakeGraph(RESULT), on_text=lambda delta: None, on_text_end=lambda final: None)
        with self.assertRaises(QAError) as caught:
            qa.ask("问题")
        self.assertEqual(caught.exception.kind, "network")


class StatusTests(unittest.TestCase):
    def test_status_events_report_workflow_progress_without_repetition(self):
        client = FakeOpenAI(plan(QUERY, QUERY), completion("答案。"))
        statuses = []
        QA(client, FakeGraph(RESULT, RESULT), on_status=statuses.append).ask("问题")
        self.assertEqual(statuses, ["正在理解问题", "正在查询图谱", "正在组织回答"])

    def test_status_events_report_agent_progress(self):
        client = FakeOpenAI(completion(None, calls=[search_call("s1", "词"), tool_call("q1")]), completion("答案。"))
        statuses = []
        qa = QA(client, FakeGraph(RESULT), mode="agent", on_status=statuses.append,
                search=lambda keyword, label=None: [{"name": "词", "label": "Disease"}])
        qa.ask("问题")
        self.assertEqual(statuses, ["正在理解问题", "正在查找相近的实体", "正在查询图谱", "正在思考下一步"])

    def test_agent_drops_whole_old_turns_when_history_grows(self):
        responses = []
        for index in range(8):
            responses.extend([
                completion(calls=[tool_call(f"call_{index}")], finish_reason="tool_calls"),
                completion(f"回答 {index}"),
            ])
        responses.append(completion("未经查询的回答"))
        result = {"rows": [{"name": "药" * 2000}] * 5, "truncated": True}
        client = FakeOpenAI(*responses)
        qa = QA(client, FakeGraph(*([result] * 8)), mode="agent", multi_turn=True)

        for index in range(8):
            self.assertEqual(qa.ask(f"问题 {index}"), f"回答 {index}")
        qa.ask("追问")

        replay = client.requests[-1]["messages"][1:-1]
        retained = len(replay) // 4
        self.assertTrue(0 < retained < 8)
        self.assertEqual([message["role"] for message in replay],
                         ["user", "assistant", "tool", "assistant"] * retained)
        self.assertEqual([json.loads(message["content"])["question"] for message in replay[::4]],
                         [f"问题 {index}" for index in range(8 - retained, 8)])
        for index, call, reply in zip(range(8 - retained, 8), replay[1::4], replay[2::4]):
            self.assertEqual(call["tool_calls"][0]["id"], f"call_{index}")
            self.assertEqual(reply["tool_call_id"], f"call_{index}")


if __name__ == "__main__":
    unittest.main()
