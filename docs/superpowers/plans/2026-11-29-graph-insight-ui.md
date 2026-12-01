# 图谱洞察版（Graph Insight UI）Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.
>
> 本计划由用户授权“直接放手去做”：设计取舍由实现者决定并在本文记录；执行方式为**当前会话内逐任务实现**。任务中没有提交步骤——改动全部留在工作区，由用户决定是否提交。

**Goal:** 在上游 `feat/local-web-ui`（未合并的 PR #4）之上，把本地 Web 演示升级为“图谱洞察”工作台：回答流式到达、每个回答背后的图谱知识可看可点、口语化提问能被补救；新增知识卡片、实体搜索、猜疾病游戏；终端界面同步打磨；并修掉审查发现的核心短板。

**Architecture:** 新增 `graph_explore.py` 承载不依赖大模型的确定性图谱功能（搜索、卡片、依据子图、出题、统计），全部通过 `CypherGraph.read()` 的常量 Cypher 访问只读图谱。`llm_qa.py` 增加流式文本、状态回调、`search_nodes` 工具、workflow 查空补救和具体错误原因。Web 端沿用上游的 FastAPI + 会话 JSONL + SSE，新增 `web_explore.py` 路由；前端改为三栏工作台（会话｜对话｜图谱检查器），门户页用图谱真实数据替换硬编码内容。

**Tech Stack:** Python 3.12、uv、FastAPI/uvicorn（上游已有的 `web` extra）、原生 SVG + 原生 JS 模块（无前端构建、无新增依赖）、DeepSeek `deepseek-flash`。

**Spec:** 无独立设计文档（用户选择不做设计评审）；设计取舍即本文“Global Constraints”与各任务的 Interfaces。

## Global Constraints

- 基线分支：本地 `feat/graph-insight-ui`，基于 `origin/feat/local-web-ui`（aa342c4）。不提交、不推送。
- 不新增 Python 依赖，不引入前端构建链或 CDN 资源；`uv lock --check` 必须通过。
- 图谱只读护栏不放宽：模型生成的 Cypher 仍只走 `CypherGraph.query()`（白名单过滤）；`CypherGraph.read()` 只用于代码中写死的常量 Cypher，参数一律绑定。
- 浏览器永远不发送 Cypher；Web 服务只监听 `127.0.0.1`。
- 不展示虚构数据：界面上任何数字都来自图谱或本轮记录。
- 终端契约不变：非交互模式下 stdout 只有答案（无颜色码），默认 stderr 保持安静（`--show-*` 另计）。
- 记录格式向后兼容：旧的会话 JSONL 必须仍可浏览与恢复（`session_record` 校验器只增不严）。
- Windows 可用：全部单元测试在 Windows 上通过；中文输出在 GBK 与 UTF-8 终端都不崩溃。
- 修改 DeepSeek 请求前先读 `docs/deepseek-api-reference.md`，并把新核实的流式行为补写进去（2026-11-29 已核实：`stream_options.include_usage` 可用；最后一个分片同时带 `finish_reason` 与 `usage`；工具调用流里没有文本分片；thinking 下 `reasoning_content` 以分片先于工具调用到达）。

## Review Focus

1. 口语化实体名（“腰疼”而图谱里是“腰痛”）→ workflow 必须补救一次并给出答案。→ Task 3 `test_workflow_repairs_once_when_nothing_is_found` + 真实端到端。
2. 密钥无效 / 余额不足 / 断网 → 用户看到具体原因，而不是同一句“模型请求失败”。→ Task 3 `test_api_errors_name_the_cause`、Task 4、Task 5。
3. 回答流中途断开 → 本轮按失败记录，界面保留已到文本并提示，不出现静默空回答。→ Task 3 `test_interrupted_answer_stream_fails_the_turn`。
4. 其他网页向本地服务发请求（消耗密钥额度）→ 403。→ Task 5 `test_cross_origin_and_foreign_host_requests_are_rejected`。
5. 热门节点（如“发热”有上千个入边）→ 子图有上限并报告总数，响应仍是毫秒级。→ Task 2 `test_neighborhood_caps_large_groups_and_reports_totals`。
6. 回答文本或节点名含 HTML → 一律按纯文本渲染。→ Task 6 用浏览器注入验证。

---

### Task 1: `CypherGraph.read()` 与可读的失败原因

**Files:**
- Modify: `cypher_graph.py`（`query` 的异常分支、新增 `read`）
- Test: `tests/test_cypher_graph.py`

