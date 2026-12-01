"""Deterministic, model-free features over the read-only medical knowledge graph.

Everything here runs Cypher that is written in this file (never model output) through
``CypherGraph.read``; every value is a bound parameter.
"""

import random
import re
import uuid

from cypher_graph import GraphQueryError

LABELS = ("Disease", "Symptom", "Drug", "Food", "Check", "Department", "Producer")
LABEL_NAMES = {
    "Disease": "疾病", "Symptom": "症状", "Drug": "药品", "Food": "食物",
    "Check": "检查", "Department": "科室", "Producer": "厂商",
}
REL_NAMES = {
    "has_symptom": "症状", "acompany_with": "并发症", "belongs_to": "所属科室",
    "common_drug": "常用药品", "recommand_drug": "好评药品", "drugs_of": "生产药品",
    "need_check": "诊断检查", "no_eat": "忌吃", "do_eat": "宜吃", "recommand_eat": "推荐食谱",
}
PROPERTY_NAMES = (
    ("name", "名称"), ("desc", "简介"), ("cause", "病因"), ("prevent", "预防"),
    ("easy_get", "易感人群"), ("cure_department", "就诊科室"), ("cure_way", "治疗方式"),
    ("cure_lasttime", "治疗周期"), ("cured_prob", "治愈率"),
)

# Colloquial words are rewritten to the names medicine uses before any fuzzy matching.
_WORD_SYNONYMS = {
    "拉肚子": "腹泻", "拉稀": "腹泻", "发烧": "发热", "心梗": "心肌梗死", "脑梗": "脑梗塞",
    "羊癫疯": "癫痫", "羊角风": "癫痫", "半身不遂": "偏瘫", "心慌": "心悸", "盲肠炎": "阑尾炎",
    "腰间盘突出": "腰椎间盘突出", "腰突": "腰椎间盘突出", "手足口": "手足口病", "脚气": "足癣",
    "肚子": "腹", "胸口": "胸", "嗓子": "咽喉",
}
_WORD_PATTERN = re.compile("|".join(sorted(_WORD_SYNONYMS, key=len, reverse=True)))
_CHAR_SYNONYMS = {"疼": "痛"}

_LABEL_ORDER = {label: index for index, label in enumerate(LABELS)}
_SEARCH_LIMIT = 80
_HUB_LOOKUPS = 6

_SEARCH_EXACT = 'MATCH (n{label}) WHERE n.name = $kw RETURN n.name AS name, labels(n)[0] AS label'
_SEARCH_COMBINED = (
    'MATCH (n{label}) WHERE n.name = $kw OR n.name STARTS WITH $kw OR n.name CONTAINS $kw '
    'RETURN n.name AS name, labels(n)[0] AS label, '
    'CASE WHEN n.name = $kw THEN 0 WHEN n.name STARTS WITH $kw THEN 1 ELSE 2 END AS rank '
    f'ORDER BY rank, size(n.name), name LIMIT {_SEARCH_LIMIT}')
_SEARCH_CONTAINS = (
    'MATCH (n{label}) WHERE n.name CONTAINS $kw RETURN n.name AS name, labels(n)[0] AS label '
    f'ORDER BY size(n.name), name LIMIT {_SEARCH_LIMIT}')

_NEIGHBOURHOOD = (
    'MATCH (h:{label} {{name: $name}})-[r]-(n){types} '
    'WITH type(r) AS type, CASE WHEN startNode(r) = h THEN 1 ELSE 0 END AS outgoing, '
    'labels(n)[0] AS label, n.name AS name '
    'ORDER BY CASE WHEN name IN $hits THEN 0 ELSE 1 END, size(name), name '
    'RETURN type, outgoing, label, count(*) AS total, collect(name)[..$per] AS names')
_PROPERTIES = 'MATCH (n:{label} {{name: $name}}) RETURN properties(n) AS props'
_HUB_LINK = 'MATCH (a:{a} {{name: $a}})-[r]->(b:{b} {{name: $b}}) RETURN type(r) AS type'

