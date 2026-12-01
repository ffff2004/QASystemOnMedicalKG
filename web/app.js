/* 医学知识图谱问答 · 界面逻辑 */

import { TYPES, createGraphView, swatch } from './graph-view.js';
import { createInfer } from './infer.js';
import { createInspector } from './inspector.js';
import { createQuiz } from './quiz.js';

const $ = (id) => document.getElementById(id);
const SVG_NS = 'http://www.w3.org/2000/svg';
const THEME_KEY = 'medical-kg-theme';
const MODE_KEY = 'medical-kg-mode';
const EFFORT_KEY = 'medical-kg-effort';
const INSPECTOR_KEY = 'medical-kg-inspector';
const MODES = ['workflow', 'agent'];
const EFFORTS = ['none', 'low', 'high', 'max'];
const WIDE = '(min-width: 1200px)';

const state = { conversations: [], current: null, view: null, node: null, busy: false, pending: false, poll: 0 };
const preferred = { mode: 'agent', effort: 'none' };
const graphs = new Map();

const PROMPTS = [
  '腰疼可能是哪些疾病的症状？',
  '高血压和糖尿病共同的并发症有哪些？',
  '乳腺癌应该做哪些检查？忌吃什么？',
  '感冒和过敏性鼻炎在症状上有什么区别？',
];
const EXAMPLES = ['乳腺癌的症状有哪些？', '腰疼可能是哪些疾病的症状？', '痛风患者忌吃什么食物？', '高血压常见的并发症有哪些？'];
const FEATURED = ['肺炎', '糖尿病', '高血压', '感冒'];
const KNOWN_LABELS = Object.keys(TYPES);

function el(tag, className, content) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (content instanceof Node) node.append(content);
  else if (content !== undefined) node.textContent = content;
  return node;
}

function svgEl(tag, attrs = {}) {
  const node = document.createElementNS(SVG_NS, tag);
  for (const [k, v] of Object.entries(attrs)) node.setAttribute(k, v);
  return node;
}

const format = (value) => (value == null ? '—' : Number(value).toLocaleString('en-US'));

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
    /* ignore */
  }
}

async function api(path, options = {}) {
  const response = await fetch(path, { headers: { 'Content-Type': 'application/json' }, ...options });
  if (!response.ok) throw new Error(await errorMessage(response));
  if (response.status === 204) return null;
  return response.json();
}

const conversationUrl = (id, rest = '') => `/api/conversations/${encodeURIComponent(id)}${rest}`;

