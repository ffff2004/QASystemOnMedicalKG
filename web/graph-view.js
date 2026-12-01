/* A dependency-free knowledge-graph view on SVG.
 *
 * How type is encoded: every node is a shape and carries its name, and the legend names
 * shape + type. Colour only names a family of types (clinical / treatment / process) and
 * uses the first three categorical slots, the ones that validate for "any two can be
 * neighbours" in both themes. Seven hues for seven types would not: that was computed with
 * the palette validator, not guessed.
 */

export const TYPES = {
  Disease: { name: '疾病', family: 'clinical', shape: 'circle' },
  Symptom: { name: '症状', family: 'clinical', shape: 'diamond' },
  Drug: { name: '药品', family: 'treatment', shape: 'pill' },
  Food: { name: '食物', family: 'treatment', shape: 'hexagon' },
  Check: { name: '检查', family: 'process', shape: 'triangle' },
  Department: { name: '科室', family: 'process', shape: 'pentagon' },
  Producer: { name: '厂商', family: 'process', shape: 'ring' },
};

const SVG = 'http://www.w3.org/2000/svg';
const TAU = Math.PI * 2;
const VIEW = { width: 640, height: 440 };
const MAX_LABEL = 8; // characters; longer names are cut and shown in full on hover
const AMBIENT_LABELS = 2; // per relationship group, for the first groups only
const CONTEXT_WEIGHT = 0.45; // how much of the circle a background node counts for
const CONTEXT_RING = 0.5;   // background neighbours sit closer to the hub than evidence
const SPLIT_AT = 6;         // evidence nodes per relationship before a second ring is used
const CARD_LABELS = 3;       // neighbours named per relationship on a knowledge card
const INNER_RING = 0.72;

export const typeOf = (node) => TYPES[node.label] || { name: node.label, family: 'process', shape: 'circle' };

function el(tag, attrs = {}) {
  const node = document.createElementNS(SVG, tag);
  for (const key in attrs) node.setAttribute(key, attrs[key]);
  return node;
}

/* One node mark centred on (0, 0). */
export function mark(shape, radius) {
  const polygon = (sides) => {
    const points = [];
    for (let i = 0; i < sides; i += 1) {
      const angle = -Math.PI / 2 + (TAU * i) / sides;
      points.push(`${(radius * Math.cos(angle)).toFixed(2)},${(radius * Math.sin(angle)).toFixed(2)}`);
    }
    return el('polygon', { points: points.join(' ') });
  };
  switch (shape) {
    case 'diamond': return polygon(4);
    case 'hexagon': return polygon(6);
    case 'pentagon': return polygon(5);
    case 'triangle': return polygon(3);
    case 'pill':
      return el('rect', { x: -radius * 1.25, y: -radius * 0.72, width: radius * 2.5, height: radius * 1.44, rx: radius * 0.72 });
    case 'ring': return el('circle', { r: radius * 0.86 });
    default: return el('circle', { r: radius });
  }
}

/* A small inline swatch for legends and chips. */
export function swatch(label, size = 12) {
  const type = TYPES[label] || TYPES.Check;
  const svg = el('svg', { class: `swatch family-${type.family}`, viewBox: `${-size} ${-size} ${size * 2} ${size * 2}`, width: size * 2, height: size * 2, 'aria-hidden': 'true' });
  svg.append(mark(type.shape, size * 0.82));
  return svg;
}

/* The types present in a graph, in a stable order. */
export function typesIn(data) {
  const present = new Set((data?.nodes || []).map((node) => node.label));
  return Object.keys(TYPES).filter((label) => present.has(label)).map((label) => ({ label, ...TYPES[label] }));
}

function radiusOf(node) {
  if (node.hub) return 17;
  if (node.hit) return 10.5;
  return node.named ? 9 : 6.5; // a named neighbour is drawn at evidence size
}

function textWidth(text, size) {
  let width = 0;
  for (const char of text) width += char.charCodeAt(0) > 0x2e7f ? size : size * 0.58;
  return width;
}

const shortName = (name) => (name.length > MAX_LABEL ? `${name.slice(0, MAX_LABEL)}…` : name);