# (hub label, relationship, direction seen from the hub, neighbour label) -> card section title
_TITLES = {
    ("Disease", "has_symptom", "out", "Symptom"): "症状",
    ("Disease", "acompany_with", "out", "Disease"): "并发症",
    ("Disease", "acompany_with", "in", "Disease"): "可能并发本病的疾病",
    ("Disease", "common_drug", "out", "Drug"): "常用药品",
    ("Disease", "recommand_drug", "out", "Drug"): "好评药品",
    ("Disease", "need_check", "out", "Check"): "诊断检查",
    ("Disease", "no_eat", "out", "Food"): "忌吃",
    ("Disease", "do_eat", "out", "Food"): "宜吃",
    ("Disease", "recommand_eat", "out", "Food"): "推荐食谱",
    ("Disease", "belongs_to", "out", "Department"): "所属科室",
    ("Symptom", "has_symptom", "in", "Disease"): "有此症状的疾病",
    ("Drug", "common_drug", "in", "Disease"): "常用此药的疾病",
    ("Drug", "recommand_drug", "in", "Disease"): "好评此药的疾病",
    ("Drug", "drugs_of", "in", "Producer"): "生产厂家",
    ("Food", "no_eat", "in", "Disease"): "忌吃此食物的疾病",
    ("Food", "do_eat", "in", "Disease"): "宜吃此食物的疾病",
    ("Food", "recommand_eat", "in", "Disease"): "推荐此食谱的疾病",
    ("Check", "need_check", "in", "Disease"): "需要此检查的疾病",
    ("Department", "belongs_to", "in", "Department"): "下属科室",
    ("Department", "belongs_to", "in", "Disease"): "所属疾病",
    ("Department", "belongs_to", "out", "Department"): "上级科室",
    ("Producer", "drugs_of", "out", "Drug"): "生产药品",
}

_QUIZ_POOL = (
    'MATCH (d:Disease)-[:has_symptom]->(s:Symptom) '
    'WITH d, count(DISTINCT s) AS symptoms WHERE symptoms >= 5 '
    'WITH d ORDER BY rand() LIMIT 4 '
    'MATCH (d)-[:has_symptom]->(s:Symptom) '
    'OPTIONAL MATCH (s)<-[:has_symptom]-(other:Disease) '
    'RETURN d.name AS disease, s.name AS symptom, count(DISTINCT other) AS diseases')
_SIMILAR = (
    'MATCH (d:Disease {name: $name})-[:has_symptom]->(s:Symptom)<-[:has_symptom]-(o:Disease) '
    'WHERE o.name <> $name '
    'RETURN o.name AS name, collect(DISTINCT s.name) AS shared '
    'ORDER BY size(shared) DESC, name LIMIT 8')
_CLUES = 4
_OPTIONS = 4
_CLUE_CHARS = 20

_LABEL_COUNTS = 'MATCH (n) RETURN labels(n)[0] AS label, count(*) AS n'
_RELATIONSHIP_COUNT = 'MATCH ()-[r]->() RETURN count(*) AS n'
_TOP_DISEASES = (
    'MATCH (d:Disease)-[r]-() RETURN d.name AS name, count(r) AS facts '
    'ORDER BY facts DESC, name LIMIT $limit')
_REVERSE_INFER = (
    'MATCH (d:Disease)-[:has_symptom]->(s:Symptom) WHERE s.name IN $symptoms '
    'WITH d, collect(DISTINCT s.name) AS matched, count(DISTINCT s) AS hits '
    'OPTIONAL MATCH (d)-[:has_symptom]->(all_s:Symptom) '
    'RETURN d.name AS name, matched, hits, count(DISTINCT all_s) AS total_symptoms '
    'ORDER BY hits DESC, total_symptoms ASC, name ASC LIMIT $limit')


def _overlap(first, second):
    """Length of the longest common substring; cheap for the short names involved."""
    best, previous = 0, [0] * (len(second) + 1)
    for i, left in enumerate(first, 1):
        current = [0] * (len(second) + 1)
        for j, right in enumerate(second, 1):
            if left == right:
                current[j] = previous[j - 1] + 1
                best = max(best, current[j])
        previous = current
    return best


