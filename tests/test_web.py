import json
import os
import random
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

try:
    from fastapi import Response
    from fastapi.testclient import TestClient
    from web_app import create_app
except ImportError:  # The web extra is optional; the terminal QA is not.
    TestClient = None

import graph_explore
from cypher_graph import GraphQueryError
from session_record import load_record, read_header, replay_turns
from support import NEIGHBOURS, POOL, SIMILAR, FakeGraph, chunk, group, search_call, search_table, streaming

MISS = 'MATCH (d:Disease)-[:has_symptom]->(s:Symptom {name: $symptom}) RETURN d.name AS disease'
HIT = 'MATCH (d:Disease)-[:has_symptom]->(s:Symptom) WHERE s.name IN $names RETURN d.name AS disease'
LOCAL = 'http://127.0.0.1'


def completion(content, *, calls=None, reasoning='模拟推理', finish_reason='stop'):
    message = SimpleNamespace(content=content, reasoning_content=reasoning, tool_calls=calls)
    usage = SimpleNamespace(prompt_tokens=30, completion_tokens=10,
                            prompt_cache_hit_tokens=20, prompt_cache_miss_tokens=10)
    return SimpleNamespace(choices=[SimpleNamespace(message=message, finish_reason=finish_reason)], usage=usage)


def graph_call(cypher='MATCH (d:Disease) RETURN d.name AS disease', call_id='call-1'):
    return SimpleNamespace(id=call_id, type='function', function=SimpleNamespace(
        name='query_graph', arguments=json.dumps({'cypher': cypher, 'parameters': {}})))


def parse_sse(text):
    events = []
    for block in text.split('\n\n'):
        name, data = None, []
        for line in block.splitlines():
            if line.startswith('event: '):
                name = line[7:]
            elif line.startswith('data: '):
                data.append(line[6:])
        if name and data:
            events.append((name, json.loads('\n'.join(data))))
    return events


