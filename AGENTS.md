# AGENTS.md

## 项目摘要

中文医疗知识图谱问答（终端与本地 Web）。DeepSeek Flash 生成 Cypher，查询只读 Neo4j，再据图谱结果作答。口语说法先换成图谱里的名称；每个答案都能看到它依据的子图。

## 关键文件

- `chatbot_graph.py`：终端问答入口；`style.py` 是它的终端样式（颜色、进度、小结）。
- `llm_qa.py`：workflow / agent 问答、流式输出、实体搜索工具和查空后的修正；修改 DeepSeek 请求或工具往返前，读 [API 核对记录](docs/deepseek-api-reference.md)。
- `cypher_graph.py`：图谱 schema 和受限的只读查询入口。`query()` 只接受模型生成的 Cypher（白名单过滤）；`read()` 只供代码里写死的 Cypher 使用。
- `graph_explore.py`：不依赖模型的图谱功能：名称搜索（含口语同义词）、知识卡片、答案依据子图、猜疾病出题、统计。
- `web_app.py`：本地 Web 入口（FastAPI，仅监听 127.0.0.1，拒绝跨站请求）；`web_explore.py` 是状态、搜索、卡片和猜疾病的接口。
- `web_conversations.py`、`web/`：Web 会话文件与前端；`web/graph-view.js` 画图谱（形状区分类别，颜色只分三大类），`web/inspector.js` 是图谱面板，`web/quiz.js` 是猜疾病；`sessions/` 为运行数据。
- `build_medicalgraph.py`、`data/medical.json`：图谱入库脚本和数据。
- `graph_connection.py`：入库脚本的 Neo4j 连接。
- `.env.example`：Neo4j 与 DeepSeek 配置模板。
- `pyproject.toml`、`uv.lock`：Python 依赖声明和锁文件。
- `tests/support.py`：测试共用的假图谱和流式假响应，按真实 Cypher 的返回形状编写。

## 常用命令

在仓库根目录执行。启动 Neo4j 或配置连接时，参见 [README 的运行说明](README.md#项目运行方式)。

```bash
uv sync --locked --extra web          # 按锁文件同步依赖（Web 测试需要 --extra web）
uv lock --check                        # 检查锁文件是否与项目配置一致
uv run python -m unittest discover -s tests  # 离线测试，不需要 API key，也不需要 Neo4j
uv run python build_medicalgraph.py    # 幂等导入；--reset 先清空数据库
uv run python chatbot_graph.py         # 启动终端问答
uv run python web_app.py               # 启动本地 Web 演示
```