def _variants(keyword):
    seen, out = set(), []
    words = [_WORD_PATTERN.sub(lambda match: _WORD_SYNONYMS[match[0]], keyword)]
    chars = ["".join(_CHAR_SYNONYMS.get(char, char) for char in text) for text in [keyword, *words]]
    for candidate in [*words, *chars]:
        if candidate != keyword and candidate not in seen:
            seen.add(candidate)
            out.append(candidate)
    return out


def _trims(keyword):
    """Progressively shorter prefixes, tried when nothing contains the whole keyword.

    A single character is only tried for a two-character keyword: for anything longer it
    matches far too many unrelated names to be a useful candidate.
    """
    size = len(keyword)
    sizes = {size - 1, 1 if size <= 2 else max(2, size - 2)}
    return [keyword[:size] for size in sorted((size for size in sizes if 0 < size < len(keyword)),
                                              reverse=True)]


def _label_filter(label):
    return "" if label is None else f":{label}"


def _exact(graph, keyword, label=None):
    rows = graph.read(_SEARCH_EXACT.format(label=_label_filter(label)), {"kw": keyword}, max_rows=16)
    found = [{"name": row["name"], "label": row["label"], "rank": 0} for row in rows
             if row.get("label") in LABELS and isinstance(row.get("name"), str)]
    return sorted(found, key=lambda item: (_LABEL_ORDER[item["label"]], item["name"]))


def _ranked(keyword, rows):
    # Only the combined query ranks rows; the contains-only query returns plain matches.
    found = [{"name": row["name"], "label": row["label"], "rank": row.get("rank", 2)} for row in rows
             if row.get("label") in LABELS and isinstance(row.get("name"), str)]
    return sorted(found, key=lambda item: (
        item["rank"], -_overlap(keyword, item["name"]), len(item["name"]),
        _LABEL_ORDER[item["label"]], item["name"]))


def search_nodes(graph, keyword, label=None, limit=10, *, exact_only=False):
    """Nodes whose names match a keyword, best first.

    Order of attempts: exact name, then the medical spelling of colloquial words, then
    names that start with or contain the keyword, then shorter prefixes of it.
    """
    keyword = str(keyword or "").strip()
    if not keyword or limit <= 0:
        return []
    if label is not None and label not in LABELS:
        return []
    found = _exact(graph, keyword, label)
    if not found and not exact_only:
        for variant in _variants(keyword):
            found = _exact(graph, variant, label)
            if found:
                break
        if not found:
            rows = graph.read(_SEARCH_COMBINED.format(label=_label_filter(label)), {"kw": keyword},
                              max_rows=_SEARCH_LIMIT)
            found = _ranked(keyword, rows)
            for trimmed in _trims(keyword):
                if found:
                    break
                rows = graph.read(_SEARCH_CONTAINS.format(label=_label_filter(label)), {"kw": trimmed},
                                  max_rows=_SEARCH_LIMIT)
                found = _ranked(trimmed, rows)
    return [{"name": item["name"], "label": item["label"]} for item in found[:limit]]


def neighborhood(graph, label, name, hits=(), per_type=10, types=None):
    """Relationship groups around one node, or None when the node does not exist.

    Each group: ``type``, ``label`` (relationship name), ``direction`` as seen from the node,
    ``target`` (neighbour label), ``total`` and the first ``per_type`` ``names`` with hits first.
    """
    if label not in LABELS:
        return None
    parameters = {"name": name, "hits": sorted(set(hits)), "per": per_type}
    clause = ""
    if types:
        clause = " WHERE type(r) IN $types"
        parameters["types"] = list(types)
    rows = graph.read(_NEIGHBOURHOOD.format(label=label, types=clause), parameters, max_rows=64)
    if not rows:
        return None
    return [{
        "type": row["type"], "label": REL_NAMES.get(row["type"], row["type"]),
        "direction": "out" if row["outgoing"] else "in", "target": row["label"],
        "total": row["total"], "names": list(row["names"]),
    } for row in rows]


def _key(label, name):
    return f"{label}:{name}"