/* Where a hub's neighbours may go: [start, sweep] in radians (0 = right, clockwise on screen). */
function sector(hubIndex, hubs) {
  if (hubs === 1) return [-Math.PI / 2 - 0.3, TAU];
  if (hubs === 2) return hubIndex === 0 ? [Math.PI * 0.42, Math.PI * 1.16] : [-Math.PI * 0.58, Math.PI * 1.16];
  if (hubIndex === 0) return [Math.PI * 0.55, Math.PI * 0.9];
  if (hubIndex === hubs - 1) return [-Math.PI * 0.45, Math.PI * 0.9];
  return [-Math.PI / 2 - 1.9, 3.8];
}

/* Deterministic radial layout: each hub's neighbours fill a sector, grouped by relationship.
 *
 * "evidence" labels only what an answer used and keeps background neighbours small and unnamed
 * on an inner ring. "all" (knowledge cards, the landing picture) names every neighbour.
 * A relationship with many labelled nodes alternates two rings.
 */
function layout(data, { ambient, labelsAll }) {
  const nodes = data.nodes || [];
  const hubs = nodes.filter((node) => node.hub);
  const byId = new Map(nodes.map((node) => [node.id, node]));
  const placed = new Map();
  if (!hubs.length) {
    nodes.forEach((node, index) => {
      const x = ((index + 1) * VIEW.width) / (nodes.length + 1);
      placed.set(node.id, { x, y: VIEW.height / 2, showLabel: node.hit || labelsAll, order: ['down', 'up'] });
    });
  }
  const spread = hubs.length > 1 ? VIEW.width * 0.25 : 0;
  const outer = hubs.length > 1 ? Math.min(VIEW.height * 0.44, VIEW.width * 0.215) : Math.min(VIEW.width, VIEW.height) * 0.43;
  hubs.forEach((hub, hubIndex) => {
    const centre = { x: VIEW.width / 2 + (hubs.length > 1 ? (hubIndex / (hubs.length - 1) - 0.5) * 2 * spread : 0), y: VIEW.height / 2 };
    placed.set(hub.id, { ...centre, hub: true });
    const groups = new Map();
    for (const edge of data.edges || []) {
      if (edge.from !== hub.id || !byId.has(edge.to)) continue;
      const key = `${edge.type}`;
      if (!groups.has(key)) groups.set(key, { hit: [], context: [] });
      const target = byId.get(edge.to);
      if (!target.hub) (target.hit ? groups.get(key).hit : groups.get(key).context).push(target);
    }
    const [start, sweep] = sector(hubIndex, hubs.length);
    const populated = [...groups.values()].filter((group) => group.hit.length + group.context.length);
    // Relationships that carry evidence get most of the circle; a group of background
    // neighbours needs only a sliver. Equal shares once stacked ten labelled nodes into 36 degrees.
    const weight = (group) => group.hit.length + group.context.length * CONTEXT_WEIGHT;
    const total = populated.reduce((sum, group) => sum + weight(group), 0);
    let from = start;
    populated.forEach((group, groupIndex) => {
      const share = total ? (sweep * weight(group)) / total : sweep;
      const place = (list, kind) => {
        const count = list.length;
        const labelled = kind === 'hit' || labelsAll;
        // Two rings: no two labelled neighbours then share a radius.
        const split = labelled && count > SPLIT_AT;
        list.forEach((node, index) => {
          const angle = from + ((index + 0.5) / count) * share;
          const radius = kind === 'context' && !labelsAll ? outer * CONTEXT_RING : split && index % 2 === 1 ? outer * INNER_RING : outer;
          const x = centre.x + radius * Math.cos(angle);
          const y = centre.y + radius * Math.sin(angle);
          const above = y < centre.y;
          const right = x >= centre.x;
          // Where a label may go, best first. One ring: alternate above and below. Two rings:
          // the outer ring writes away from the hub, the inner ring towards it; beside the hub
          // that means sideways, so a horizontal placement is the second try.
          const vertical = above ? 'up' : 'down';
          const inward = above ? 'down' : 'up';
          const near = index % 2 ? 'up' : 'down';
          // First the preferred side, then sideways, then the other side, then a second row.
          const first = !split ? near : index % 2 === 0 ? vertical : inward;
          const side = right ? 'right' : 'left';
          const order = !split ? [first, side, first === 'up' ? 'down' : 'up', side === 'right' ? 'left' : 'right', `far-${first}`]
            : index % 2 === 0 ? [first, side, inward, side === 'right' ? 'left' : 'right', `far-${first}`]
              : [first, side === 'right' ? 'left' : 'right', vertical, side, `far-${first}`];
          placed.set(node.id, {
            x, y, angle, order,
            // On the landing page a few neighbours are named even when none is evidence:
            // the first of every group, and one more in the first two.
            // A card names the first few of every relationship; the full lists sit below the picture.
            showLabel: labelled && (ambient ? index < (groupIndex < 2 ? AMBIENT_LABELS : 1) : kind === 'hit' || index < CARD_LABELS),
          });
          node.named = Boolean(placed.get(node.id).showLabel);
        });
      };
      if (group.hit.length) place(group.hit, 'hit');
      if (group.context.length) place(group.context, 'context');
      from += share;
    });
  });
  for (const node of nodes) {
    if (!placed.has(node.id)) placed.set(node.id, { x: VIEW.width / 2, y: VIEW.height / 2, showLabel: false, order: ['down', 'up'] });
  }
  for (const node of nodes) node.named = node.hub || Boolean(placed.get(node.id).showLabel);
  placeLabels(nodes, placed);
  return placed;
}

