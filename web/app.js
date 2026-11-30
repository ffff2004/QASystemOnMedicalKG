/* 医学知识图谱问答 · 界面逻辑
 *
 * 三个屏：门户首页、问答工作台（会话｜对话｜图谱面板）、猜疾病。
 * 页面上出现的每个数字都来自 /api/status，也就是图谱本身；这里没有任何写死的统计。
 * 所有动态文本都通过 textContent 写入，模型输出和图谱内容一律不会被当作标记解析。
 */

import { TYPES, createGraphView, swatch } from './graph-view.js';
import { createInspector } from './inspector.js';
import { createQuiz } from './quiz.js';

const $ = (id) => document.getElementById(id);
const THEME_KEY = 'medical-kg-theme';
const MODE_KEY = 'medical-kg-mode';
const EFFORT_KEY = 'medical-kg-effort';
const INSPECTOR_KEY = 'medical-kg-inspector';
const MODES = ['workflow', 'agent'];
const EFFORTS = ['none', 'low', 'high', 'max'];
const WIDE = '(min-width: 1200px)';

const state = { conversations: [], current: null, view: null, node: null, busy: false, pending: false, poll: 0 };
const preferred = { mode: 'agent', effort: 'none' };
const graphs = new Map(); // "conversation:turn" -> evidence graph already fetched

const PROMPTS = [
  { text: '腰疼可能是哪些疾病的症状？', why: '口语说法，看它怎样换成图谱里的名称' },
  { text: '高血压和糖尿病共同的并发症有哪些？', why: '一个问题里有两个疾病' },
  { text: '乳腺癌应该做哪些检查？忌吃什么？', why: '一个问题的两个侧面' },
  { text: '感冒和过敏性鼻炎在症状上有什么区别？', why: '比较类问题' },
];
const EXAMPLES = ['乳腺癌的症状有哪些？', '腰疼可能是哪些疾病的症状？', '痛风患者忌吃什么食物？', '高血压常见的并发症有哪些？'];
const FEATURED = ['肺炎', '糖尿病', '高血压', '感冒'];
const KNOWN_LABELS = Object.keys(TYPES);

/* ---------- helpers ---------- */

function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

const format = (value) => (value == null ? '—' : Number(value).toLocaleString('en-US'));

function oneLine(text, limit = 90) {
  const flat = String(text || '').replace(/\s+/g, ' ').trim();
  return flat.length > limit ? `${flat.slice(0, limit)}…` : flat;
}

const compact = (value) => (value >= 1000 ? `${(value / 1000).toFixed(1).replace(/\.0$/, '')}k` : String(value));

function usageText(usage) {
  if (!usage) return '';
  const parts = [];
  if (usage.elapsed_ms != null) parts.push(`耗时 ${(usage.elapsed_ms / 1000).toFixed(1)} 秒`);
  if (usage.prompt_tokens != null || usage.completion_tokens != null) {
    parts.push(`输入 ${compact(usage.prompt_tokens || 0)} / 输出 ${compact(usage.completion_tokens || 0)} tokens`);
  }
  if (usage.prompt_cache_hit_tokens) parts.push(`缓存命中 ${compact(usage.prompt_cache_hit_tokens)}`);
  return parts.join(' · ');
}

const metaText = (view) => {
  if (!view) return '';
  const mode = view.mode === 'agent' ? '智能体 · 支持追问' : '流水线 · 逐问独立';
  const effort = !view.effort || view.effort === 'none' ? '未开推理' : `推理深度 ${view.effort}`;
  return `${mode} · ${effort}`;
};

function read(key) {
  try {
    return localStorage.getItem(key);
  } catch (error) {
    return null;
  }
}

function write(key, value) {
  try {
    localStorage.setItem(key, value);
  } catch (error) {
    /* storage may be unavailable; the preference then simply does not persist */
  }
}

async function api(path, options = {}) {
  const response = await fetch(path, { headers: { 'Content-Type': 'application/json' }, ...options });
  if (!response.ok) throw new Error(await errorMessage(response));
  if (response.status === 204) return null;
  return response.json();
}

// An id typed into the address bar can hold anything; it is one path segment, nothing more.
const conversationUrl = (id, rest = '') => `/api/conversations/${encodeURIComponent(id)}${rest}`;