def hub_graph(graph, label, name, hits=(), per_type=10, types=None, context=None, max_hits=None):
    """Nodes and edges to draw around one hub, or None when the hub does not exist.

    ``context`` caps the neighbours kept from a relationship group in which nothing was a
    hit (mere background). ``max_hits`` caps evidence nodes overall, trimming the richest
    groups first so that no single relationship crowds out the rest.
    """
    groups = neighborhood(graph, label, name, hits, per_type, types)
    if groups is None:
        return None
    hit_set, key = set(hits), _key(label, name)
    kept = [group["names"] if hit_set.intersection(group["names"]) else group["names"][:context]
            for group in groups]
    counts = [sum(neighbor in hit_set for neighbor in names) for names in kept]
    while max_hits is not None and sum(counts) > max_hits:
        richest = counts.index(max(counts))
        del kept[richest][max(index for index, neighbor in enumerate(kept[richest]) if neighbor in hit_set)]
        counts[richest] -= 1
    nodes = [{"id": key, "name": name, "label": label, "hub": True, "hit": name in hit_set}]
    edges, truncated, seen = [], [], {key}
    for group, names in zip(groups, kept):
        title = _TITLES.get((label, group["type"], group["direction"], group["target"]), group["label"])
        if group["total"] > len(names):
            truncated.append({"name": name, "type": group["type"], "direction": group["direction"],
                              "title": title, "total": group["total"]})
        for neighbor in names:
            target = _key(group["target"], neighbor)
            # One node per neighbour, but every relationship that reaches it is drawn.
            edges.append({"from": key, "to": target, "type": group["type"], "label": group["label"],
                          "direction": group["direction"], "title": title})
            if target in seen:
                continue
            seen.add(target)
            nodes.append({"id": target, "name": neighbor, "label": group["target"],
                          "hub": False, "hit": neighbor in hit_set})
    return {"hubs": [{"name": name, "label": label}], "nodes": nodes,
            "edges": edges, "truncated": truncated}


def node_card(graph, label, name, per_type=12):
    """Properties and grouped neighbours of one node, or None when it does not exist."""
    if label not in LABELS:
        return None
    rows = graph.read(_PROPERTIES.format(label=label), {"name": name}, max_rows=1)
    if not rows:
        return None
    raw = rows[0].get("props") if isinstance(rows[0].get("props"), dict) else {}
    properties = {}
    for key, title in PROPERTY_NAMES:
        value = raw.get(key)
        if isinstance(value, str) and value.strip():
            properties[title] = value
        elif isinstance(value, list) and value:
            properties[title] = [item for item in value if isinstance(item, str)]
    groups = neighborhood(graph, label, name, (), per_type) or []
    titled = [dict(group, label=_TITLES.get((label, group["type"], group["direction"], group["target"]),
                                           group["label"])) for group in groups]
    return {"label": label, "label_name": LABEL_NAMES[label], "name": name, "properties": properties,
            "facts": sum(group["total"] for group in groups), "groups": titled}


def _texts(value):
    if isinstance(value, str) and value.strip():
        yield value.strip()
    elif isinstance(value, (list, tuple)):
        for item in value:
            yield from _texts(item)


_NAMED_PARAMETER = re.compile(
    r'\(\s*[A-Za-z_][A-Za-z_0-9]*\s*:\s*([A-Za-z_][A-Za-z_0-9]*)\s*\{\s*name\s*:\s*\$([A-Za-z_][A-Za-z_0-9]*)\s*\}')


def _named_parameters(cypher):
    """Label by parameter name for patterns such as ``(s:Symptom {name: $symptom})``."""
    return {name: label for label, name in _NAMED_PARAMETER.findall(cypher if isinstance(cypher, str) else "")
            if label in LABELS}