const LABEL = { size: 13, hubSize: 15, height: 17, up: 19, down: 26, side: 18, margin: 3, row: 23 };

/* A label in one of six places around a node.
 *
 * `dx` and `dy` are the text baseline OFFSET from the node (the node's group is translated to
 * the node, so an absolute coordinate would be added twice); `box` is absolute. "far" is a
 * second row, for when the first is taken.
 */
function labelCandidate(x, y, width, where) {
  const half = width / 2;
  const centered = (offset) => ({ dx: 0, dy: offset + 14, anchor: 'middle', box: [x - half, y + offset, x + half, y + offset + LABEL.height] });
  switch (where) {
    case 'up': return centered(-LABEL.up - LABEL.height);
    case 'down': return centered(LABEL.down);
    case 'far-up': return centered(-LABEL.up - LABEL.height - LABEL.row);
    case 'far-down': return centered(LABEL.down + LABEL.row);
    case 'right':
      return { dx: LABEL.side, dy: 5, anchor: 'start', box: [x + LABEL.side, y - LABEL.height / 2, x + LABEL.side + width, y + LABEL.height / 2] };
    default:
      return { dx: -LABEL.side, dy: 5, anchor: 'end', box: [x - LABEL.side - width, y - LABEL.height / 2, x - LABEL.side, y + LABEL.height / 2] };
  }
}

function touches(box, taken) {
  return taken.some((other) => box[0] < other[2] + LABEL.margin && box[2] > other[0] - LABEL.margin
    && box[1] < other[3] + LABEL.margin && box[3] > other[1] - LABEL.margin);
}

/* Give every named node the first placement that touches neither a node nor an earlier label. */
function placeLabels(nodes, placed) {
  const taken = [];
  for (const node of nodes) {
    const spot = placed.get(node.id);
    // A little more than the node itself, so that names keep clear of neighbouring dots.
    const reach = radiusOf(node) + 4;
    spot.nodeBox = [spot.x - reach, spot.y - reach, spot.x + reach, spot.y + reach];
    taken.push(spot.nodeBox);
  }
  for (const node of [...nodes.filter((item) => item.hub), ...nodes.filter((item) => !item.hub)]) {
    const spot = placed.get(node.id);
    if (node.hub) {
      const half = textWidth(shortName(node.name), LABEL.hubSize) / 2;
      spot.label = { dx: 0, dy: 39, anchor: 'middle', box: [spot.x - half, spot.y + 25, spot.x + half, spot.y + 25 + LABEL.height] };
    } else if (spot.showLabel) {
      const width = textWidth(shortName(node.name), LABEL.size);
      const first = spot.order.map((where) => labelCandidate(spot.x, spot.y, width, where));
      spot.label = first.find((candidate) => !touches(candidate.box, taken)) || first[0];
    }
    if (spot.label) taken.push(spot.label.box);
  }
}

