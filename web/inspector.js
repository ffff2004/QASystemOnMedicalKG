/* 右侧图谱面板：搜索节点、依据子图与知识卡片。 */

import { createGraphView, swatch, typeOf, typesIn } from './graph-view.js';

const ASK = {
  Disease: (name) => `${name}有哪些症状？`,
  Symptom: (name) => `${name}可能是哪些疾病的症状？`,
  Drug: (name) => `${name}常用于哪些疾病？`,
  Food: (name) => `${name}适合哪些疾病的人吃？`,
  Check: (name) => `${name}用来检查哪些疾病？`,
  Department: (name) => `${name}主要诊治哪些疾病？`,
  Producer: (name) => `${name}生产哪些药品？`,
};

const LONG_TEXT = 160;

function el(tag, className, content) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (content instanceof Node) node.append(content);
  else if (content !== undefined) node.textContent = content;
  return node;
}

function chip(node, onClick) {
  const button = el('button', 'chip');
  button.type = 'button';
  button.append(swatch(node.label), document.createTextNode(node.name));
  button.addEventListener('click', onClick);
  return button;
}

export function createInspector(root, { api, onAsk }) {
  const find = (id) => root.querySelector(`#${id}`);
  const tabs = [...root.querySelectorAll('.tab')];
  const panes = { graph: find('pane-graph'), card: find('pane-card') };
  const graphView = createGraphView(find('graph-canvas'), {
    onClick: (node) => showCard(node.label, node.name),
  });
  let cardSequence = 0;

  function setTab(name) {
    for (const tab of tabs) tab.setAttribute('aria-selected', String(tab.dataset.tab === name));
    for (const key in panes) panes[key].hidden = key !== name;
  }
  for (const tab of tabs) tab.addEventListener('click', () => setTab(tab.dataset.tab));

  function showEvidence(data, { title = '依据图谱' } = {}) {
    setTab('graph');
    const nodes = data?.nodes || [];
    const edges = data?.edges || [];
    graphView.render(data);
    find('graph-canvas').hidden = !nodes.length;
    find('graph-title').textContent = title;
    find('graph-empty').hidden = nodes.length > 0;

    const legend = find('graph-legend');
    legend.replaceChildren();
    const byId = new Map(nodes.map((node) => [node.id, node]));
    const rows = new Map();
    for (const edge of edges) {
      const hubId = byId.get(edge.from)?.hub ? edge.from : edge.to;
      const other = byId.get(edge.from === hubId ? edge.to : edge.from);
      if (!hubId || !other) continue;
      const key = `${hubId}|${edge.title}`;
      if (!rows.has(key)) rows.set(key, { title: edge.title, names: [] });
      rows.get(key).names.push(other);
    }
    if (!nodes.length) {
      find('graph-groups').replaceChildren();
      return;
    }
    for (const type of typesIn(data)) {
      const item = el('span');
      item.append(swatch(type.label), document.createTextNode(type.name));
      legend.append(item);
    }

    const groups = find('graph-groups');
    groups.replaceChildren();
    for (const row of rows.values()) {
      const section = el('section', 'group');
      const chips = el('div', 'chips');
      for (const node of row.names) chips.append(chip(node, () => showCard(node.label, node.name)));
      section.append(el('h3', null, row.title), chips);
      groups.append(section);
    }
  }

  async function showCard(label, name) {
    setTab('card');
    const body = find('card-body');
    body.replaceChildren(el('div', 'card-loading', '正在读取…'));
    const sequence = ++cardSequence;
    let data;
    try {
      data = await api(`/api/node?label=${encodeURIComponent(label)}&name=${encodeURIComponent(name)}`);
    } catch (error) {
      if (sequence === cardSequence) body.replaceChildren(el('div', 'failed', error.message));
      return;
    }
    if (sequence !== cardSequence) return;
    const { card, graph } = data;

    const title = el('div', 'card-title');
    title.append(swatch(card.label), el('h2', null, card.name));
    const ask = el('button', 'btn small', '就它提问');
    ask.type = 'button';
    ask.addEventListener('click', () => onAsk?.(ASK[card.label]?.(card.name) ?? `${card.name}是什么？`));
    title.append(ask);

    const frame = el('div', 'graph-frame');
    const view = createGraphView(frame, { onClick: (node) => showCard(node.label, node.name) });
    view.render(graph, { labels: 'all' });
    const legend = el('div', 'legend');
    for (const type of typesIn(graph)) {
      const item = el('span');
      item.append(swatch(type.label), document.createTextNode(type.name));
      legend.append(item);
    }

    const properties = el('dl', 'props');
    for (const [keyName, value] of Object.entries(card.properties)) {
      if (keyName === '名称') continue;
      const row = el('div');
      const text = Array.isArray(value) ? value.join('、') : value;
      const long = text.length > LONG_TEXT;
      if (long) row.classList.add('is-long');
      row.append(el('dt', null, keyName), el('dd', null, text));
      if (long) {
        const more = el('button', 'more', '展开');
        more.type = 'button';
        more.addEventListener('click', () => {
          row.classList.toggle('is-open');
          more.textContent = row.classList.contains('is-open') ? '收起' : '展开';
        });
        row.append(more);
      }
      properties.append(row);
    }

    const sections = card.groups.map((group) => {
      const section = el('section', 'group');
      const chips = el('div', 'chips');
      for (const neighbour of group.names) chips.append(chip({ label: group.target, name: neighbour }, () => showCard(group.target, neighbour)));
      section.append(el('h3', null, group.label), chips);
      return section;
    });
    body.replaceChildren(
      title,
      frame,
      legend,
      properties,
      ...sections,
    );
  }

  const input = find('lookup-input');
  const results = find('lookup-results');
  let timer = 0;
  let cursor = -1;
  let candidates = [];

  function hideResults() {
    results.hidden = true;
    cursor = -1;
  }

  function drawResults(query) {
    results.replaceChildren();
    if (!candidates.length) {
      results.hidden = false;
      results.append(el('li', null, el('div', 'empty-note', `未找到“${query}”`)));
      return;
    }
    for (const node of candidates) {
      const item = el('li');
      const button = el('button');
      button.type = 'button';
      button.append(document.createTextNode(node.name), el('span', 'kind', typeOf(node).name));
      button.addEventListener('click', () => { hideResults(); input.value = ''; showCard(node.label, node.name); });
      item.append(button);
      results.append(item);
    }
    results.hidden = false;
    cursor = -1;
  }

  async function search(query) {
    try {
      candidates = (await api(`/api/search?q=${encodeURIComponent(query)}&limit=8`)).candidates;
    } catch (error) {
      candidates = [];
      results.hidden = false;
      results.replaceChildren(el('li', null, el('div', 'empty-note', error.message)));
      return;
    }
    if (input.value.trim() === query) drawResults(query);
  }

  input.addEventListener('input', () => {
    clearTimeout(timer);
    const query = input.value.trim();
    if (!query) { hideResults(); return; }
    timer = setTimeout(() => search(query), 180);
  });
  input.addEventListener('keydown', (event) => {
    const items = [...results.querySelectorAll('li')];
    if (!items.length || results.hidden) return;
    if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
      event.preventDefault();
      cursor = (cursor + (event.key === 'ArrowDown' ? 1 : items.length - 1)) % items.length;
      items.forEach((item, index) => item.classList.toggle('is-cursor', index === cursor));
    } else if (event.key === 'Enter' && cursor >= 0) {
      event.preventDefault();
      items[cursor].querySelector('button')?.click();
    } else if (event.key === 'Escape') {
      hideResults();
    }
  });
  input.addEventListener('focusout', (event) => {
    if (!results.contains(event.relatedTarget)) hideResults();
  });

  return { showEvidence, showCard, setTab, focusSearch: () => input.focus() };
}