def evidence_graph(graph, queries, max_hubs=3, per_type=24, context=3, max_hits=24):
    """The subgraph behind an answer: hubs are the entities its queries asked about.

    Hub names come from query parameters (or, for queries without parameters, from a
    disease named in the first row) and are resolved to exact nodes. Every name that a
    query returned is marked ``hit``; the view keeps at most ``max_hits`` of them (one
    relationship may supply all of them, so neighbours are fetched up to that cap) and only
    ``context`` background neighbours from each group that contributed no hit.
    """
    hubs, hit_names, nameable = [], set(), []

    def add_hub(text, label=None):
        # A name can be both a disease and a symptom (头痛). The label the query bound it
        # with decides which node is meant; without one a disease simply sorts first.
        # Deduping happens on the node found, so that one entity named in two query styles
        # (a map pattern and a WHERE clause) is still one hub.
        if len(hubs) >= max_hubs:
            return
        for item in _exact(graph, text, label if label in LABELS else None)[:1]:
            if (item["name"], item["label"]) not in {(hub["name"], hub["label"]) for hub in hubs}:
                hubs.append({"name": item["name"], "label": item["label"]})

    lookups = 0
    for query in queries if isinstance(queries, list) else []:
        if not isinstance(query, dict):
            continue
        parameters = query.get("parameters") if isinstance(query.get("parameters"), dict) else {}
        result = query.get("result") if isinstance(query.get("result"), dict) else {}
        rows = result.get("rows") if isinstance(result.get("rows"), list) else []
        bound = _named_parameters(query.get("cypher"))
        texts = [(name, text) for name, value in parameters.items() for text in _texts(value)]
        hit_names.update(text for _, text in texts)
        if not rows:
            continue
        if len(hit_names) < 500:
            hit_names.update(text for row in rows if isinstance(row, dict)
                             for value in row.values() for text in _texts(value))
        for name, text in texts[:max(0, _HUB_LOOKUPS - lookups)]:
            lookups += 1
            add_hub(text, bound.get(name))
        nameable.append(rows)
    for rows in nameable:
        if hubs:
            break
        for row in rows:
            if isinstance(row, dict):
                for column in ("disease", "name"):
                    for text in _texts(row.get(column)):
                        add_hub(text)
            if hubs:
                break

    data = {"hubs": hubs, "nodes": [], "edges": [], "truncated": []}
    if not hubs:
        return data
    nodes, edges, truncated, relationships = {}, [], [], set()
    for hub in hubs:
        part = hub_graph(graph, hub["label"], hub["name"], hits=hit_names, per_type=per_type,
                         context=context, max_hits=max_hits)
        if not part:
            continue
        for node in part["nodes"]:
            if node["hub"]:
                nodes[node["id"]] = node
            else:
                nodes.setdefault(node["id"], node)
        for edge in part["edges"]:
            # The same relationship can be reached from both ends; draw it once.
            ends = (edge["from"], edge["to"]) if edge["direction"] == "out" else (edge["to"], edge["from"])
            if ends + (edge["type"],) not in relationships:
                relationships.add(ends + (edge["type"],))
                edges.append(edge)
        truncated.extend(part["truncated"])
    for start in hubs:
        for end in hubs:
            if start is end or start["name"] == end["name"]:
                continue
            rows = graph.read(
                _HUB_LINK.format(a=start["label"], b=end["label"]), {"a": start["name"], "b": end["name"]},
                max_rows=4)
            for row in rows:
                relationship = (_key(start["label"], start["name"]), _key(end["label"], end["name"]), row["type"])
                if relationship not in relationships:
                    relationships.add(relationship)
                    edges.append({"from": relationship[0], "to": relationship[1], "type": row["type"],
                                  "label": REL_NAMES.get(row["type"], row["type"]),
                                  "title": REL_NAMES.get(row["type"], row["type"]), "direction": "out"})
    data.update(nodes=list(nodes.values()), edges=edges, truncated=truncated)
    return data