async function errorMessage(response) {
  try {
    const body = await response.json();
    if (typeof body.detail === 'string') return body.detail;
    if (Array.isArray(body.detail)) return body.detail.map((item) => item.msg).join('；');
  } catch (error) {
    /* fall through to the status code */
  }
  return `请求失败（${response.status}）`;
}

function scrollToBottom(force) {
  const thread = $('thread');
  const near = thread.scrollHeight - thread.scrollTop - thread.clientHeight < 160;
  if (force || near) thread.scrollTop = thread.scrollHeight;
}

function autoGrow() {
  const input = $('input');
  input.style.height = 'auto';
  input.style.height = `${Math.min(input.scrollHeight, 160)}px`;
}

function showError(message) {
  const wrap = el('div', 'turn');
  wrap.append(el('div', 'failed', message));
  $('thread-inner').append(wrap);
  scrollToBottom(true);
}

/* ---------- 主题与屏幕 ---------- */

function currentTheme() {
  return document.documentElement.dataset.theme
    || (matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light');
}

function toggleTheme() {
  const next = currentTheme() === 'dark' ? 'light' : 'dark';
  document.documentElement.dataset.theme = next;
  write(THEME_KEY, next);
}

const isWide = () => matchMedia(WIDE).matches;
const inspectorOn = () => $('app').classList.contains('show-inspector');

const backdrops = new Map();
function addBackdrop(name, close) {
  if (backdrops.has(name)) return;
  const node = el('button', 'backdrop');
  node.type = 'button';
  node.setAttribute('aria-label', '关闭');
  node.addEventListener('click', close);
  document.body.append(node);
  backdrops.set(name, node);
}

function removeBackdrop(name) {
  backdrops.get(name)?.remove();
  backdrops.delete(name);
}

function syncInspectorBackdrop() {
  if (!inspectorOn() || isWide() || $('app').hidden) removeBackdrop('inspector');
  else addBackdrop('inspector', () => setInspector(false));
}

function setInspector(on, { remember = true } = {}) {
  $('app').classList.toggle('show-inspector', on);
  $('toggle-inspector').setAttribute('aria-pressed', String(on));
  if (remember) write(INSPECTOR_KEY, on ? '1' : '0');
  syncInspectorBackdrop();
}

let screen = 'portal';

function show(next, { focus = true } = {}) {
  screen = next;
  $('portal').hidden = next !== 'portal';
  $('app').hidden = next !== 'app';
  $('quiz-screen').hidden = next !== 'quiz';
  document.body.dataset.screen = next;
  document.body.classList.remove('sidebar-open');
  removeBackdrop('sidebar');
  syncInspectorBackdrop();
  syncUrl();
  if (next === 'app' && focus) $('input').focus();
  if (next === 'quiz') quiz.start();
  if (next === 'portal') refreshStatus();
}

function syncUrl() {
  const params = new URLSearchParams();
  if (screen === 'quiz') params.set('screen', 'quiz');
  else if (screen === 'app') {
    if (state.node) {
      params.set('node', state.node.name);
      params.set('label', state.node.label);
    } else if (state.current) {
      params.set('c', state.current);
    }
  }
  const query = params.toString();
  history.replaceState(null, '', query ? `?${query}` : location.pathname);
}

/* ---------- 门户首页：全部读取图谱的真实数据 ---------- */

const portalGraph = createGraphView($('portal-graph'));
portalGraph.ambient(true);
let statusRequest = 0;

async function refreshStatus() {
  const sequence = ++statusRequest;
  const pill = $('portal-status');
  const text = $('portal-status-text');
  try {
    const status = await api('/api/status');
    if (sequence !== statusRequest) return;
    pill.hidden = false;
    pill.classList.remove('is-off');
    text.textContent = `图谱在线 · 只读 · ${format(status.graph.nodes)} 个节点`;
    const values = [status.graph.nodes, status.graph.relationships, status.graph.labels?.Disease];
    [...$('portal-stats').querySelectorAll('.stat dd')].forEach((tile, index) => { tile.textContent = format(values[index]); });
    $('side-status').textContent = `${format(status.graph.nodes)} 个节点 · ${format(status.graph.relationships)} 条关系`;
    renderRank(status.top_diseases || []);

    const featured = FEATURED.find((name) => status.top_diseases.some((item) => item.name === name))
      ?? status.top_diseases[0]?.name;
    if (!featured) return;
    const node = await api(`/api/node?label=Disease&name=${encodeURIComponent(featured)}&per=5`);
    if (sequence !== statusRequest || screen !== 'portal') return;
    portalGraph.render(node.graph, { labels: 'all' });
    $('portal-graph-caption').textContent = `实时读取：「${featured}」在图谱中的邻居`;
  } catch (error) {
    if (sequence !== statusRequest) return;
    pill.hidden = false;
    pill.classList.add('is-off');
    text.textContent = `图谱不可用：${error.message}`;
    $('portal-graph-caption').textContent = '图谱暂时不可用，请确认 Neo4j 已经启动。';
  }
}

function renderRank(items) {
  const list = $('rank-list');
  list.replaceChildren();
  const top = items[0]?.facts || 1;
  items.forEach((item, index) => {
    const button = el('button');
    button.type = 'button';
    button.title = `打开「${item.name}」的知识卡片`;
    const track = el('div', 'track');
    const bar = el('i');
    bar.style.width = `${Math.round((item.facts / top) * 100)}%`;
    track.append(bar);
    button.append(
      el('span', 'no', String(index + 1).padStart(2, '0')),
      el('span', 'name', item.name), track,
      el('span', 'facts', `${format(item.facts)} 条关系`),
    );
    button.addEventListener('click', () => openNode('Disease', item.name));
    const row = el('li');
    row.append(button);
    list.append(row);
  });
}

function renderPrompts() {
  const list = $('prompts');
  list.replaceChildren();
  for (const item of PROMPTS) {
    const button = el('button');
    button.type = 'button';
    const text = el('span', 'prompt-text');
    text.append(el('strong', null, item.text), el('span', 'prompt-why', item.why));
    button.append(text);
    button.insertAdjacentHTML('beforeend', '<svg viewBox="0 0 20 20" aria-hidden="true"><path d="M4 10h12M11 5l5 5-5 5" stroke="currentColor" stroke-width="1.6" fill="none" stroke-linecap="round" stroke-linejoin="round"/></svg>');
    button.addEventListener('click', () => fillQuestion(item.text));
    const row = el('li');
    row.append(button);
    list.append(row);
  }
}

async function openNode(label, name) {
  if (!state.current) resetToEmpty(); // a blank conversation column when a card is opened directly
  state.node = { label, name };
  show('app', { focus: false });
  setInspector(true);
  syncUrl();
  await inspector.showCard(label, name);
}

function fillQuestion(question) {
  show('app');
  $('input').value = question;
  autoGrow();
  $('input').focus();
}

/* ---------- 会话列表与视图 ---------- */

function renderList() {
  const history = $('history');
  history.replaceChildren();
  if (!state.conversations.length) {
    history.append(el('div', 'history-empty', '还没有对话。提一个问题，它会出现在这里。'));
  }
  for (const conversation of state.conversations) {
    const item = el('div', `history-item${conversation.id === state.current ? ' active' : ''}`);
    const open = el('button', 'open', conversation.title);
    open.type = 'button';
    open.title = conversation.title;
    if (conversation.turn_count) open.append(el('small', null, `${conversation.turn_count} 轮`));
    open.addEventListener('click', async () => {
      document.body.classList.remove('sidebar-open');
      removeBackdrop('sidebar');
      await openConversation(conversation.id);
    });
    const remove = el('button', 'remove', '×');
    remove.type = 'button';
    remove.setAttribute('aria-label', `删除 ${conversation.title}`);
    remove.addEventListener('click', (event) => {
      event.stopPropagation();
      removeConversation(conversation.id, conversation.title);
    });
    item.append(open, remove);
    history.append(item);
  }
}

function emptyBox() {
  const box = el('div', 'empty');
  box.append(el('h2', null, '向医学知识图谱提问'));
  box.append(el('p', null, '回答只依据本地图谱。右侧面板会画出每个答案用到的节点，可以点开继续看、继续问。'));
  const examples = el('div', 'examples');
  for (const question of EXAMPLES) {
    const button = el('button', null, question);
    button.type = 'button';
    button.addEventListener('click', () => fillQuestion(question));
    examples.append(button);
  }
  box.append(examples);
  return box;
}

function removeEmpty() {
  $('thread-inner').querySelector('.empty')?.remove();
}

function renderConversation() {
  const view = state.view;
  if (!view) {
    resetToEmpty();
    return;
  }
  const thread = $('thread');
  const near = thread.scrollHeight - thread.scrollTop - thread.clientHeight < 160;
  $('title').textContent = view.title;
  $('meta').textContent = metaText(view);
  state.pending = Boolean(view.pending);
  const inner = $('thread-inner');
  inner.replaceChildren();
  if (!view.turns.length) inner.append(emptyBox());
  view.turns.forEach((turn, index) => inner.append(renderTurn(turn, index, state.current)));
  if (state.pending) inner.append(renderPending(view.pending));
  updateComposer();
  if (near) scrollToBottom(true);
  clearTimeout(state.poll);
  if (state.pending) schedulePoll();
}

function resetToEmpty() {
  state.current = null;
  state.view = null;
  state.node = null;
  state.pending = false;
  clearTimeout(state.poll);
  $('title').textContent = '新对话';
  $('meta').textContent = `${preferred.mode === 'agent' ? '智能体' : '流水线'} · 准备就绪`;
  $('thread-inner').replaceChildren(emptyBox());
  updateComposer();
  renderList();
  syncUrl();
}

async function refreshList() {
  try {
    state.conversations = (await api('/api/conversations')).conversations;
  } catch (error) {
    return;
  }
  if (state.current && !state.conversations.some((item) => item.id === state.current)) {
    state.current = null;
    state.view = null;
  }
  renderList();
  const current = state.conversations.find((item) => item.id === state.current);
  if (current) $('title').textContent = current.title;
}

async function openConversation(id) {
  try {
    const data = await api(conversationUrl(id));
    state.current = id;
    state.node = null;
    state.view = data.conversation;
    show('app');
    renderConversation();
    renderList();
    return true;
  } catch (error) {
    show('app');
    showError(error.message);
    return false;
  }
}

async function createConversation() {
  const data = await api('/api/conversations', {
    method: 'POST', body: JSON.stringify({ mode: preferred.mode, effort: preferred.effort }),
  });
  state.current = data.conversation.id;
  state.node = null;
  state.view = { ...data.conversation, turns: [], resumable: true, resume_error: null };
  syncUrl();
  $('title').textContent = state.view.title;
  $('meta').textContent = metaText(state.view);
  $('thread-inner').replaceChildren();
  await refreshList();
  return state.current;
}

async function removeConversation(id, title) {
  if (!confirm(`删除「${title}」？此操作不可恢复。`)) return;
  try {
    await api(conversationUrl(id), { method: 'DELETE' });
  } catch (error) {
    showError(error.message);
    return;
  }
  if (state.current === id) {
    state.current = null;
    state.view = null;
  }
  await refreshList();
  if (!state.current && state.conversations.length) await openConversation(state.conversations[0].id);
  else if (!state.current) resetToEmpty();
}

function schedulePoll() {
  clearTimeout(state.poll);
  state.poll = setTimeout(async () => {
    const id = state.current;
    if (!id) return;
    try {
      const data = await api(conversationUrl(id));
      if (state.current !== id) return;
      state.view = data.conversation;
      renderConversation();
      await refreshList();
    } catch (error) {
      state.pending = false;
      updateComposer();
    }
  }, 1200);
}

function renderPending(pending) {
  const wrap = el('div', 'turn');
  wrap.append(el('div', 'question', pending.question));
  const card = el('div', 'answer-card');
  const status = el('div', 'status-line');
  status.append(el('span', 'spinner'), document.createTextNode('上一轮还在生成，请稍候'));
  card.append(status);
  wrap.append(card);
  return wrap;
}

/* ---------- 渲染一轮问答 ---------- */

function field(label, text) {
  const box = el('div');
  box.append(el('div', 'step-label', label), el('pre', null, text));
  return box;
}

function staticChip(node) {
  const chip = el('span', 'chip');
  chip.append(swatch(node.label), document.createTextNode(node.name));
  return chip;
}

function renderStep(step) {
  if (step.kind === 'reasoning') {
    const details = el('details', 'step');
    details.append(el('summary', null, `思考 · ${step.text.length} 字`), el('pre', null, step.text));
    return details;
  }
  const box = el('div', 'step');
  const head = el('div', 'step-head');
  if (step.kind === 'search') {
    head.append(el('strong', null, '查找相近的实体'), el('span', null, step.keyword || ''));
    box.append(head);
    const chips = el('div', 'chips');
    for (const node of step.candidates || []) chips.append(staticChip(node));
    box.append(chips.childNodes.length ? chips : el('span', 'step-label', '图谱里没有相近的名称'));
    return box;
  }
  if (step.kind === 'repair') {
    head.append(el('strong', null, '查空之后的一次补救'));
    box.append(head);
    for (const attempt of step.attempts || []) {
      box.append(field(attempt.outcome || '', attempt.cypher || ''));
    }
    const chips = el('div', 'chips');
    for (const [keyword, candidates] of Object.entries(step.candidates || {})) {
      for (const node of candidates) chips.append(staticChip(node));
      if (!candidates.length) chips.append(el('span', 'step-label', `“${keyword}”没有相近的名称`));
    }
    box.append(el('div', 'step-label', '提供给模型参考的图谱名称'), chips);
    return box;
  }
  const result = step.result || {};
  const failed = typeof result.error === 'string';
  const rows = Array.isArray(result.rows) ? result.rows : [];
  head.append(el('strong', null, failed ? '图谱查询失败' : `图谱查询 · 命中 ${rows.length} 行${result.truncated ? ' · 已截断' : ''}`));
  if (failed) head.append(el('span', 'fail', result.error));
  box.append(head, field('Cypher', step.cypher || ''), field('参数', JSON.stringify(step.parameters || {})));
  if (!failed) box.append(field('图谱返回', JSON.stringify(rows, null, 1)));
  return box;
}

function renderSteps(steps) {
  const details = el('details', 'steps');
  const queries = steps.filter((step) => step.kind === 'query').length;
  const searches = steps.filter((step) => step.kind === 'search').length;
  details.append(el('summary', null, `过程 · ${queries} 次图谱查询${searches ? ` · ${searches} 次实体搜索` : ''}`));
  const list = el('div', 'step-list');
  for (const step of steps) list.append(renderStep(step));
  details.append(list);
  return details;
}

function evidenceOptions(question, graph) {
  const hubs = (graph?.hubs || []).map((hub) => hub.name).join('、');
  if (!hubs) return { title: '依据图谱', subtitle: '' };
  const hits = (graph.nodes || []).filter((node) => node.hit).length;
  return { title: `依据：${hubs}`, subtitle: `${hits} 个证据节点 · 来自“${oneLine(question, 26)}”` };
}

async function showTurnGraph(id, index, question) {
  setInspector(true);
  const key = `${id}:${index}`;
  try {
    if (!graphs.has(key)) graphs.set(key, (await api(conversationUrl(id, `/turns/${index}/graph`))).graph);
  } catch (error) {
    showError(error.message);
    return;
  }
  inspector.showEvidence(graphs.get(key), evidenceOptions(question, graphs.get(key)));
}

function renderTurn(turn, index, id, partial = '') {
  const wrap = el('div', 'turn');
  wrap.append(el('div', 'question', turn.question));
  const card = el('div', 'answer-card');
  card.append(el('div', 'answer-head', '图谱助手'));
  const steps = Array.isArray(turn.steps) ? turn.steps : [];
  if (steps.length) card.append(renderSteps(steps));
  if (!turn.answer && partial) card.append(el('div', 'answer-text is-partial', partial));
  if (turn.error) card.append(el('div', 'failed', `本轮失败：${turn.error}`));
  else if (!turn.answer && turn.status === 'failed') card.append(el('div', 'failed', '本轮失败。'));
  else if (!turn.answer && turn.status === 'incomplete') card.append(el('div', 'failed', '本轮未完成：已达到图谱查询上限。'));
  if (turn.answer) card.append(el('div', 'answer-text', turn.answer));
  const foot = el('div', 'turn-foot');
  const usage = usageText(turn.usage);
  if (usage) foot.append(el('span', null, usage));
  const button = el('button', 'btn small', '依据图谱');
  button.type = 'button';
  button.addEventListener('click', () => showTurnGraph(id, index, turn.question));
  foot.append(button);
  card.append(foot);
  wrap.append(card);
  return wrap;
}

/* ---------- 流式的一轮 ---------- */

function startLive(question) {
  const wrap = el('div', 'turn');
  wrap.append(el('div', 'question', question));
  const card = el('div', 'answer-card is-streaming');
  card.append(el('div', 'answer-head', '图谱助手'));
  const details = el('details', 'steps');
  const summary = el('summary', null, '过程');
  const list = el('div', 'step-list');
  details.append(summary, list);
  const status = el('div', 'status-line');
  const statusText = document.createTextNode('正在连接图谱引擎');
  status.append(el('span', 'spinner'), statusText);
  card.append(details, status);
  wrap.append(card);
  $('thread-inner').append(wrap);
  scrollToBottom(true);
  const counts = { query: 0, search: 0 };
  const notes = []; // text that turned out to be commentary, dimmed until the turn is rendered
  let answer = null; // the answer being written
  return {
    wrap, card, graph: null,
    addStep(step) {
      list.append(renderStep(step));
      if (step.kind === 'query') counts.query += 1;
      if (step.kind === 'search') counts.search += 1;
      summary.textContent = `过程 · ${counts.query} 次图谱查询${counts.search ? ` · ${counts.search} 次实体搜索` : ''}`;
      scrollToBottom(true);
    },
    setStatus(text) {
      statusText.textContent = text;
      scrollToBottom();
    },
    appendText(delta) {
      status.hidden = true;
      if (!answer) card.append((answer = el('div', 'answer-text')));
      answer.textContent += delta;
      scrollToBottom();
    },
    // Commentary is closed where it stands; the answer that follows is written in a fresh element.
    endText(final) {
      if (answer && !final) {
        answer.classList.add('is-note');
        notes.push(answer);
        answer = null;
      }
    },
    // An answer cut short keeps the text that arrived; only commentary is dropped with its failure.
    partial() {
      return answer ? answer.textContent : '';
    },
    fail(message) {
      status.remove();
      notes.forEach((note) => note.remove());
      if (answer) answer.classList.add('is-partial');
      card.classList.remove('is-streaming');
      card.append(el('div', 'failed', message));
      scrollToBottom(true);
    },
  };
}

function finishLive(live, turn, id) {
  const index = state.view ? state.view.turns.length : 0;
  live.wrap.replaceWith(renderTurn(turn, index, id, live.partial()));
  if (state.current === id && state.view && !state.view.turns.includes(turn)) state.view.turns.push(turn);
  if (live.graph) graphs.set(`${id}:${index}`, live.graph);
  scrollToBottom(true);
}

async function streamTurn(id, question, live) {
  const response = await fetch(conversationUrl(id, '/turns'), {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ question }),
  });
  if (!response.ok) throw new Error(await errorMessage(response));
  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = '';
  const handlers = {
    status: (data) => live.setStatus(data.text),
    step: (data) => live.addStep(data),
    text: (data) => live.appendText(data.delta),
    text_end: (data) => live.endText(data.final),
    graph: (data) => {
      live.graph = data;
      if (inspectorOn()) inspector.showEvidence(data, evidenceOptions(question, data));
    },
    turn: (data) => finishLive(live, data, id),
    error: (data) => live.fail(data.message),
  };
  while (true) {
    const { value, done } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });
    let cut = buffer.indexOf('\n\n');
    while (cut >= 0) {
      const event = parseBlock(buffer.slice(0, cut));
      buffer = buffer.slice(cut + 2);
      cut = buffer.indexOf('\n\n');
      if (event && handlers[event.type]) handlers[event.type](event.data);
    }
  }
}

