#!/usr/bin/env python3
import argparse
import json
import os
import sys
import time
from contextlib import nullcontext
from pathlib import Path

from dotenv import load_dotenv
from openai import OpenAI

import graph_explore
from cypher_graph import CypherGraph, GraphQueryError
from llm_qa import QA, QAError
from session_record import RecordError, load_record, record_file, replay_turns
from style import Progress, Style


def _trace_query(cypher, parameters, result):
    print(f'[Cypher] {cypher}', file=sys.stderr)
    print(f'[参数] {json.dumps(parameters, ensure_ascii=False)}', file=sys.stderr)
    print(f'[Neo4j] {json.dumps(result["rows"], ensure_ascii=False)}', file=sys.stderr)
    if result['truncated']:
        print('[Neo4j] 结果已截断。', file=sys.stderr)


def _trace_reasoning(text):
    visible = ''.join(char for char in text if char.isprintable() or char == '\n')
    print(f'[DeepSeek 推理] {visible}', file=sys.stderr)


def _search_line(keyword, candidates):
    names = '、'.join(f"{item['name']}({graph_explore.LABEL_NAMES.get(item['label'], item['label'])})"
                     for item in candidates)
    return f'[搜索] {keyword} → {names or "没有相近的名称"}'


def _trace_search(keyword, label, candidates):
    print(_search_line(keyword, candidates), file=sys.stderr)


class Console:
    """Styled output for one run: progress, traces and the streamed answer.

    stdout carries the answer and nothing else; progress, traces and summaries go to stderr.
    """

    def __init__(self, style, *, out, err, show=False, live=False):
        self.style, self.out, self.err, self.show, self.live = style, out, err, show, live
        self.progress = Progress(style, err)
        self.queries = self.searches = 0
        self.started = 0.0
        self._text = []
        self._final = False

    def prompt(self):
        self.err.write(self.style.role('你', '36') + ' ')
        self.err.flush()

    def begin(self):
        self.queries = self.searches = 0
        self.started = time.perf_counter()
        self._text, self._final = [], False
        self.progress.start()

    def status(self, text):
        self.progress.update(text)

    def query(self, cypher, parameters, result):
        self.queries += 1
        if self.show:
            self.progress.trace(f'[Cypher] {cypher}')
            self.progress.trace(f'[参数] {json.dumps(parameters, ensure_ascii=False)}')
            self.progress.trace(f'[Neo4j] {json.dumps(result["rows"], ensure_ascii=False)}')
            if result['truncated']:
                self.progress.trace('[Neo4j] 结果已截断。')

    def search(self, keyword, label, candidates):
        self.searches += 1
        if self.show:
            self.progress.trace(_search_line(keyword, candidates))

    def reasoning(self, text):
        if self.show:
            visible = ''.join(char for char in text if char.isprintable() or char == '\n')
            self.progress.trace(f'[DeepSeek 推理] {visible}')

    def text(self, delta):
        self._text.append(delta)
        if self.live:
            # Live text and the animated progress line share the terminal's cursor.
            self.progress.pause()
            self.out.write(delta)
            self.out.flush()

    def text_end(self, final):
        # A line shown live is closed whatever it turned out to be.
        if self.live and self._text:
            self.out.write('\n')
            self.out.flush()
            if not final:
                self.err.write(self.style.meta('（以上是过程说明，不是最终回答）') + '\n')
        self._final = final
        self._text = []

    def summary(self):
        seconds = time.perf_counter() - self.started
        return f'· {self.queries} 次图谱查询 · {self.searches} 次实体搜索 · {seconds:.1f} 秒'

    def finish(self, answer):
        # Text that was not shown live, or that the app replaced (a refusal): print it now.
        if not (self.live and self._final):
            if self.live:
                self.progress.pause()
            self.out.write(answer + '\n')
            self.out.flush()
        self.progress.stop(self.summary())

    def fail(self, error):
        if self.live and self._text:
            self.out.write('\n')
            self.out.flush()
            self._text = []
        self.progress.stop(self.summary())
        self.err.write(self.style.error(f'问答失败：{error}') + '\n')


def _banner(graph, style, mode):
    try:
        nodes = f" · {graph_explore.graph_stats(graph)['nodes']:,} 个节点"
    except (GraphQueryError, KeyError, TypeError, AttributeError):
        nodes = ''
    print(style.accent('医疗知识图谱问答') + style.meta(f' · Neo4j 只读图谱在线{nodes}'), file=sys.stderr)
    hints = '输入问题开始，Ctrl+C 退出' + ('；/reset 清空会话' if mode == 'agent' else '')
    print(style.meta(hints), file=sys.stderr)