**Interfaces:**
- Produces: `CypherGraph.read(cypher: str, parameters: dict, *, max_rows: int = 200) -> list[dict]`，仅供代码内常量 Cypher；先校验只读，失败抛 `GraphQueryError`。
- Produces: 执行失败时 `GraphQueryError` 的消息形如 `图谱查询执行失败：<Neo4j 错误码>：<消息前 160 字符>`，控制字符被去除；连接类失败为“无法连接图谱”，事务被终止为“查询超时（5 秒）”。
- 校验类错误（`_bounded_query` 抛出的）消息保持原样。

- [ ] **Step 1: 写失败测试**：`test_read_returns_rows_without_the_model_syntax_filter`（`labels(n)` 不在白名单，`read` 仍可执行；`max_rows=2` 时只返回 2 行）、`test_read_still_requires_read_only`（access 为 read-write 时不执行查询）、`test_execution_failure_exposes_a_short_reason`（假驱动抛 `Neo4jError`，消息含错误码与消息首段且不含 `\x1b`）。
- [ ] **Step 2: 运行确认失败**（`uv run python -m unittest tests.test_cypher_graph`）。
- [ ] **Step 3: 实现** `read` 与 `_public_reason(error)`。
- [ ] **Step 4: 运行确认通过；全量测试与基线一致（仍只有 3 个 Windows 权限位失败）。**

### Task 2: `graph_explore.py` —— 确定性图谱功能

**Files:**
- Create: `graph_explore.py`
- Test: `tests/test_graph_explore.py`（用记录调用的 `FakeGraph.read` 桩）

**Interfaces（ Consumes Task 1 的 `graph.read`）：**
- 常量：`LABELS`、`LABEL_NAMES`（Disease→疾病 …）、`REL_NAMES`（has_symptom→症状 …）。
- `search_nodes(graph, keyword, label=None, limit=10) -> list[dict]`，元素 `{"name", "label"}`。策略依次：精确 → 前缀（`STARTS WITH`，仅当长度 ≥ 2）→ 包含（`CONTAINS`）→ 从右逐字缩短关键词再包含；任一策略有结果即停。排序：精确优先，其次“与关键词的最长公共子串更长”，再次“名称更短”，再次标签优先级 Disease>Symptom>Drug>Food>Check>Department>Producer。
- `neighborhood(graph, label, name, hits=(), per_type=10) -> list[dict] | None`：一组 = `{"type", "label"（关系中文名）, "direction": "out"|"in", "total", "names"}`；`hits` 中的名字排在前面；节点不存在返回 `None`。
- `node_card(graph, label, name, per_type=12) -> dict | None`：`{"label", "label_name", "name", "properties", "facts", "groups"（即 `neighborhood` 结果）}`；`properties` 的键用中文显示名（`desc`→简介、`cause`→病因、`prevent`→预防、`easy_get`→易感人群、`cure_department`→就诊科室、`cure_way`→治疗方式、`cure_lasttime`→治疗周期、`cured_prob`→治愈率）。
- `evidence_graph(graph, queries, max_hubs=3, per_type=10) -> dict`：`{"hubs": [{"name","label"}], "nodes": [{"name","label","hub","hit"}], "edges": [{"from","to","type","label"}], "truncated": [{"name","type","total"}]}`。枢纽取自查询参数里的字符串经精确解析；行值与参数值标为 `hit`。
- `graph_stats(graph) -> {"nodes", "relationships", "labels": {标签: 数量}}`。
- `top_diseases(graph, limit=10) -> list[{"name", "facts"}]`（按关系数降序）。
- `build_quiz(graph, rng) -> {"id", "disease", "clues"（4 个症状）, "options"（4 个）, "shared"（干扰项名→共同症状）, "symptom_count"}`；`check_quiz(quiz, answer) -> {"correct", "answer", "picked", "shared", "clues"}`。干扰项取与答案有共同症状的疾病。

- [ ] **Step 1: 写失败测试**：`test_search_returns_exact_then_prefix_then_contains_then_trimmed_matches`、`test_search_ranks_shorter_names_first_and_skips_empty_keywords`、`test_neighborhood_sorts_hit_names_first_and_reports_totals`、`test_neighborhood_caps_large_groups_and_reports_totals`、`test_node_card_groups_neighbours_and_is_none_for_a_missing_node`、`test_evidence_graph_uses_query_parameters_as_hubs_and_marks_row_values_as_hits`、`test_evidence_graph_is_empty_when_no_parameter_resolves`、`test_quiz_hides_the_answer_and_check_explains_a_distractor`、`test_top_diseases_and_stats_use_real_counts`。
- [ ] **Step 2: 运行确认失败。**
- [ ] **Step 3: 实现**；在真实图谱上逐个函数做一次冒烟（腰疼→候选、乳腺癌卡片、依据子图、出一题）。
- [ ] **Step 4: 运行确认通过。**

### Task 3: `llm_qa.py` —— 流式、搜索工具、补救、具体错误

**Files:**
- Modify: `llm_qa.py`
- Test: `tests/test_qa.py`