function parseBlock(block) {
  let type = 'message';
  const data = [];
  for (const line of block.split('\n')) {
    if (line.startsWith('event:')) type = line.slice(6).trim();
    else if (line.startsWith('data:')) data.push(line.slice(5).trimStart());
  }
  if (!data.length) return null;
  try {
    return { type, data: JSON.parse(data.join('\n')) };
  } catch (error) {
    return null;
  }
}

async function send() {
  const input = $('input');
  const question = input.value.trim();
  if (!question || state.busy || state.pending) return;

  let id = state.current;
  let live = null;
  state.busy = true;
  updateComposer();
  try {
    if (!id) id = await createConversation();
    removeEmpty();
    clearTimeout(state.poll);
    input.value = '';
    autoGrow();
    live = startLive(question);
    await streamTurn(id, question, live);
  } catch (error) {
    if (live && live.wrap.isConnected) live.fail(error.message);
    else showError(error.message);
  } finally {
    state.busy = false;
    updateComposer();
    await refreshList();
  }
}

function updateComposer() {
  const locked = state.busy || state.pending;
  $('input').disabled = locked;
  $('send').disabled = locked;
}

/* ---------- 绑定 ---------- */

const inspector = createInspector($('inspector'), {
  api,
  onAsk: (question) => fillQuestion(question),
});