def build_quiz(graph, rng):
    """A "guess the disease" round built from real graph facts; the answer is never in the payload.

    Four clues are symptoms of one disease that do not mention its name; the three wrong
    options are diseases that share symptoms with it, so a wrong pick can be explained.
    """
    rows = graph.read(_QUIZ_POOL, {}, max_rows=400)
    by_disease = {}
    for row in rows:
        by_disease.setdefault(row["disease"], []).append(row)
    for disease, items in by_disease.items():
        counts = {}
        for item in items:
            counts[item["symptom"]] = min(item["diseases"], counts.get(item["symptom"], item["diseases"]))
        usable = sorted((count, symptom) for symptom, count in counts.items()
                        if disease not in symptom and 1 <= len(symptom) <= _CLUE_CHARS)
        if len(usable) < _CLUES:
            continue
        middle = len(usable) // 2
        picked = rng.sample(usable[:middle], min(2, middle))
        picked += rng.sample(usable[middle:], _CLUES - len(picked))
        clues = [symptom for _, symptom in picked]
        rng.shuffle(clues)
        similar = graph.read(_SIMILAR, {"name": disease}, max_rows=8)
        shared = {row["name"]: list(row["shared"]) for row in similar if row["name"] != disease}
        names = list(shared)
        rng.shuffle(names)
        for other in by_disease:
            if len(names) >= _OPTIONS - 1:
                break
            if other != disease and other not in names:
                names.append(other)
        if len(names) < _OPTIONS - 1:
            continue
        options = [disease, *names[:_OPTIONS - 1]]
        rng.shuffle(options)
        return {"id": uuid.uuid4().hex[:12], "disease": disease, "clues": clues, "options": options,
                "shared": {name: shared.get(name, []) for name in options if name != disease},
                "symptom_count": len(counts)}
    raise GraphQueryError("暂时无法出题，请稍后重试。")


def check_quiz(quiz, answer):
    """Grade a pick and explain it: which symptoms it shares with the right answer."""
    return {"correct": answer == quiz["disease"], "answer": quiz["disease"], "picked": answer,
            "shared": quiz["shared"].get(answer, []), "clues": quiz["clues"]}


def graph_stats(graph):
    labels = {row["label"]: row["n"] for row in graph.read(_LABEL_COUNTS, {}, max_rows=32)
              if row.get("label") in LABELS}
    rows = graph.read(_RELATIONSHIP_COUNT, {}, max_rows=1)
    return {"nodes": sum(labels.values()), "relationships": rows[0]["n"] if rows else 0, "labels": labels}


def top_diseases(graph, limit=10):
    """Diseases with the most relationships, i.e. the richest records in the graph."""
    if limit <= 0:
        return []
    return [{"name": row["name"], "facts": row["facts"]}
            for row in graph.read(_TOP_DISEASES, {"limit": limit}, max_rows=limit)]


def _dedupe(items, limit=None):
    seen, out = set(), []
    for item in items:
        text = str(item or "").strip()
        if text and text not in seen:
            seen.add(text)
            out.append(text)
            if limit is not None and len(out) >= limit:
                break
    return out


def _group_names(card, rel_type, direction="out"):
    for group in card.get("groups", ()):
        if group.get("type") == rel_type and group.get("direction") == direction:
            return list(group.get("names", ()))
    return []


def _excerpt(text, limit=180):
    flat = " ".join(str(text or "").split())
    return f"{flat[:limit]}…" if len(flat) > limit else flat