/* The box that bounds every node and its label, so that nothing is clipped. */
function bounds(nodes, placed) {
  let minX = Infinity; let minY = Infinity; let maxX = -Infinity; let maxY = -Infinity;
  for (const node of nodes) {
    const spot = placed.get(node.id);
    if (!spot) continue;
    const reach = radiusOf(node) + 2;
    const box = spot.label ? spot.label.box : [spot.x, spot.y, spot.x, spot.y];
    minX = Math.min(minX, spot.x - reach, box[0]); maxX = Math.max(maxX, spot.x + reach, box[2]);
    minY = Math.min(minY, spot.y - reach, box[1]); maxY = Math.max(maxY, spot.y + reach, box[3]);
  }
  return Number.isFinite(minX) ? { minX, minY, maxX, maxY } : { minX: 0, minY: 0, maxX: VIEW.width, maxY: VIEW.height };
}

function edgePath(from, to, trimmed) {
  const dx = to.x - from.x; const dy = to.y - from.y;
  const length = Math.hypot(dx, dy) || 1;
  const ux = dx / length; const uy = dy / length;
  // Hub-to-hub links bend; radial links stay straight.
  const bend = trimmed.hubLink ? length * 0.16 : 0;
  const cx = (from.x + to.x) / 2 - uy * bend; const cy = (from.y + to.y) / 2 + ux * bend;
  const startTrim = trimmed.start; const endTrim = trimmed.end;
  const sx = from.x + ux * startTrim; const sy = from.y + uy * startTrim;
  const ex = to.x - ux * endTrim; const ey = to.y - uy * endTrim;
  if (!bend) return `M${sx.toFixed(1)} ${sy.toFixed(1)}L${ex.toFixed(1)} ${ey.toFixed(1)}`;
  const t = startTrim / length; const t2 = 1 - endTrim / length;
  const point = (u) => ({ x: (1 - u) * (1 - u) * from.x + 2 * (1 - u) * u * cx + u * u * to.x, y: (1 - u) * (1 - u) * from.y + 2 * (1 - u) * u * cy + u * u * to.y });
  const p1 = point(t); const p2 = point(t2);
  return `M${p1.x.toFixed(1)} ${p1.y.toFixed(1)}Q${cx.toFixed(1)} ${cy.toFixed(1)} ${p2.x.toFixed(1)} ${p2.y.toFixed(1)}`;
}