const quiz = createQuiz($('quiz-body'), {
  api,
  onOpenCard: (label, name) => openNode(label, name),
});

function bind() {
  for (const button of document.querySelectorAll('.theme-toggle')) button.addEventListener('click', toggleTheme);
  for (const button of document.querySelectorAll('[data-nav="portal"]')) {
    button.addEventListener('click', () => show('portal', { focus: false }));
  }
  $('enter-qa').addEventListener('click', () => { resetToEmpty(); show('app'); });
  $('enter-quiz').addEventListener('click', () => show('quiz', { focus: false }));

  $('new').addEventListener('click', () => {
    resetToEmpty();
    show('app');
  });
  $('menu').addEventListener('click', () => {
    document.body.classList.toggle('sidebar-open');
    if (document.body.classList.contains('sidebar-open')) addBackdrop('sidebar', () => {
      document.body.classList.remove('sidebar-open');
      removeBackdrop('sidebar');
    });
    else removeBackdrop('sidebar');
  });
  $('sidebar-close').addEventListener('click', () => {
    document.body.classList.remove('sidebar-open');
    removeBackdrop('sidebar');
  });
  $('toggle-inspector').addEventListener('click', () => setInspector(!inspectorOn()));
  $('inspector-close').addEventListener('click', () => setInspector(false));
  matchMedia(WIDE).addEventListener('change', syncInspectorBackdrop);

  const mode = $('pref-mode');
  const effort = $('pref-effort');
  mode.value = preferred.mode;
  effort.value = preferred.effort;
  mode.addEventListener('change', () => {
    preferred.mode = mode.value;
    write(MODE_KEY, mode.value);
    if (!state.current) $('meta').textContent = `${mode.value === 'agent' ? '智能体' : '流水线'} · 准备就绪`;
  });
  effort.addEventListener('change', () => {
    preferred.effort = effort.value;
    write(EFFORT_KEY, effort.value);
  });

  $('composer').addEventListener('submit', (event) => {
    event.preventDefault();
    send();
  });
  let composing = false;
  const input = $('input');
  input.addEventListener('compositionstart', () => { composing = true; });
  input.addEventListener('compositionend', () => { composing = false; });
  input.addEventListener('input', autoGrow);
  input.addEventListener('keydown', (event) => {
    if (event.key === 'Enter' && !event.shiftKey && !composing) {
      event.preventDefault();
      $('composer').requestSubmit();
    }
  });
}