**Interfaces（Consumes Task 1、2）：**
- `QA(client, graph, *, mode, reasoning_effort, multi_turn, history, on_query, on_reasoning, on_record, search=None, on_status=None, on_search=None, on_text=None, on_text_end=None, live_text=False)`。原有关键字与行为不变。
- `search`：`callable(keyword, label=None) -> list[dict] | None`；提供时 agent 多一个工具 `search_nodes(keyword, label?)`，每轮至多 4 次，不占 4 次图谱查询预算；workflow 在“全部查询为空或失败”时用参数值搜索候选，给模型**一次**修正机会。
- `on_status(text)`：依次为“正在理解问题”“正在查询图谱”“正在查找相近的实体”“未能直接查到，正在尝试相近的实体”“正在组织回答”。
- `on_text(delta)` / `on_text_end(final: bool)`：workflow 的作答调用与 agent 的最终调用按流式转发文本；`live_text=True` 时 agent 在尚不知是否有工具调用的情况下也实时转发，其后若出现工具调用则以 `on_text_end(False)` 说明作废。每个 delta 已去除不可打印字符，拼接后等于最终答案。
- 查询失败时反馈给模型的是 `GraphQueryError` 的具体消息（Task 1），不再是固定句子。
- `QAError` 新增属性 `kind`（`auth`/`balance`/`rate_limit`/`network`/`timeout`/`request`/`response`/`interrupted`），消息具体：401“DeepSeek API 密钥无效…”、402“DeepSeek 账户余额不足…”、429“请求过于频繁…”、连接失败“无法连接 DeepSeek，请检查网络或代理设置”、流中断“回答被中断…”。

- [ ] **Step 1: 写失败测试**：`test_api_errors_name_the_cause`、`test_failed_query_tells_the_model_why`、`test_agent_can_resolve_a_name_with_the_search_tool`、`test_workflow_repairs_once_when_nothing_is_found`、`test_workflow_skips_repair_when_any_evidence_exists`、`test_status_events_report_progress`、`test_streamed_answer_text_is_forwarded_and_matches_the_final_answer`、`test_agent_tool_call_stream_accumulates_arguments_and_reasoning`、`test_streamed_text_is_demoted_when_tool_calls_follow`、`test_interrupted_answer_stream_fails_the_turn`。
- [ ] **Step 2: 运行确认失败。**
- [ ] **Step 3: 实现**（`_complete(..., stream=)`、`_StreamAccumulator`、`_SEARCH_RULES`、`_REPAIR_RULES`、`_describe_api_error`）。
- [ ] **Step 4: 运行确认通过。**
- [ ] **Step 5: 把流式核对结果补写进 `docs/deepseek-api-reference.md`。**

### Task 4: 终端界面打磨

**Files:**
- Modify: `chatbot_graph.py`
- Test: `tests/test_cli.py`

**Interfaces（Consumes Task 3）：**
- 新参数 `--style {auto,always,never}`，默认 `auto`（stderr 为终端时才启用）。启用时：启动横幅（图谱只读状态与节点数、模式、快捷提示）、角色标签着色、等待时的进度行（“正在查询图谱 · 2.3s”）、流式打印回答、每轮结束的灰字摘要（查询次数与耗时）、按 `kind` 给出的具体错误。未启用时输出与现在逐字相同。
- Windows 下通过 `ctypes` 打开控制台虚拟终端序列；重定向到管道时自动着色关闭。

- [ ] **Step 1: 写失败测试**：`test_style_never_keeps_stdout_answer_only_and_stderr_quiet`、`test_style_always_prints_coloured_status_to_stderr_only`、`test_interactive_style_streams_the_answer_and_prints_a_summary`、`test_error_kinds_print_a_specific_hint`。
- [ ] **Step 2: 运行确认失败。**
- [ ] **Step 3: 实现**（`style.py` 的 `Style` 类：`enabled`、`role()`、`meta()`、`progress()`）。—— 新文件 `style.py`，便于测试与复用。
- [ ] **Step 4: 运行确认通过。**

### Task 5: Web 后端 —— 洞察接口、SSE 事件、安全加固

**Files:**
- Create: `web_explore.py`
- Modify: `web_app.py`、`tests/test_web.py`

**Interfaces（Consumes Task 2、3）：**
- `create_explore_router(graph, *, quizzes=None) -> APIRouter`：
  - `GET /api/status` → `{"graph": {"read_only", "nodes", "relationships", "labels"}, "top_diseases": [{"name","facts"}]}`，结果缓存；图谱不可用返回 503。
  - `GET /api/search?q=&label=&limit=` → `{"candidates": [{"name","label"}]}`。
  - `GET /api/node?label=&name=` → `{"card": …, "graph": …}`，不存在返回 404。
  - `GET /api/conversations/{id}/turns/{index}/graph` → 该轮记录的 `evidence_graph`。
  - `GET /api/quiz` → `{"quiz": {"id","clues","options","symptom_count"}}`（不含答案）；`POST /api/quiz/{id}/check` `{"answer"}` → `{"result": {"correct","answer","picked","shared","clues"}, "graph": …}`。