async function errorMessage(response) {
  try {
    const body = await response.json();
    if (typeof body.detail === 'string') return body.detail;
    if (Array.isArray(body.detail)) return body.detail.map((item) => item.msg).join('；');
  } catch (error) {
    /* fall through */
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
  input.rows = Math.min(5, Math.max(1, input.value.split('\n').length));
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

function show(next, { focus = true, inferOptions = null } = {}) {
  screen = next;
  $('portal').hidden = next !== 'portal';
  $('app').hidden = next !== 'app';
  $('infer-screen').hidden = next !== 'infer';
  $('quiz-screen').hidden = next !== 'quiz';
  document.body.dataset.screen = next;
  document.body.classList.remove('sidebar-open');
  removeBackdrop('sidebar');
  syncInspectorBackdrop();
  syncUrl();
  if (next === 'app' && focus) $('input').focus();
  if (next === 'quiz') quiz.start();
  if (next === 'infer') infer.open(inferOptions || {});
  if (next === 'portal') refreshStatus();
}

function syncUrl() {
  const params = new URLSearchParams();
  if (screen === 'quiz') params.set('screen', 'quiz');
  else if (screen === 'infer') params.set('screen', 'infer');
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

/* ---------- 门户首页 ---------- */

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
    text.textContent = '图谱在线';
    const values = [status.graph.nodes, status.graph.relationships, status.graph.labels?.Disease];
    [...$('portal-stats').querySelectorAll('.stat dd')].forEach((tile, index) => { tile.textContent = format(values[index]); });
    renderRank(status.top_diseases || []);

    const featured = FEATURED.find((name) => status.top_diseases.some((item) => item.name === name))
      ?? status.top_diseases[0]?.name;
    if (!featured) return;
    const node = await api(`/api/node?label=Disease&name=${encodeURIComponent(featured)}&per=5`);
    if (sequence !== statusRequest || screen !== 'portal') return;
    portalGraph.render(node.graph, { labels: 'all' });
  } catch (error) {
    if (sequence !== statusRequest) return;
    pill.hidden = false;
    pill.classList.add('is-off');
    text.textContent = '图谱离线';
  }
}

function renderRank(items) {
  const list = $('rank-list');
  list.replaceChildren();
  const top = items[0]?.facts || 1;
  items.forEach((item, index) => {
    const button = el('button');
    button.type = 'button';
    const pct = Math.max(6, Math.round((item.facts / top) * 100));
    const barSvg = svgEl('svg', { class: 'rank-bar', viewBox: '0 0 100 6', preserveAspectRatio: 'none', 'aria-hidden': 'true' });
    barSvg.append(
      svgEl('rect', { class: 'rank-bar-bg', x: '0', y: '0', width: '100', height: '6', rx: '3' }),
      svgEl('rect', { class: 'rank-bar-fill', x: '0', y: '0', width: String(pct), height: '6', rx: '3' }),
    );
    button.append(
      el('span', 'no', String(index + 1).padStart(2, '0')),
      el('span', 'name', item.name),
      barSvg,
      el('span', 'facts', format(item.facts)),
    );
    button.addEventListener('click', () => openNode('Disease', item.name));
    list.append(el('li', null, button));
  });
}

function renderPrompts() {
  const list = $('prompts');
  list.replaceChildren();
  for (const question of PROMPTS) {
    const button = el('button');
    button.type = 'button';
    button.append(el('span', null, question));
    const arrow = svgEl('svg', { viewBox: '0 0 20 20', 'aria-hidden': 'true' });
    arrow.append(svgEl('path', {
      d: 'M4 10h12M11 5l5 5-5 5',
      stroke: 'currentColor',
      'stroke-width': '1.6',
      fill: 'none',
      'stroke-linecap': 'round',
      'stroke-linejoin': 'round',
    }));
    button.append(arrow);
    button.addEventListener('click', () => fillQuestion(question));
    list.append(el('li', null, button));
  }
}

async function openNode(label, name) {
  if (!state.current) resetToEmpty();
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
    history.append(el('div', 'history-empty', '暂无对话'));
    return;
  }
  for (const conversation of state.conversations) {
    const item = el('div', `history-item${conversation.id === state.current ? ' active' : ''}`);
    const open = el('button', 'open', conversation.title);
    open.type = 'button';
    open.title = conversation.title;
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
  $('thread-inner').replaceChildren();
  await refreshList();
  return state.current;
}

async function removeConversation(id, title) {
  if (!confirm(`删除「${title}」？`)) return;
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
  status.append(el('span', 'spinner'), document.createTextNode('正在生成…'));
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
    details.append(el('summary', null, '思考'), el('pre', null, step.text));
    return details;
  }
  const box = el('div', 'step');
  const head = el('div', 'step-head');
  if (step.kind === 'search') {
    head.append(el('strong', null, '实体匹配'), el('span', null, step.keyword || ''));
    box.append(head);
    const chips = el('div', 'chips');
    for (const node of step.candidates || []) chips.append(staticChip(node));
    box.append(chips.childNodes.length ? chips : el('span', 'step-label', '无匹配'));
    return box;
  }
  if (step.kind === 'repair') {
    head.append(el('strong', null, '查询修正'));
    box.append(head);
    for (const attempt of step.attempts || []) {
      box.append(field(attempt.outcome || '', attempt.cypher || ''));
    }
    const chips = el('div', 'chips');
    for (const [, candidates] of Object.entries(step.candidates || {})) {
      for (const node of candidates) chips.append(staticChip(node));
    }
    if (chips.childNodes.length) box.append(chips);
    return box;
  }
  const result = step.result || {};
  const failed = typeof result.error === 'string';
  const rows = Array.isArray(result.rows) ? result.rows : [];
  head.append(el('strong', null, failed ? '查询失败' : `查询 · ${rows.length} 行`));
  if (failed) head.append(el('span', 'fail', result.error));
  box.append(head, field('Cypher', step.cypher || ''), field('参数', JSON.stringify(step.parameters || {})));
  if (!failed) box.append(field('结果', JSON.stringify(rows, null, 1)));
  return box;
}

function renderSteps(steps) {
  const details = el('details', 'steps');
  const queries = steps.filter((step) => step.kind === 'query').length;
  details.append(el('summary', null, `过程 · ${queries} 次查询`));
  const list = el('div', 'step-list');
  for (const step of steps) list.append(renderStep(step));
  details.append(list);
  return details;
}

function evidenceOptions(graph) {
  const hubs = (graph?.hubs || []).map((hub) => hub.name).join('、');
  return { title: hubs ? `依据：${hubs}` : '依据图谱' };
}

async function showTurnGraph(id, index) {
  setInspector(true);
  const key = `${id}:${index}`;
  try {
    if (!graphs.has(key)) graphs.set(key, (await api(conversationUrl(id, `/turns/${index}/graph`))).graph);
  } catch (error) {
    showError(error.message);
    return;
  }
  inspector.showEvidence(graphs.get(key), evidenceOptions(graphs.get(key)));
}