async function init() {
  const storedTheme = read(THEME_KEY);
  if (storedTheme === 'dark' || storedTheme === 'light') document.documentElement.dataset.theme = storedTheme;
  preferred.mode = MODES.includes(read(MODE_KEY)) ? read(MODE_KEY) : 'agent';
  preferred.effort = EFFORTS.includes(read(EFFORT_KEY)) ? read(EFFORT_KEY) : 'none';
  bind();
  renderPrompts();
  setInspector(read(INSPECTOR_KEY) !== '0', { remember: false });
  $('portal-status').hidden = false;
  $('portal-status-text').textContent = '正在读取图谱状态…';
  await refreshList();
  try {
    const config = await api('/api/config');
    if (!EFFORTS.includes(read(EFFORT_KEY)) && EFFORTS.includes(config.default_effort)) {
      preferred.effort = config.default_effort;
      $('pref-effort').value = preferred.effort;
    }
  } catch (error) {
    /* keep the default */
  }

  const params = new URLSearchParams(location.search);
  if (params.get('screen') === 'quiz') show('quiz', { focus: false });
  else if (params.get('node')) {
    const label = params.get('label');
    await openNode(KNOWN_LABELS.includes(label) ? label : 'Disease', params.get('node'));
  } else if (params.get('c')) {
    const id = params.get('c');
    show('app');
    if (await openConversation(id) && params.has('turn')) {
      const index = Number(params.get('turn'));
      const turn = state.view?.turns[index];
      if (turn) showTurnGraph(id, index, turn.question);
    }
  } else show('portal', { focus: false });
}

init();
