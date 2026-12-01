# 医疗知识图谱问答 Demo

中文终端与本地 Web 问答。DeepSeek Flash 把问题转成 Cypher，只读查询 Neo4j，再根据图谱结果回答。数据来自原项目随仓库提供的 `data/medical.json`，仅供演示，不用于诊断、处方或商用。

口语说法会先换成图谱里的名称（“腰疼”→“腰痛”），答案逐字输出，并附上它依据的那部分图谱。

## 项目运行方式

需要 `uv` 和专用的本地 Neo4j（已验证 Community `2026.10.2`）。在仓库根目录执行：

```bash
uv sync --locked
cp -n .env.example .env
```

在 `.env` 中设置 `NEO4J_PASSWORD` 和 `DEEPSEEK_API_KEY`。已有同名环境变量优先；不要提交 `.env`。已有实例和数据可跳过新建容器和入库。依赖里的 `httpx[socks]` 让模型请求能在设置了 `ALL_PROXY=socks5://` 的环境下发出；没有这种代理变量时它不起作用。

### 新建实例与入库

示例使用 Podman。先启动可写实例、完成入库，再设为只读。

```bash
set -a; . ./.env; set +a
podman run -d --name medical-neo4j \
  -p 127.0.0.1:7687:7687 \
  -e NEO4J_AUTH="${NEO4J_USER}/${NEO4J_PASSWORD}" \
  docker.io/library/neo4j:2026.10.2-community
# 等 Neo4j 就绪后执行（podman logs medical-neo4j 可查看启动状态）
uv run python build_medicalgraph.py
```

在 Neo4j 的 `neo4j.conf` 中设置 `server.databases.read_only=neo4j`（若改了 `NEO4J_DATABASE`，用对应库名），再重启 Neo4j。上面容器的配置路径是 `/var/lib/neo4j/conf/neo4j.conf`。问答启动时会检查服务端只读状态；库可写时不会执行 LLM 生成的 Cypher。

重新导入前，停止问答，临时从 `server.databases.read_only` 移除目标库并重启 Neo4j。导入命令可重复执行，可在任意目录下运行；`--reset` 会先清空目标库，仅在确实要重建时使用。导入后恢复只读设置并重启。