- `create_app` 新增关键字 `search=None`（None 时不提供搜索工具与补救候选）。SSE 新事件：`status`、`search`、`text`、`text_end`、`graph`（本轮结束后、`turn` 之前发出）。
- 安全：`Origin` 存在时必须与 `Host` 同源；`Host` 必须是 `127.0.0.1`、`localhost` 或 `[::1]`（可带端口）；`Sec-Fetch-Site` 存在时必须是 `same-origin` 或 `none`；否则 403。现有测试改用 `base_url="http://127.0.0.1"`。

- [ ] **Step 1: 写失败测试**：`test_status_search_and_node_endpoints`、`test_turn_evidence_graph_is_derived_from_the_recorded_queries`、`test_quiz_round_trip_hides_then_reveals_the_answer`、`test_cross_origin_and_foreign_host_requests_are_rejected`、`test_turn_stream_carries_status_text_and_graph_events`。
- [ ] **Step 2: 运行确认失败。**
- [ ] **Step 3: 实现。**
- [ ] **Step 4: 运行确认通过。**

### Task 6: 前端 —— 图谱检查器、流式对话、真实数据门户、猜疾病

**Files:**
- Create: `web/graph-view.js`（SVG 渲染与确定性径向布局）、`web/inspector.js`、`web/quiz.js`
- Modify: `web/index.html`、`web/styles.css`、`web/app.js`

**Interfaces（Consumes Task 5 的全部接口）：**
- `createGraphView(container, { onClick })` → `{ render(data, { animate }), clear(), ambient(on) }`；`data` 即 `evidence_graph` 或 `neighborhood` 的节点/边。
- 深链：`?screen=quiz`、`?c=<会话 id>`（可带 `&turn=<序号>`）、`?node=<名称>&label=<标签>`。
- 工作台三栏：会话列表｜对话（流式文本 + 折叠步骤）｜检查器（标签页：依据图谱 / 知识卡片 / 探索；顶部为模糊搜索框）。
- 门户：状态条与榜单改为 `/api/status` 的真实数据（“图谱知识量 Top 10”及其关系数），主视觉用真实子图的缓慢漂移动画；新增“猜疾病”入口。删除虚构的热度数字。
- 所有动态文本经 `textContent` 渲染。

- [ ] **Step 1: 实现 `graph-view.js`（先读 dataviz 技能确定配色与主题规则）。**
- [ ] **Step 2: 实现 `inspector.js`、`quiz.js` 并接入 `app.js`（流式文本、深链、三栏）。**
- [ ] **Step 3: 重写 `styles.css` 与 `index.html`（亮/暗主题）。**
- [ ] **Step 4: 用无头浏览器驱动逐项验证并截图检查**：门户（亮/暗、宽/窄）、工作台空状态、真实提问一轮（文本逐段到达、图谱出现）、点击节点打开卡片并追问、深链打开历史轮次、猜 disease 一局、注入 `<img onerror>` 的会话不执行脚本；页面零报错。

### Task 7: 整理与文档

**Files:**
- Delete: `dict/`、`document/`、`img/`、`wechat.jpg`、`prepare_data/`、`__pycache__/*.pyc`
- Modify: `build_medicalgraph.py`（数据路径改为相对脚本文件）、`tests/test_cli.py`、`tests/test_session_record.py`（权限位断言仅在 POSIX 上执行）、`README.md`、`AGENTS.md`、`docs/deepseek-api-reference.md`
- Test: 全量 `uv run python -m unittest discover -s tests`

- [ ] **Step 1: 删除遗留文件；修正导入脚本路径。**
- [ ] **Step 2: 权限位断言加 `@unittest.skipIf(os.name != "posix", …)` 等价处理。**
- [ ] **Step 3: 更新 README / AGENTS.md。**
- [ ] **Step 4: 全量测试 0 失败；`uv lock --check` 通过。**

### Task 8: 端到端验收

- [ ] 终端：真实密钥下 `腰疼可能是哪些疾病的症状？` 经补救得到答案；`--style always` 的输出；无效密钥的具体提示。
- [ ] Web：无头浏览器里完成一轮真实提问、点开卡片、玩一局猜疾病；截图复核。
- [ ] 收尾：停止我启动的 Neo4j / Web / 无头浏览器，清理临时文件；确认用户的 `start-neo4j.cmd` 仍可用。