def _interactive(qa, *, multi_turn, console=None):
    while True:
        try:
            if console is None:
                print('用户：', end='', file=sys.stderr, flush=True)
            else:
                console.prompt()
            question = input().strip()
        except (EOFError, KeyboardInterrupt):
            print(file=sys.stderr)
            return 0
        if not question:
            continue
        if multi_turn and question == '/reset':
            qa.reset()
            print('会话已清空。', file=sys.stderr)
            continue
        try:
            if console is None:
                print(qa.ask(question))
            else:
                console.begin()
                console.finish(qa.ask(question))
        except QAError as error:
            if console is None:
                print(f'问答失败：{error}', file=sys.stderr)
            else:
                console.fail(error)


def main(argv=None):
    parser = argparse.ArgumentParser(description='基于 Neo4j 医疗知识图谱的 DeepSeek 问答')
    parser.add_argument('--mode', choices=('workflow', 'agent'), default='workflow')
    parser.add_argument('--question', help='仅回答一个问题后退出；省略时进入交互问答')
    parser.add_argument('--show-cypher', action='store_true', help='在 stderr 展示查询与原始结果行')
    parser.add_argument('--show-reasoning', action='store_true', help='在 stderr 展示 API 返回的推理')
    parser.add_argument('--style', choices=('auto', 'always', 'never'), default='auto',
                        help='终端样式：auto 只在终端中启用（默认），always 强制启用，never 关闭')
    parser.add_argument('--record', metavar='PATH', help='将问答记录写入新的 JSONL 文件')
    parser.add_argument('--resume', metavar='PATH', help='从 JSONL 文件加载 agent 会话')
    args = parser.parse_args(argv)
    if args.question is not None and not args.question.strip():
        parser.error('--question 不能为空')
    if args.resume is not None and args.mode != 'agent':
        parser.error('--resume 只支持 --mode agent')

    load_dotenv(Path(__file__).with_name('.env'), override=False)
    api_key = os.getenv('DEEPSEEK_API_KEY', '').strip()
    if not api_key:
        print('请在 .env 或环境变量中配置 DEEPSEEK_API_KEY。', file=sys.stderr)
        return 1
    reasoning_effort = os.getenv('DEEPSEEK_REASONING_EFFORT', 'none').strip().lower()
    if reasoning_effort not in ('none', 'low', 'high', 'max'):
        print('DEEPSEEK_REASONING_EFFORT 须为 none、low、high 或 max。', file=sys.stderr)
        return 1
    if args.show_reasoning and reasoning_effort == 'none':
        print('DEEPSEEK_REASONING_EFFORT=none，没有推理可展示。', file=sys.stderr)

    try:
        source = [] if args.resume is None else load_record(
            args.resume, reasoning_effort=reasoning_effort,
            warn=lambda message: print(message, file=sys.stderr),
        )
        output = nullcontext() if args.record is None else record_file(
            args.record, mode=args.mode, reasoning_effort=reasoning_effort, source=source,
        )
        with output as on_record:
            graph = CypherGraph()
            try:
                graph.ensure_read_only()
                interactive = args.question is None
                multi_turn = args.mode == 'agent' and (interactive or args.resume is not None)
                style = Style(args.style, out=sys.stdout, err=sys.stderr)
                console = None
                if style.enabled:
                    if interactive:
                        _banner(graph, style, args.mode)
                    console = Console(style, out=sys.stdout, err=sys.stderr,
                                      show=args.show_cypher or args.show_reasoning,
                                      live=interactive and sys.stdout.isatty())
                base_url = os.getenv('DEEPSEEK_BASE_URL', '').strip() or 'https://api.deepseek.com'
                with OpenAI(api_key=api_key, base_url=base_url, timeout=60, max_retries=1) as client:
                    qa = QA(client, graph, mode=args.mode, reasoning_effort=reasoning_effort,
                            multi_turn=multi_turn, history=replay_turns(source), on_record=on_record,
                            on_query=console.query if console else (_trace_query if args.show_cypher else None),
                            on_reasoning=console.reasoning if console else (
                                _trace_reasoning if args.show_reasoning else None),
                            search=lambda keyword, label=None: graph_explore.search_nodes(graph, keyword, label),
                            on_search=(console.search if console else _trace_search) if args.show_cypher else None,
                            on_status=console.status if console else None,
                            on_text=console.text if console else None,
                            on_text_end=console.text_end if console else None,
                            live_text=console is not None and console.live)
                    if interactive:
                        return _interactive(qa, multi_turn=multi_turn, console=console)
                    try:
                        if console:
                            console.begin()
                        answer = qa.ask(args.question.strip())
                    except QAError as error:
                        if console is None:
                            raise
                        console.fail(error)
                        return 1
                    if console:
                        console.finish(answer)
                    else:
                        print(answer)
            finally:
                graph.close()
    except (QAError, GraphQueryError, RecordError) as error:
        print(f'问答失败：{error}', file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