function renderTurn(turn, index, id, partial = '') {
  const wrap = el('div', 'turn');
  wrap.append(el('div', 'question', turn.question));
  const card = el('div', 'answer-card');
  const steps = Array.isArray(turn.steps) ? turn.steps : [];
  if (steps.length) card.append(renderSteps(steps));
  if (!turn.answer && partial) card.append(el('div', 'answer-text is-partial', partial));
  if (turn.error) card.append(el('div', 'failed', turn.error));
  else if (!turn.answer && turn.status === 'failed') card.append(el('div', 'failed', '本轮失败。'));
  else if (!turn.answer && turn.status === 'incomplete') card.append(el('div', 'failed', '已达查询上限。'));
  if (turn.answer) card.append(el('div', 'answer-text', turn.answer));
  const foot = el('div', 'turn-foot');
  const button = el('button', 'btn small', '依据图谱');
  button.type = 'button';
  button.addEventListener('click', () => showTurnGraph(id, index));
  foot.append(button);
  card.append(foot);
  wrap.append(card);
  return wrap;
}

/* ---------- 流式问答 ---------- */

function startLive(question) {
  const wrap = el('div', 'turn');
  wrap.append(el('div', 'question', question));
  const card = el('div', 'answer-card is-streaming');
  const details = el('details', 'steps');
  const summary = el('summary', null, '过程');
  const list = el('div', 'step-list');
  details.append(summary, list);
  const status = el('div', 'status-line');
  const statusText = document.createTextNode('正在查询…');
  status.append(el('span', 'spinner'), statusText);
  card.append(details, status);
  wrap.append(card);
  $('thread-inner').append(wrap);
  scrollToBottom(true);
  let queries = 0;
  const notes = [];
  let answer = null;
  return {
    wrap, card, graph: null,
    addStep(step) {
      list.append(renderStep(step));
      if (step.kind === 'query') queries += 1;
      summary.textContent = `过程 · ${queries} 次查询`;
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
    endText(final) {
      if (answer && !final) {
        answer.classList.add('is-note');
        notes.push(answer);
        answer = null;
      }
    },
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
      if (inspectorOn()) inspector.showEvidence(data, evidenceOptions(data));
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

const infer = createInfer($('infer-body'), {
  api,
  errorMessage,
  onOpenCard: (label, name) => openNode(label, name),
});

function bind() {
  for (const button of document.querySelectorAll('.theme-toggle')) button.addEventListener('click', toggleTheme);
  for (const button of document.querySelectorAll('[data-nav="portal"]')) {
    button.addEventListener('click', () => show('portal', { focus: false }));
  }
  $('enter-qa').addEventListener('click', () => { resetToEmpty(); show('app'); });
  $('enter-infer').addEventListener('click', () => show('infer', { focus: false }));
  $('enter-quiz').addEventListener('click', () => show('quiz', { focus: false }));
  $('infer-to-qa').addEventListener('click', () => show('app'));
  $('sidebar-infer').addEventListener('click', () => {
    show('infer', { focus: false, inferOptions: state.current ? { preferIds: [state.current] } : {} });
  });
  $('chat-infer').addEventListener('click', () => {
    const hasTurns = Boolean(state.current && state.view?.turns?.length);
    show('infer', {
      focus: false,
      inferOptions: state.current ? { preferIds: [state.current], autoRun: hasTurns } : {},
    });
  });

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
  const savedInspector = read(INSPECTOR_KEY);
  setInspector(savedInspector ? savedInspector === '1' : isWide(), { remember: false });
  await refreshList();
  try {
    const config = await api('/api/config');
    if (!EFFORTS.includes(read(EFFORT_KEY)) && EFFORTS.includes(config.default_effort)) {
      preferred.effort = config.default_effort;
      $('pref-effort').value = preferred.effort;
    }
  } catch (error) {
    /* keep default */
  }

  const params = new URLSearchParams(location.search);
  if (params.get('screen') === 'quiz') show('quiz', { focus: false });
  else if (params.get('screen') === 'infer') show('infer', { focus: false });
  else if (params.get('node')) {
    const label = params.get('label');
    await openNode(KNOWN_LABELS.includes(label) ? label : 'Disease', params.get('node'));
  } else if (params.get('c')) {
    const id = params.get('c');
    show('app');
    if (await openConversation(id) && params.has('turn')) {
      const index = Number(params.get('turn'));
      const turn = state.view?.turns[index];
      if (turn) showTurnGraph(id, index);
    }
  } else show('portal', { focus: false });
}

init();