@unittest.skipUnless(TestClient is not None, '需要安装 web 依赖：uv sync --extra web')
class WebTest(unittest.TestCase):
    def setUp(self):
        self._directory = TemporaryDirectory()
        self.sessions = Path(self._directory.name)
        self.llm = MagicMock()
        self.graph = MagicMock()
        self.graph.query.return_value = {'rows': [{'disease': '乳腺癌'}], 'truncated': False}
        self.graph.read.return_value = []
        self.search = lambda keyword, label=None: graph_explore.search_nodes(self.graph, keyword, label)
        self.app = create_app(client=self.llm, graph=self.graph, sessions_dir=self.sessions)
        self.http = TestClient(self.app, base_url=LOCAL)

    def tearDown(self):
        self._directory.cleanup()

    def create(self, mode='workflow', effort='low', http=None):
        http = http or self.http
        response = http.post('/api/conversations', json={'mode': mode, 'effort': effort})
        self.assertEqual(response.status_code, 201, response.text)
        return response.json()['conversation']

    def ask(self, conversation_id, question='乳腺癌的症状有哪些？'):
        return self.ask_on(self.http, conversation_id, question)

    def ask_on(self, http, conversation_id, question):
        response = http.post(f'/api/conversations/{conversation_id}/turns', json={'question': question})
        self.assertEqual(response.status_code, 200, response.text)
        return parse_sse(response.text)

    def view(self, conversation_id):
        response = self.http.get(f'/api/conversations/{conversation_id}')
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()['conversation']

    def path(self, conversation_id):
        return self.sessions / f'{conversation_id}.jsonl'

    def graph_with(self, *tables):
        """Route graph.read() to canned rows, as the real graph would answer each Cypher query."""
        fake = FakeGraph(*tables)
        self.graph.read.side_effect = fake.read
        return fake

    def client_with_search(self, **options):
        app = create_app(client=self.llm, graph=self.graph, sessions_dir=self.sessions,
                         search=self.search, **options)
        return TestClient(app, base_url=LOCAL)

    def test_status_search_and_node_endpoints(self):
        fake = self.graph_with(
            search_table(('腰痛', 'Symptom'), ('腰背痛', 'Symptom')),
            (NEIGHBOURS, [group('has_symptom', 'Disease', ['肾积水'], direction='in', total=14)]),
            (r'properties\(n\)', lambda cypher, parameters: [{'props': {'name': '腰痛'}}] if parameters['name'] == '腰痛' else []),
            (r'labels\(n\)\[0\] AS label, count\(\*\)', [{'label': 'Symptom', 'n': 5998}]),
            (r'MATCH \(\)-\[r\]->\(\) RETURN count', [{'n': 291112}]),
            (r'ORDER BY facts DESC', lambda cypher, parameters: [{'name': '休克', 'facts': 266}]))
        status = {'graph': {'read_only': True, 'nodes': 5998, 'relationships': 291112,
                            'labels': {'Symptom': 5998}},
                  'top_diseases': [{'name': '休克', 'facts': 266}]}
        self.assertEqual(self.http.get('/api/status').json(), status)
        self.assertEqual(self.http.get('/api/status').json(), status)
        self.assertEqual(sum('labels(n)[0] AS label' in cypher for cypher, _ in fake.calls), 1)

        candidate = {'candidates': [{'name': '腰痛', 'label': 'Symptom'}]}
        self.assertEqual(self.http.get('/api/search?q=腰疼').json(), candidate)  # colloquial spelling
        self.assertEqual(self.http.get('/api/search?q=腰&label=Symptom&limit=1').json(), candidate)
        for query in ('q=', 'q=' + 'x' * 51, 'q=腰&label=Nope', 'q=腰&limit=0', 'q=腰&limit=21'):
            with self.subTest(query=query):
                self.assertEqual(self.http.get(f'/api/search?{query}').status_code, 422)

        node = self.http.get('/api/node?label=Symptom&name=腰痛').json()
        self.assertEqual(node['card']['name'], '腰痛')
        self.assertEqual(node['card']['groups'][0]['label'], '有此症状的疾病')
        self.assertEqual(node['graph']['hubs'], [{'name': '腰痛', 'label': 'Symptom'}])
        self.assertEqual([(edge['to'], edge['direction']) for edge in node['graph']['edges']],
                         [('Disease:肾积水', 'in')])
        self.assertEqual(self.http.get('/api/node?label=Symptom&name=不存在').status_code, 404)
        self.assertEqual(self.http.get('/api/node?label=Nope&name=腰痛').status_code, 422)
        # The landing page asks for only a few neighbours per relationship.
        small = self.http.get('/api/node?label=Symptom&name=腰痛&per=1').json()['graph']
        self.assertEqual(len(small['edges']), 1)
        self.assertEqual(small['truncated'], [{'name': '腰痛', 'type': 'has_symptom', 'direction': 'in',
                                              'title': '有此症状的疾病', 'total': 14}])
        for query in ('per=0', 'per=21'):
            with self.subTest(query=query):
                self.assertEqual(self.http.get(f'/api/node?label=Symptom&name=腰痛&{query}').status_code, 422)

        self.graph.read.side_effect = GraphQueryError('图谱连接失败')
        for path in ('/api/search?q=腰痛', '/api/node?label=Symptom&name=腰痛'):
            response = self.http.get(path)
            self.assertEqual((response.status_code, response.json()), (503, {'detail': '图谱连接失败'}))

    def test_turn_evidence_graph_is_derived_from_the_recorded_queries(self):
        self.graph_with(search_table(('乳腺癌', 'Disease')),
                        (NEIGHBOURS, [group('has_symptom', 'Symptom', ['乳房肿块', '剧痛'])]))
        self.graph.query.return_value = {'rows': [{'symptom': '乳房肿块'}], 'truncated': False}
        self.llm.chat.completions.create.side_effect = streaming(
            completion('{"queries":[{"cypher":"MATCH (d:Disease {name: $name})-[:has_symptom]->(s:Symptom) '
                       'RETURN s.name AS symptom","parameters":{"name":"乳腺癌"}}]}'),
            completion('这是最终答案。'))
        conversation = self.create()
        events = self.ask(conversation['id'])

        self.assertEqual([name for name, _ in events][-2:], ['graph', 'turn'])
        evidence = events[-2][1]
        self.assertEqual(evidence['hubs'], [{'name': '乳腺癌', 'label': 'Disease'}])
        self.assertEqual([(node['name'], node['hit']) for node in evidence['nodes']],
                         [('乳腺癌', True), ('乳房肿块', True), ('剧痛', False)])
        stored = self.http.get(f"/api/conversations/{conversation['id']}/turns/0/graph")
        self.assertEqual(stored.json(), {'graph': evidence})
        self.assertEqual(self.http.get(f"/api/conversations/{conversation['id']}/turns/3/graph").status_code, 404)
        self.assertEqual(self.http.get('/api/conversations/not-an-id/turns/0/graph').status_code, 404)

    def test_quiz_round_trip_hides_then_reveals_the_answer(self):
        self.graph_with((r'rand\(\)', POOL), (r'<-\[:has_symptom\]-\(o:Disease\)', SIMILAR),
                        (NEIGHBOURS, [group('has_symptom', 'Symptom', ['s1', 's2', 's3', 's4', 's5'])]))
        http = self.client_with_search(quiz_rng=random.Random(7))
        quiz = http.get('/api/quiz').json()['quiz']
        self.assertEqual(sorted(quiz), ['clues', 'id', 'options', 'symptom_count'])
        self.assertEqual(len(quiz['clues']), 4)
        self.assertTrue(all('甲病' not in clue for clue in quiz['clues']), quiz['clues'])
        self.assertEqual(len(quiz['options']), 4)
        self.assertIn('甲病', quiz['options'])

        right = http.post(f"/api/quiz/{quiz['id']}/check", json={'answer': '甲病'}).json()
        self.assertEqual(right['result'], {'correct': True, 'answer': '甲病', 'picked': '甲病',
                                           'shared': [], 'clues': quiz['clues']})
        reveal = right['graph']
        self.assertEqual(reveal['hubs'], [{'name': '甲病', 'label': 'Disease'}])
        self.assertEqual({node['name'] for node in reveal['nodes'] if node['hit']} - {'甲病'},
                         set(quiz['clues']))

        wrong = next(name for name in quiz['options'] if name != '甲病')
        result = http.post(f"/api/quiz/{quiz['id']}/check", json={'answer': wrong}).json()['result']
        self.assertEqual((result['correct'], result['picked']), (False, wrong))
        self.assertEqual(result['answer'], '甲病')

        self.assertEqual(http.post('/api/quiz/nope/check', json={'answer': '甲病'}).status_code, 404)
        self.assertEqual(http.post(f"/api/quiz/{quiz['id']}/check", json={'answer': 5}).status_code, 422)

    def test_cross_origin_and_foreign_host_requests_are_rejected(self):
        conversation = self.create()
        evil = {'Origin': 'https://evil.example'}
        self.assertEqual(self.http.get('/api/conversations', headers=evil).status_code, 403)
        self.assertEqual(self.http.get('/api/status', headers={'Sec-Fetch-Site': 'cross-site'}).status_code, 403)
        self.assertEqual(self.http.post(f"/api/conversations/{conversation['id']}/turns",
                                        json={'question': '替我花掉密钥额度'}, headers=evil).status_code, 403)
        self.assertEqual(self.view(conversation['id'])['turns'], [])
        self.assertEqual(TestClient(self.app, base_url='http://attacker.example:8000').get('/api/status').status_code, 403)

        self.assertEqual(self.http.get('/api/conversations', headers={'Origin': LOCAL}).status_code, 200)
        self.assertEqual(self.http.get('/', headers={'Sec-Fetch-Site': 'same-origin'}).status_code, 200)
        self.assertEqual(self.http.get('/', headers={'Sec-Fetch-Site': 'none'}).status_code, 200)
        for host in ('localhost:8000', '127.0.0.1:8000', '[::1]:8000'):
            with self.subTest(host=host):
                local = TestClient(self.app, base_url=f'http://{host}')
                self.assertEqual(local.get('/api/conversations').status_code, 200)

    def test_turn_stream_carries_status_text_and_graph_events(self):
        self.graph_with(search_table(('腰痛', 'Symptom')))
        self.llm.chat.completions.create.side_effect = streaming(
            completion(None, calls=[search_call('s1', '腰疼')], reasoning='先找名称'),
            completion(None, calls=[graph_call()], reasoning='再查询'),
            completion('查询完成。', reasoning='作答'))
        http = self.client_with_search()
        conversation = self.create(mode='agent', http=http)
        events = self.ask_on(http, conversation['id'], '腰疼是什么病的症状')
        names = [name for name, _ in events]

        self.assertEqual(names[0], 'status')
        self.assertEqual(names[-2:], ['graph', 'turn'])
        search = next(data for name, data in events if name == 'search')
        self.assertEqual(search, {'keyword': '腰疼', 'label': None,
                                  'candidates': [{'name': '腰痛', 'label': 'Symptom'}]})
        # Reasoning arrives with each completion; after a tool result the next request may query again or answer.
        self.assertEqual(names, ['status', 'step', 'status', 'search', 'status', 'step', 'status', 'step', 'status',
                          'step', 'text', 'text_end', 'graph', 'turn'])
        self.assertEqual([data['text'] for name, data in events if name == 'status'],
                         ['正在理解问题', '正在查找相近的实体', '正在思考下一步', '正在查询图谱', '正在思考下一步'])
        self.assertEqual(''.join(data['delta'] for name, data in events if name == 'text'), '查询完成。')
        self.assertEqual([data for name, data in events if name == 'text_end'], [{'final': True}])

        turn = events[-1][1]
        self.assertEqual([step['kind'] for step in turn['steps']],
                         ['reasoning', 'search', 'reasoning', 'query', 'reasoning'])
        self.assertEqual(turn['steps'][1]['candidates'], [{'name': '腰痛', 'label': 'Symptom'}])
        self.assertEqual(turn['steps'][3]['result']['rows'], [{'disease': '乳腺癌'}])

    def test_workflow_repair_round_is_shown_as_a_step(self):
        self.graph_with(search_table(('腰痛', 'Symptom')))
        miss = {'cypher': MISS, 'parameters': {'symptom': '腰疼'}}
        hit = {'cypher': HIT, 'parameters': {'names': ['腰痛']}}
        self.llm.chat.completions.create.side_effect = streaming(
            completion(json.dumps({'queries': [miss]}, ensure_ascii=False), reasoning='规划推理'),
            completion(json.dumps({'queries': [hit]}, ensure_ascii=False), reasoning='修正推理'),
            completion('答案。', reasoning='作答推理'))
        self.graph.query.side_effect = [
            {'rows': [], 'truncated': False, 'executed_cypher': MISS + '\nLIMIT 101'},
            {'rows': [{'disease': '肾积水'}], 'truncated': False, 'executed_cypher': HIT + '\nLIMIT 101'}]
        http = self.client_with_search()
        conversation = self.create(http=http)
        events = self.ask_on(http, conversation['id'], '腰疼可能是哪些疾病的症状？')

        kinds = ['reasoning', 'query', 'reasoning', 'repair', 'query', 'reasoning']
        steps = events[-1][1]['steps']
        self.assertEqual([step['kind'] for step in steps], kinds)
        self.assertEqual(steps[1]['result'], {'rows': [], 'truncated': False})
        self.assertEqual(steps[3], {'kind': 'repair', 'index': 0,
                                    'candidates': {'腰疼': [{'name': '腰痛', 'label': 'Symptom'}]},
                                    'attempts': [{'cypher': MISS, 'parameters': {'symptom': '腰疼'},
                                                  'outcome': '没有返回任何行'}]})
        self.assertEqual(steps[4]['result']['rows'], [{'disease': '肾积水'}])
        restarted = TestClient(create_app(client=self.llm, graph=self.graph, sessions_dir=self.sessions),
                               base_url=LOCAL)
        stored = restarted.get(f"/api/conversations/{conversation['id']}").json()['conversation']['turns'][0]
        self.assertEqual([step['kind'] for step in stored['steps']], kinds)

    def test_conversations_are_created_listed_and_deleted(self):
        with patch.dict(os.environ, {'DEEPSEEK_REASONING_EFFORT': 'high'}):
            self.assertEqual(self.http.get('/api/config').json(), {'default_effort': 'high'})

        conversation = self.create(mode='agent', effort='low')
        header = read_header(self.path(conversation['id']))
        self.assertEqual((header['mode'], header['effort']), ('agent', 'low'))
        self.assertEqual(header['thinking'], True)

        listed = self.http.get('/api/conversations').json()['conversations']
        self.assertEqual([(item['id'], item['title']) for item in listed], [(conversation['id'], '新对话')])

        view = self.view(conversation['id'])
        self.assertEqual(view['turns'], [])
        self.assertTrue(view['resumable'])
        self.assertIsNone(view['pending'])

        self.assertEqual(self.http.delete(f"/api/conversations/{conversation['id']}").status_code, 204)
        self.assertFalse(self.path(conversation['id']).exists())
        self.assertEqual(self.http.get(f"/api/conversations/{conversation['id']}").status_code, 404)
        self.assertEqual(self.http.delete(f"/api/conversations/{conversation['id']}").status_code, 404)
        self.assertEqual(self.http.get('/api/conversations/not-an-id').status_code, 404)
        self.assertEqual(self.http.post('/api/conversations', json={'mode': 'chat'}).status_code, 422)
        self.assertEqual(self.http.post('/api/conversations', json={'effort': 'minimal'}).status_code, 422)

    def test_an_answer_cut_short_is_closed_as_kept_so_the_page_keeps_its_partial_text(self):
        def create(**request):
            if not request.get('stream'):
                return completion('{"queries":[{"cypher":"MATCH (d:Disease) RETURN d.name AS disease",'
                                  '"parameters":{}}]}')
            def pieces():
                yield chunk(content='写了一半')
                raise RuntimeError('connection reset')
            return pieces()
        self.llm.chat.completions.create.side_effect = create
        conversation = self.create()
        events = self.ask(conversation['id'])

        # Closed as commentary, the page would drop the half-written answer with the failure.
        self.assertEqual([name for name, _ in events][-4:], ['text', 'text_end', 'graph', 'turn'])
        self.assertEqual([data for name, data in events if name == 'text_end'], [{'final': True}])
        turn = events[-1][1]
        self.assertEqual((turn['status'], turn['answer'], turn['error']),
                         ('failed', None, '回答被中断，请重试。'))

    def test_turns_reject_empty_and_overlong_questions(self):
        conversation = self.create()
        for question in ('', '   ', 'x' * 4001):
            response = self.http.post(f"/api/conversations/{conversation['id']}/turns",
                                      json={'question': question})
            self.assertEqual(response.status_code, 422)
        self.assertEqual(self.view(conversation['id'])['turns'], [])

    def test_serves_the_single_page_ui(self):
        page = self.http.get('/')
        self.assertEqual(page.status_code, 200)
        self.assertEqual(page.headers['cache-control'], 'no-cache')
        self.assertIn('医学知识图谱问答', page.text)
        # A second line behind rendering everything as text: nothing loads from another origin.
        self.assertEqual(page.headers['content-security-policy'],
                         "default-src 'self'; img-src 'self' data:")
        # No number about the graph is typed into the page; the UI reads them from /api/status.
        self.assertNotIn('44,111', page.text)
        self.assertNotIn('热度', page.text)
        for asset in ('styles.css', 'app.js', 'graph-view.js', 'inspector.js', 'quiz.js', 'infer.js'):
            response = self.http.get(f'/assets/{asset}')
            self.assertEqual(response.status_code, 200, asset)
            # An updated script must never hide behind a copy the browser kept.
            self.assertEqual(response.headers['cache-control'], 'no-cache')
            self.assertEqual(response.headers['content-security-policy'],
                             "default-src 'self'; img-src 'self' data:")
            # Modules only load with a JavaScript MIME type.
            if asset.endswith('.js'):
                self.assertIn('javascript', response.headers['content-type'])

    def test_workflow_turn_streams_ordered_steps_and_survives_restart(self):
        self.llm.chat.completions.create.side_effect = streaming(
            completion('{"queries":[{"cypher":"MATCH (d:Disease) RETURN d.name AS disease",'
                       '"parameters":{}}]}', reasoning='规划推理'),
            completion('这是最终答案。', reasoning='作答推理'),
        )
        conversation = self.create()
        events = self.ask(conversation['id'])

        # Status lines and the streamed answer travel with the steps; the evidence graph precedes the turn.
        self.assertEqual([name for name, _ in events],
                         ['status', 'step', 'status', 'step', 'status', 'step', 'text', 'text_end',
                          'graph', 'turn'])
        steps = [data for name, data in events if name == 'step']
        self.assertEqual([step['kind'] for step in steps], ['reasoning', 'query', 'reasoning'])
        self.assertEqual(steps[0]['text'], '规划推理')
        self.assertEqual(steps[1]['cypher'], 'MATCH (d:Disease) RETURN d.name AS disease')
        self.assertEqual(steps[1]['result']['rows'], [{'disease': '乳腺癌'}])
        self.assertEqual(steps[2]['text'], '作答推理')

        turn = events[-1][1]
        self.assertEqual(turn['answer'], '这是最终答案。')
        self.assertEqual(turn['status'], 'completed')
        self.assertEqual(turn['usage']['prompt_tokens'], 60)
        self.assertEqual(turn['usage']['completion_tokens'], 20)
        self.assertEqual(turn['usage']['prompt_cache_hit_tokens'], 40)
        self.assertEqual([step['kind'] for step in turn['steps']], ['reasoning', 'query', 'reasoning'])

        restarted = TestClient(create_app(client=self.llm, graph=self.graph, sessions_dir=self.sessions),
                               base_url=LOCAL)
        view = restarted.get(f"/api/conversations/{conversation['id']}").json()['conversation']
        self.assertEqual(view['title'], '乳腺癌的症状有哪些？')
        self.assertEqual([turn['question'] for turn in view['turns']], ['乳腺癌的症状有哪些？'])
        self.assertEqual([step['kind'] for step in view['turns'][0]['steps']], ['reasoning', 'query', 'reasoning'])
        self.assertEqual(view['turns'][0]['steps'][0]['text'], '规划推理')
        self.assertEqual(view['turns'][0]['steps'][2]['text'], '作答推理')

    def test_agent_turn_replays_completed_turns_into_the_next_request(self):
        self.llm.chat.completions.create.side_effect = streaming(
            completion(None, calls=[graph_call()], reasoning='第一轮推理'),
            completion('第一轮答案。', reasoning='第一轮作答'),
            completion(None, calls=[graph_call(call_id='call-2')], reasoning='第二轮推理'),
            completion('第二轮答案。', reasoning='第二轮作答'),
        )
        conversation = self.create(mode='agent')
        self.assertEqual(self.ask(conversation['id'], '第一问')[-1][1]['answer'], '第一轮答案。')
        self.assertEqual(self.ask(conversation['id'], '第二问')[-1][1]['answer'], '第二轮答案。')

        requests = [call.kwargs for call in self.llm.chat.completions.create.call_args_list]
        messages = requests[2]['messages']
        self.assertEqual(len(messages), 6)
        self.assertEqual(messages[0]['role'], 'system')
        self.assertEqual(json.loads(messages[1]['content']), {'question': '第一问'})
        self.assertEqual(messages[2]['tool_calls'][0]['function']['name'], 'query_graph')
        self.assertEqual(messages[2]['reasoning_content'], '第一轮推理')
        self.assertEqual(messages[3]['role'], 'tool')
        self.assertEqual(messages[4]['content'], '第一轮答案。')
        self.assertEqual(json.loads(messages[-1]['content']), {'question': '第二问'})

    def test_failed_query_is_visible_in_the_recorded_turn(self):
        self.llm.chat.completions.create.side_effect = streaming(
            completion('{"queries":[{"cypher":"MATCH (d:Disease) RETURN d.name AS disease",'
                       '"parameters":{}}]}'),
            completion('{"queries":[]}'),  # the correction round has nothing better to try
        )
        self.graph.query.side_effect = GraphQueryError('图谱连接失败')
        conversation = self.create()
        turn = self.ask(conversation['id'])[-1][1]

        self.assertEqual(turn['status'], 'failed')
        self.assertIn('图谱查询失败', turn['answer'])
        self.assertEqual([step['kind'] for step in turn['steps']], ['reasoning', 'query', 'reasoning', 'repair'])
        self.assertIn('error', turn['steps'][1]['result'])
        self.assertEqual(turn['steps'][3]['attempts'][0]['outcome'], '图谱连接失败')
        self.assertEqual(self.view(conversation['id'])['turns'][0]['steps'][1]['result']['error'],
                         turn['steps'][1]['result']['error'])

    def test_a_model_failure_still_persists_a_failed_turn(self):
        self.llm.chat.completions.create.side_effect = RuntimeError('boom')
        conversation = self.create()
        turn = self.ask(conversation['id'])[-1][1]

        self.assertEqual(turn['status'], 'failed')
        self.assertIn('模型请求失败', turn['error'])
        self.assertEqual(len(self.view(conversation['id'])['turns']), 1)

    def test_a_turn_ends_even_when_its_response_is_never_streamed(self):
        # A client that disappears before the server starts sending leaves the body generator
        # unstarted; the turn must still run to its end and give the conversation back.
        conversation = self.create()
        with patch("web_app.StreamingResponse", lambda *args, **kwargs: Response(status_code=200)):
            response = self.http.post(f"/api/conversations/{conversation['id']}/turns",
                                      json={"question": "没有发出去的问题"})
            self.assertEqual(response.status_code, 200)
        for _ in range(200):                  # the turn finishes on its own, in its own thread
            if self.view(conversation["id"])["pending"] is None:
                break
            time.sleep(0.05)
        self.assertIsNone(self.view(conversation["id"])["pending"])
        self.assertEqual([turn["question"] for turn in self.view(conversation["id"])["turns"]],
                         ["没有发出去的问题"])
        self.llm.chat.completions.create.side_effect = [completion('没有证据的回答')]
        self.assertEqual(self.http.post(f"/api/conversations/{conversation['id']}/turns",
                                       json={"question": "下一个问题"}).status_code, 200)

    def test_only_one_turn_runs_at_a_time(self):
        conversation = self.create()
        store = self.app.state.conversations
        store.begin(conversation['id'], '正在处理')
        try:
            self.assertEqual(self.view(conversation['id'])['pending']['question'], '正在处理')
            response = self.http.post(f"/api/conversations/{conversation['id']}/turns",
                                      json={'question': '另一个问题'})
            self.assertEqual(response.status_code, 409)
            self.assertEqual(self.http.delete(f"/api/conversations/{conversation['id']}").status_code, 409)
        finally:
            store.end(conversation['id'])
        self.assertEqual(self.http.delete(f"/api/conversations/{conversation['id']}").status_code, 204)

    def test_unreadable_agent_record_is_browsable_but_not_continuable(self):
        conversation = self.create(mode='agent')
        with open(self.path(conversation['id']), 'a', encoding='utf-8') as file:
            file.write('{"event": "turn", "question": "坏行"}\n')

        view = self.view(conversation['id'])
        self.assertFalse(view['resumable'])
        self.assertTrue(view['resume_error'])
        self.assertEqual(view['turns'], [])
        response = self.http.post(f"/api/conversations/{conversation['id']}/turns",
                                  json={'question': '继续'})
        self.assertEqual(response.status_code, 409)

    def test_cli_loader_accepts_a_web_agent_record(self):
        self.llm.chat.completions.create.side_effect = streaming(
            completion(None, calls=[graph_call()]),
            completion('答案。'),
        )
        conversation = self.create(mode='agent')
        self.ask(conversation['id'])

        source = load_record(self.path(conversation['id']), reasoning_effort='low', warn=self.fail)
        self.assertEqual(len(list(replay_turns(source))), 1)

    def test_consultations_and_reverse_infer_stream_report_and_guidance(self):
        self.assertEqual(self.http.get('/api/consultations').json(), {'consultations': []})
        self.assertEqual(self.http.post('/api/infer', json={}).status_code, 422)

        empty_conv = self.create()
        active_conv = self.create()
        self.llm.chat.completions.create.side_effect = streaming(
            completion('{"queries":[{"cypher":"MATCH (d:Disease)-[:has_symptom]->(s:Symptom {name: $symptom}) '
                       'RETURN d.name AS disease","parameters":{"symptom":"口渴"}}]}'),
            completion('口渴可见于糖尿病等。'),
        )
        self.ask(active_conv['id'], '最近总是口渴多尿是怎么回事？')

        consultations = self.http.get('/api/consultations').json()['consultations']
        self.assertEqual([item['id'] for item in consultations], [active_conv['id']])
        self.assertNotIn(empty_conv['id'], [item['id'] for item in consultations])
        self.assertEqual(consultations[0]['questions'], ['最近总是口渴多尿是怎么回事？'])

        self.graph_with(
            search_table(('口渴', 'Symptom'), ('多尿', 'Symptom'), ('糖尿病', 'Disease')),
            (r'WHERE s\.name IN \$symptoms',
             [{'name': '糖尿病', 'matched': ['口渴', '多尿'], 'hits': 2, 'total_symptoms': 5}]),
            (r'properties\(n\)', [{'props': {'name': '糖尿病', 'cure_department': ['内分泌科'],
                                             'cure_way': ['饮食控制'], 'prevent': '规律作息。'}}]),
            (NEIGHBOURS, [group('has_symptom', 'Symptom', ['口渴', '多尿']),
                          group('need_check', 'Check', ['空腹血糖']),
                          group('do_eat', 'Food', ['苦瓜']),
                          group('no_eat', 'Food', ['白糖'])]),
        )
        self.llm.chat.completions.create.side_effect = streaming(
            completion('{"symptoms":["口渴","多尿"],"diseases":[]}'),
            completion('【线索综合推测】提示关注糖尿病。\n【就医准备建议】建议挂内分泌科查空腹血糖。\n【生活与饮食建议】宜吃苦瓜，忌吃白糖。'),
        )
        response = self.http.post('/api/infer', json={'conversation_ids': [active_conv['id']], 'extra_text': ''})
        self.assertEqual(response.status_code, 200, response.text)
        events = parse_sse(response.text)
        names = [name for name, _ in events]
        self.assertIn('report', names)
        self.assertEqual(names[-1], 'done')

        report = next(data for name, data in events if name == 'report')
        self.assertEqual(report['symptoms'], ['口渴', '多尿'])
        self.assertEqual(report['candidates'][0]['name'], '糖尿病')
        self.assertEqual(report['visit']['departments'], ['内分泌科'])
        self.assertEqual(report['visit']['checks'], ['空腹血糖'])
        self.assertEqual(report['lifestyle']['do_eat'], ['苦瓜'])
        self.assertEqual(report['lifestyle']['no_eat'], ['白糖'])
        advice_text = ''.join(data['delta'] for name, data in events if name == 'text')
        self.assertIn('【就医准备建议】', advice_text)
        self.assertIn('【生活与饮食建议】', advice_text)