def reverse_infer(graph, symptom_terms=(), disease_terms=(), limit=4):
    """Infer candidate diseases in reverse from historical symptom clues and gather graph-backed
    medical-visit and lifestyle guidance."""
    symptoms = []
    seen_symptoms = set()
    for term in _dedupe(symptom_terms, limit=24):
        for match in search_nodes(graph, term, "Symptom", limit=2):
            if match["name"] not in seen_symptoms:
                seen_symptoms.add(match["name"])
                symptoms.append(match["name"])
                break

    mentioned_diseases = []
    seen_diseases = set()
    for term in _dedupe(disease_terms, limit=12):
        for match in search_nodes(graph, term, "Disease", limit=1):
            if match["name"] not in seen_diseases:
                seen_diseases.add(match["name"])
                mentioned_diseases.append(match["name"])
                break

    raw_candidates = []
    if symptoms and limit > 0:
        rows = graph.read(_REVERSE_INFER, {"symptoms": symptoms, "limit": limit}, max_rows=limit)
        for row in rows:
            if isinstance(row.get("name"), str):
                raw_candidates.append({
                    "name": row["name"],
                    "matched": [s for s in row.get("matched", ()) if isinstance(s, str)],
                    "hits": int(row.get("hits") or 0),
                    "total_symptoms": int(row.get("total_symptoms") or 0),
                })

    existing = {item["name"] for item in raw_candidates}
    for name in mentioned_diseases:
        if len(raw_candidates) >= limit:
            break
        if name not in existing:
            existing.add(name)
            raw_candidates.append({"name": name, "matched": [], "hits": 0, "total_symptoms": 0})

    candidates = []
    departments, checks, complications, cure_ways = [], [], [], []
    do_eat, no_eat, recipes, prevents = [], [], [], []
    for item in raw_candidates[:max(1, min(limit, 4))]:
        card = node_card(graph, "Disease", item["name"], per_type=8)
        if card is None:
            continue
        props = card.get("properties", {})
        depts = _group_names(card, "belongs_to", "out")
        prop_depts = props.get("就诊科室")
        if isinstance(prop_depts, list):
            depts = _dedupe([*depts, *prop_depts])
        elif isinstance(prop_depts, str):
            depts = _dedupe([*depts, prop_depts])
        item_checks = _group_names(card, "need_check", "out")
        item_comp = _group_names(card, "acompany_with", "out")
        item_do = _group_names(card, "do_eat", "out")
        item_no = _group_names(card, "no_eat", "out")
        item_rec = _group_names(card, "recommand_eat", "out")
        all_sym = _group_names(card, "has_symptom", "out")
        matched = item["matched"] or [s for s in symptoms if s in set(all_sym)]

        ways = props.get("治疗方式", [])
        if isinstance(ways, str):
            ways = [ways]
        prevent = _excerpt(props.get("预防", ""))

        candidates.append({
            "name": item["name"],
            "matched": matched,
            "hits": len(matched),
            "total_symptoms": item["total_symptoms"] or len(all_sym),
            "departments": depts[:4],
            "checks": item_checks[:6],
            "do_eat": item_do[:6],
            "no_eat": item_no[:6],
            "recipes": item_rec[:4],
            "complications": item_comp[:5],
            "cure_way": ways[:4] if isinstance(ways, list) else [],
            "prevent": prevent,
            "mentioned": item["name"] in seen_diseases,
        })
        departments.extend(depts)
        checks.extend(item_checks)
        complications.extend(item_comp)
        if isinstance(ways, list):
            cure_ways.extend(ways)
        do_eat.extend(item_do)
        no_eat.extend(item_no)
        recipes.extend(item_rec)
        if prevent:
            prevents.append({"disease": item["name"], "text": prevent})

    hubs, nodes, edges, truncated, seen_rels = [], {}, [], [], set()
    highlight = set(symptoms)
    for cand in candidates[:3]:
        highlight.update(cand["departments"][:2])
        highlight.update(cand["checks"][:3])
        highlight.update(cand["do_eat"][:2])
        highlight.update(cand["no_eat"][:2])
        part = hub_graph(graph, "Disease", cand["name"], hits=highlight,
                         per_type=10, context=1, max_hits=12)
        if not part:
            continue
        hubs.extend(part["hubs"])
        for node in part["nodes"]:
            if node["hub"]:
                nodes[node["id"]] = node
            else:
                nodes.setdefault(node["id"], node)
        for edge in part["edges"]:
            ends = (edge["from"], edge["to"]) if edge["direction"] == "out" else (edge["to"], edge["from"])
            if ends + (edge["type"],) not in seen_rels:
                seen_rels.add(ends + (edge["type"],))
                edges.append(edge)
        truncated.extend(part["truncated"])

    return {
        "symptoms": symptoms,
        "mentioned_diseases": mentioned_diseases,
        "candidates": candidates,
        "visit": {
            "departments": _dedupe(departments, 6),
            "checks": _dedupe(checks, 10),
            "complications": _dedupe(complications, 8),
            "cure_ways": _dedupe(cure_ways, 6),
        },
        "lifestyle": {
            "do_eat": _dedupe(do_eat, 10),
            "no_eat": _dedupe(no_eat, 10),
            "recipes": _dedupe(recipes, 8),
            "prevents": prevents[:3],
        },
        "graph": {"hubs": hubs, "nodes": list(nodes.values()), "edges": edges, "truncated": truncated},
    }
