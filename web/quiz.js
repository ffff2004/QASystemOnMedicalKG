/* 猜疾病：看症状，猜疾病。题目、答案和解释都来自图谱本身，不需要模型。 */

import { createGraphView, swatch, typesIn } from './graph-view.js';

const STORE = 'medical-kg-quiz';

function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

export function createQuiz(root, { api, onOpenCard }) {
  let tally = read();
  let quiz = null;
  let round = 0; // ignores answers to rounds that were left before the request returned

  function read() {
    try {
      return JSON.parse(localStorage.getItem(STORE)) || { rounds: 0, right: 0 };
    } catch (error) {
      return { rounds: 0, right: 0 };
    }
  }

  function save() {
    try {
      localStorage.setItem(STORE, JSON.stringify(tally));
    } catch (error) {
      /* storage may be unavailable; the score then simply does not persist */
    }
  }

  const scoreLine = () => (tally.rounds ? `已答 ${tally.rounds} 题 · 答对 ${tally.right} 题` : '还没有答题记录');

  function shell() {
    const head = el('header', 'quiz-head');
    const title = el('div');
    title.append(el('h1', null, '猜疾病'), el('p', null, '根据图谱里记录的症状，猜出这是哪种疾病。题目、答案和解释都来自图谱。'));
    head.append(title, el('div', 'quiz-score', scoreLine()));
    const main = el('div', 'quiz-main');
    const left = el('div', 'panel flush');
    const right = el('aside', 'quiz-side');
    main.append(left, right);
    root.replaceChildren(head, main);
    return { left, right };
  }

  const rules = () => {
    const box = el('div', 'panel flush');
    const list = el('ul');
    for (const line of [
      '每题给出同一种疾病的 4 个症状，从 4 个疾病中选出它。',
      '干扰选项是图谱里与答案有共同症状的疾病，所以并不容易。',
      '答完后右侧会画出答案在图谱里的症状，答错时会说明你选的那个为什么像。',
    ]) list.append(el('li', null, line));
    box.append(el('h2', null, '怎么玩'), list);
    return box;
  };

  const retry = (again) => {
    const button = el('button', 'btn', '重试');
    button.type = 'button';
    button.addEventListener('click', again);
    return button;
  };

  function render(left, right) {
    const clues = el('ol', 'clues');
    quiz.clues.forEach((clue, index) => {
      const item = el('li');
      item.append(el('span', 'no', String(index + 1).padStart(2, '0')), el('span', null, clue));
      clues.append(item);
    });
    const options = el('div', 'options');
    const buttons = quiz.options.map((name) => {
      const button = el('button', 'option');
      button.type = 'button';
      button.dataset.name = name;
      button.append(el('span', null, name), el('span', 'mark'));
      button.addEventListener('click', () => pick(name, left, right));
      options.append(button);
      return button;
    });
    left.replaceChildren(el('h2', null, '以下 4 个症状属于哪种疾病？'), clues, options);
    right.replaceChildren(rules());
  }

  async function pick(name, left, right) {
    const buttons = [...left.querySelectorAll('.option')];
    buttons.forEach((button) => { button.disabled = true; });
    let payload;
    try {
      payload = await api(`/api/quiz/${quiz.id}/check`, { method: 'POST', body: JSON.stringify({ answer: name }) });
    } catch (error) {
      left.append(el('div', 'failed', `判题失败：${error.message}`), retry(() => pick(name, left, right)));
      return;
    }
    const result = payload.result;
    tally.rounds += 1;
    tally.right += result.correct ? 1 : 0;
    save();
    root.querySelector('.quiz-score').textContent = scoreLine();
    for (const button of buttons) {
      const value = button.dataset.name;
      button.classList.toggle('is-right', value === result.answer);
      button.classList.toggle('is-wrong', value === name && !result.correct);
      button.querySelector('.mark').textContent = value === result.answer ? '答案' : value === name ? '你的选择' : '';
    }

    const verdict = el('div', `verdict ${result.correct ? 'is-right' : 'is-wrong'}`);
    verdict.append(el('strong', null, result.correct ? `答对了，就是「${result.answer}」。` : `正确答案是「${result.answer}」。`));
    if (!result.correct) {
      verdict.append(el('span', null, result.shared.length
        ? `你选的「${name}」与它有 ${result.shared.length} 个共同症状：${result.shared.join('、')}，所以容易混淆。`
        : `图谱里没有记录「${name}」与它的共同症状。`));
    }
    const actions = el('div', 'actions');
    const next = el('button', 'btn primary', '下一题');
    next.type = 'button';
    next.addEventListener('click', () => start());
    const card = el('button', 'btn', '查看它的知识卡片');
    card.type = 'button';
    card.addEventListener('click', () => onOpenCard('Disease', result.answer));
    actions.append(next, card);
    verdict.append(actions);
    left.append(verdict);

    right.replaceChildren(el('h2', null, '答案在图谱里的症状'));
    const frame = el('div', 'graph-frame');
    const view = createGraphView(frame, { onClick: (node) => onOpenCard(node.label, node.name) });
    view.render(payload.graph);
    const legend = el('div', 'legend');
    for (const type of typesIn(payload.graph)) {
      const item = el('span');
      item.append(swatch(type.label), document.createTextNode(type.name));
      legend.append(item);
    }
    right.append(frame, legend, el('p', 'note', '带描边的是题目给出的症状；点任意节点可以打开它的知识卡片。'));
  }

  async function start() {
    const sequence = ++round;
    const { left, right } = shell();
    left.append(el('div', 'card-loading', '正在从图谱里出题…'));
    right.append(rules());
    let data;
    try {
      data = (await api('/api/quiz')).quiz;
    } catch (error) {
      if (sequence !== round) return;
      left.replaceChildren(el('div', 'failed', `出题失败：${error.message}`), retry(start));
      return;
    }
    if (sequence !== round) return;
    quiz = data;
    render(left, right);
  }

  return { start };
}