没有 Podman 或 Docker 时（例如在 Windows 上），解压官方发行包后同样可以运行：先执行 `neo4j-admin dbms set-initial-password` 设置密码，入库期间用 `neo4j console` 启动，入库后在 `conf/neo4j.conf` 中加入 `server.databases.read_only=neo4j` 再启动。未安装 Windows 服务时，`neo4j start` 会失败，`neo4j status` 也看不到以 `console` 运行的实例；在它的窗口里按 `Ctrl+C` 停止。便携 JDK 和解压后的 Neo4j 也可以放在仓库的 `.runtime\` 下（Git 会忽略它，目录名见脚本开头），在仓库根目录运行 `start-neo4j.cmd` 启动。

### 问答

```bash
# 默认：交互式 workflow，逐问独立处理
uv run python chatbot_graph.py
# 交互式 agent：可拆解查询、追加查询和多轮追问；/reset 清空会话
uv run python chatbot_graph.py --mode agent
# 非交互：只回答一问，并在 stderr 展示 Cypher、参数、Neo4j 原始结果行和实体搜索
uv run python chatbot_graph.py --question '乳腺癌的症状有哪些？' --show-cypher
```

`workflow` 固定按生成查询、查图、作答的顺序执行；`agent` 可根据中间结果追加查询。两种模式都会把口语说法换成图谱里实际存在的名称：`agent` 可以先调用 `search_nodes` 查名称，`workflow` 在所有查询都没有返回任何行时，把图谱中相近的名称和每条查询的结果交给模型，修正一次。

答案到达时逐字打印。在终端里默认还会显示进度（正在理解问题、正在查询图谱……）、角色标签和每轮的小结（查询次数、耗时）；重定向到文件或管道时，stdout 只有答案，stderr 保持安静。`--style always` 强制开启这些显示，`--style never` 关闭；设置 `NO_COLOR` 也会关闭。模型请求失败时会说明具体原因（密钥无效、余额不足、被限流、无法连接等）。

默认只有交互式 `agent` 重放近期问答和工具往返，历史超出预算时逐轮移除最旧记录；默认退出不保存。历史用于理解追问，答案仍需要本轮查询结果。结果受行数和体积限制，被截断时会标注。

`DEEPSEEK_REASONING_EFFORT` 默认为 `none`（关闭推理），可设为 `low`、`high` 或 `max`。启用推理后，可加 `--show-reasoning` 查看。两个 `--show-*` 开关都只控制 stderr 的展示，不改变模型请求；非交互的 stdout 只输出答案。

Demo 只输入公开知识问句。问句、schema、必要的查询结果和近期 agent 会话上下文可能发送给 DeepSeek；应用不会自动识别患者信息，请勿输入。

### 本地 Web 界面

```bash
uv sync --locked --extra web
uv run python web_app.py   # 打开 http://127.0.0.1:8000
```

服务只监听 `127.0.0.1`，并校验 `Host`、`Origin` 和 `Sec-Fetch-Site`：其他网页发来的请求一律返回 403，这样别的站点不能借这个页面消耗 DeepSeek 额度。启动时校验 DeepSeek 密钥并确认 Neo4j 在线且只读，任一失败即退出。界面默认亮色、可切换暗色。

四个界面：

- **首页**：图谱的节点数、关系数和“图谱高频关联疾病”直接读自图谱，没有写死的数字；右侧的图是某个疾病此刻在图谱里的邻居。
- **问答工作台**：左边是历史对话，中间提问与回答，右边是图谱面板。回答逐字到达，过程里每次图谱查询和实体搜索都可以展开查看。右侧画出这一轮答案依据的子图：带描边的节点是答案用到的证据，淡一些的是它们在图谱里的邻居；点任意节点打开**知识卡片**，卡片上的“就它提问”把一个现成的问题填进输入框。面板顶部的搜索框可以按名称或口语说法查找节点，右上角可一键对当前会话发起反向推测。
- **历史咨询反向推测**：勾选一条或多条历史咨询记录（或补充当前症状描述），从记录中提取症状与疾病线索，在只读图谱中按重合症状反向匹配潜在关联疾病，汇总结构化**就医建议**（推荐就诊科室、建议咨询检查、治疗方式、需留意并发症）与**生活饮食建议**（宜吃、忌吃、推荐食谱、日常预防调护），并流式生成基于图谱证据的综合参考建议与关联子图。
- **猜疾病**：给出图谱里同一种疾病的 4 个症状，从 4 个疾病里选出它。干扰项是与答案有共同症状的疾病，答错时会说明两者共有哪些症状，并画出答案在图谱里的症状。

地址栏可以直达某个对话（`?c=<对话 id>`，加 `&turn=<序号>` 直接看某一轮的图谱）、某个节点的卡片（`?node=<名称>&label=<类别>`）、历史反向推测（`?screen=infer`）或猜疾病（`?screen=quiz`）。

每个对话逐轮追加到 `sessions/<id>.jsonl`（`sessions/` 已在 `.gitignore`）。新建对话时选定 `workflow` 或 `agent` 与推理强度，对话内固定；默认强度读 `DEEPSEEK_REASONING_EFFORT`。同一时刻只运行一轮。agent 对话重启后按 `--resume` 的规则重放可重放轮次；记录损坏的 agent 对话只能浏览、不能继续。

### 记录与恢复

```bash
uv run python chatbot_graph.py --mode agent --record session.jsonl
uv run python chatbot_graph.py --mode agent --resume session.jsonl --question '那常见并发症呢？' --record follow-up.jsonl
```

`--record` 适用于所有模式，逐轮写入新的 JSONL 文件，不覆盖已有文件。记录包含问答、查询、结果、模型请求耗时、可用的 token 用量和 API 返回的推理内容；agent 还会保存工具往返消息。文件可能含敏感内容，请勿直接分享，只导入自己信任的记录。

`--resume` 仅适用于 agent，支持交互式和单问。有 `--record` 时，新文件包含原记录和续跑内容，源文件保持不变。恢复只重放最近一次 `/reset` 后预算内可重放的完整轮次，不重跑旧查询。缺少必需推理字段的已完成轮次仅供分析。可调整 thinking 强度，但不能改变开关状态。异常退出留下的未写完尾行会告警并跳过，其他损坏会阻止导入。

## 开发验证

```bash
uv lock --check
uv sync --locked --extra web          # 首次运行 Web 测试前
uv run python -m unittest discover -s tests
```

离线测试不需要 API key；Web 测试需要 `--extra web`，未安装时自动跳过。修改请求协议时参考 [DeepSeek API 核对记录](docs/deepseek-api-reference.md)。

图谱和数据来自 [刘焕勇的原项目](https://github.com/liuhuanyong/QABasedOnMedicalKnowledgeGraph)。