export function createGraphView(container, { onClick } = {}) {
  const root = el('svg', { class: 'gv', role: 'img', 'aria-label': '知识图谱' });
  const tooltip = document.createElement('div');
  tooltip.className = 'gv-tip';
  tooltip.setAttribute('role', 'tooltip');
  container.replaceChildren(root, tooltip);
  let current = null;
  let ambient = false;

  function describe(node, edge) {
    const type = typeOf(node).name;
    return edge ? `${node.name} · ${type} · ${edge.direction === 'in' ? '→' : '←'} ${edge.label}` : `${node.name} · ${type}${node.hub ? ' · 当前节点' : ''}`;
  }

  function focus(nodeGroup, on) {
    const id = nodeGroup.dataset.id;
    root.querySelectorAll('.gv-edge').forEach((path) => {
      if (path.dataset.from === id || path.dataset.to === id) path.classList.toggle('is-active', on);
    });
    nodeGroup.classList.toggle('is-active', on);
    if (!on) { tooltip.classList.remove('is-on'); return; }
    const node = current.byId.get(id);
    const edge = current.edges.find((item) => item.from === id || item.to === id);
    tooltip.textContent = describe(node, node.hub ? null : edge);
    const box = nodeGroup.getBoundingClientRect();
    const host = container.getBoundingClientRect();
    tooltip.style.left = `${Math.min(Math.max(box.left - host.left + box.width / 2, 70), host.width - 70)}px`;
    tooltip.style.top = `${box.top - host.top - 34}px`;
    tooltip.classList.add('is-on');
  }

  function render(data, { animate = true, labels = 'evidence' } = {}) {
    current = { ...(data || { nodes: [], edges: [] }), byId: new Map((data?.nodes || []).map((node) => [node.id, node])) };
    const nodes = current.nodes || [];
    const placed = layout(current, { ambient, labelsAll: labels === 'all' });
    const box = bounds(nodes, placed);
    const pad = ambient ? 34 : 8; // the landing picture rotates slowly and must not clip its labels
    root.setAttribute('viewBox', `${(box.minX - pad).toFixed(0)} ${(box.minY - pad).toFixed(0)} ${(box.maxX - box.minX + pad * 2).toFixed(0)} ${(box.maxY - box.minY + pad * 2).toFixed(0)}`);
    root.replaceChildren();
    root.classList.toggle('is-empty', !nodes.length);

    const defs = el('defs');
    const arrow = el('marker', { id: 'gv-arrow', viewBox: '0 0 10 10', refX: '9', refY: '5', markerWidth: '7', markerHeight: '7', markerUnits: 'userSpaceOnUse', orient: 'auto-start-reverse' });
    arrow.append(el('path', { d: 'M0 0L10 5L0 10z', class: 'gv-arrow' }));
    defs.append(arrow);
    const scene = el('g', { class: 'gv-scene' });
    root.append(defs, scene);

    for (const edge of current.edges || []) {
      const from = placed.get(edge.from); const to = placed.get(edge.to);
      if (!from || !to) continue;
      const source = current.byId.get(edge.from); const target = current.byId.get(edge.to);
      // Arrows always point the way the relationship does: hub -> neighbour, or neighbour -> hub.
      const outward = edge.direction !== 'in';
      const head = outward ? { spot: to, node: target } : { spot: from, node: source };
      const tail = outward ? { spot: from, node: source } : { spot: to, node: target };
      const hubLink = Boolean(source.hub && target.hub);
      scene.append(el('path', {
        class: `gv-edge${head.node.hit || tail.node.hit ? '' : ' is-faint'}${hubLink ? ' is-hub-link' : ''}`,
        d: edgePath(tail.spot, head.spot, { hubLink, start: radiusOf(tail.node) + (tail.node.hub ? 4 : 2), end: radiusOf(head.node) + 6 }),
        'marker-end': 'url(#gv-arrow)', 'data-from': edge.from, 'data-to': edge.to,
      }));
    }

    const nameLayer = el('g', { class: 'gv-labels' });
    nodes.forEach((node, index) => {
      const spot = placed.get(node.id);
      const type = typeOf(node);
      const group = el('g', {
        class: `gv-node family-${type.family}${node.hub ? ' is-hub' : ''}${node.hit ? ' is-hit' : ''}`
          + `${!node.hub && !node.hit ? spot.label ? ' is-named' : ' is-context' : ''}`,
        transform: `translate(${spot.x.toFixed(1)} ${spot.y.toFixed(1)})`, tabindex: ambient ? '-1' : '0',
        role: 'button', 'aria-label': `${node.name}，${type.name}`, 'data-id': node.id,
      });
      if (animate) {
        group.style.setProperty('--delay', `${Math.min(index, 30) * 18}ms`);
        group.classList.add('is-entering');
        requestAnimationFrame(() => group.classList.remove('is-entering'));
      }
      const shape = mark(type.shape, radiusOf(node));
      shape.classList.add('gv-mark');
      if (node.hub) shape.classList.add('is-hub-mark');
      group.append(shape);
      if (node.hit && !node.hub) group.append(el('circle', { class: 'gv-ring', r: radiusOf(node) + 4 }));
      if (spot.label) {
        // Names live in a layer above every node, so a later node never hides an earlier name.
        const label = el('text', { class: `gv-label${node.hub ? ' is-hub' : ''}`, 'text-anchor': spot.label.anchor,
          x: (spot.x + spot.label.dx).toFixed(1), y: (spot.y + spot.label.dy).toFixed(1) });
        label.textContent = shortName(node.name);
        nameLayer.append(label);
      }
      if (!ambient) {
        group.addEventListener('pointerenter', () => focus(group, true));
        group.addEventListener('pointerleave', () => focus(group, false));
        group.addEventListener('focus', () => focus(group, true));
        group.addEventListener('blur', () => focus(group, false));
        group.addEventListener('click', () => onClick?.(node));
        group.addEventListener('keydown', (event) => {
          if (event.key === 'Enter' || event.key === ' ') { event.preventDefault(); onClick?.(node); }
        });
      }
      scene.append(group);
    });
    scene.append(nameLayer);
    return current;
  }

  function clear() {
    current = null;
    root.replaceChildren();
    root.classList.add('is-empty');
    tooltip.classList.remove('is-on');
  }

  function setAmbient(on) {
    ambient = Boolean(on);
    root.classList.toggle('is-ambient', ambient);
  }

  clear();
  return { render, clear, ambient: setAmbient, get data() { return current; } };
}
