import random
import unittest

import graph_explore
from graph_explore import (
    build_quiz, check_quiz, evidence_graph, graph_stats, hub_graph, neighborhood, node_card,
    reverse_infer, search_nodes, top_diseases,
)
from support import FakeGraph, NEIGHBOURS, POOL, SIMILAR, group, neighbour_table, search_table

VOCAB = [("腰背痛", "Symptom"), ("腰痛", "Symptom"), ("腰肌劳损", "Disease"), ("下腰部疼痛", "Symptom"),
         ("产后腰痛", "Symptom"), ("腰肌痉挛", "Symptom"), ("腰冷", "Symptom"), ("腰酸", "Symptom"),
         ("感冒", "Disease"), ("发烧", "Symptom"), ("发热", "Symptom"), ("腹泻", "Symptom")]


class SearchTest(unittest.TestCase):
    def test_search_returns_exact_then_combined_then_trimmed_matches(self):
        graph = FakeGraph(search_table(*VOCAB))
        self.assertEqual(search_nodes(graph, "腰痛"), [{"name": "腰痛", "label": "Symptom"}])
        self.assertEqual([parameters["kw"] for _, parameters in graph.calls], ["腰痛"])

        graph = FakeGraph(search_table(*VOCAB))
        self.assertEqual([item["name"] for item in search_nodes(graph, "腰肌")], ["腰肌劳损", "腰肌痉挛"])

        graph = FakeGraph(search_table(*VOCAB))
        self.assertEqual(search_nodes(graph, "腰酸背"), [{"name": "腰酸", "label": "Symptom"}])
        self.assertEqual([parameters["kw"] for _, parameters in graph.calls][-1], "腰酸")

    def test_search_never_trims_a_long_keyword_down_to_one_character(self):
        # Only "不" would match here; a single character is too weak to be a useful candidate.
        self.assertEqual(search_nodes(FakeGraph(search_table(("不排卵", "Symptom"))), "不存在的词XYZ"), [])

    def test_search_trims_a_three_character_keyword_to_two_characters_but_never_to_one(self):
        # "不咳" matches nothing and "不" alone would return an unrelated name.
        self.assertEqual(search_nodes(FakeGraph(search_table(("不排卵", "Symptom"))), "不咳嗽"), [])
        # Two characters are still tried when something contains them.
        self.assertEqual(search_nodes(FakeGraph(search_table(("腰背痛", "Symptom"))), "腰背酸"),
                         [{"name": "腰背痛", "label": "Symptom"}])

    def test_search_applies_colloquial_synonyms_before_fuzzy_matching(self):
        for keyword, expected in (("腰疼", "腰痛"), ("拉肚子", "腹泻")):
            with self.subTest(keyword=keyword):
                graph = FakeGraph(search_table(*VOCAB))
                self.assertEqual(search_nodes(graph, keyword), [{"name": expected, "label": "Symptom"}])
                # Only exact lookups ran: the canonical name was found without any fuzzy match.
                for cypher, _ in graph.calls:
                    self.assertNotIn("CONTAINS", cypher)

    def test_search_ranks_shorter_names_first_and_skips_unusable_keywords(self):
        self.assertEqual(search_nodes(FakeGraph(search_table(*VOCAB)), "   "), [])
        graph = FakeGraph(search_table(*VOCAB))
        self.assertEqual(search_nodes(graph, "腰", label="Nope"), [])
        self.assertEqual(graph.calls, [])

        graph = FakeGraph(search_table(*VOCAB))
        self.assertEqual([item["name"] for item in search_nodes(graph, "腰", limit=3)], ["腰冷", "腰痛", "腰酸"])
        self.assertEqual([item["name"] for item in search_nodes(graph, "腰", label="Disease")], ["腰肌劳损"])
        self.assertIn("MATCH (n:Disease)", graph.calls[-1][0])

        same_name = [("同", "Food"), ("同", "Symptom"), ("同", "Disease")]
        self.assertEqual([item["label"] for item in search_nodes(FakeGraph(search_table(*same_name)), "同")],
                         ["Disease", "Symptom", "Food"])

    def test_exact_only_search_never_falls_back_to_fuzzy_matches(self):
        self.assertEqual(search_nodes(FakeGraph(search_table(*VOCAB)), "腰肌", exact_only=True), [])
        self.assertEqual(search_nodes(FakeGraph(search_table(*VOCAB)), "腰肌劳损", exact_only=True),
                         [{"name": "腰肌劳损", "label": "Disease"}])


class NeighbourhoodTest(unittest.TestCase):
    GROUPS = [group("has_symptom", "Symptom", ["乳房肿块", "发热", "剧痛"]),
              group("need_check", "Check", ["B超", "CT"])]

    def test_neighborhood_sorts_hit_names_first_and_reports_totals(self):
        graph = FakeGraph((NEIGHBOURS, self.GROUPS))
        self.assertEqual(neighborhood(graph, "Disease", "乳腺癌", hits=("发热",)), [
            {"type": "has_symptom", "label": "症状", "direction": "out", "target": "Symptom", "total": 3,
             "names": ["乳房肿块", "发热", "剧痛"]},
            {"type": "need_check", "label": "诊断检查", "direction": "out", "target": "Check", "total": 2,
             "names": ["B超", "CT"]},
        ])
        cypher, parameters = graph.calls[0]
        self.assertIn("MATCH (h:Disease {name: $name})-[r]-(n)", cypher)
        self.assertEqual(parameters, {"name": "乳腺癌", "hits": ["发热"], "per": 10})

        graph = FakeGraph((NEIGHBOURS, self.GROUPS))
        neighborhood(graph, "Disease", "乳腺癌", types=("has_symptom",))
        cypher, parameters = graph.calls[0]
        self.assertEqual(parameters["types"], ["has_symptom"])
        # The type filter belongs to MATCH; after WITH it is a deprecated projection reference.
        self.assertLess(cypher.index("WHERE type(r) IN $types"), cypher.index("WITH type(r) AS type"))

    def test_neighborhood_caps_large_groups_and_reports_totals(self):
        big = [{"type": "need_check", "outgoing": 1, "label": "Check", "total": 150,
                "names": [f"检查{i}" for i in range(10)]}]
        graph = FakeGraph((NEIGHBOURS, big), (r"properties\(n\)", [{"props": {"name": "发热"}}]))
        data = hub_graph(graph, "Symptom", "发热")
        self.assertEqual(len(data["nodes"]), 11)
        # What was left out is named per relationship and direction, so the view can say so per group.
        self.assertEqual(data["truncated"], [{"name": "发热", "type": "need_check", "direction": "out",
                                              "title": "诊断检查", "total": 150}])
        self.assertEqual(node_card(graph, "Symptom", "发热")["facts"], 150)

    def test_hub_graph_can_be_limited_to_some_relationships(self):
        # The quiz reveal draws a disease with its symptoms and nothing else.
        groups = {"感冒": [group("has_symptom", "Symptom", ["鼻塞", "流鼻涕"]),
                        group("common_drug", "Drug", ["感冒灵"])]}
        graph = FakeGraph(neighbour_table(groups))
        data = hub_graph(graph, "Disease", "感冒", types=("has_symptom",))
        self.assertEqual([(edge["label"], edge["to"]) for edge in data["edges"]],
                         [("症状", "Symptom:鼻塞"), ("症状", "Symptom:流鼻涕")])
        self.assertEqual(len(hub_graph(graph, "Disease", "感冒")["edges"]), 3)

    def test_a_neighbour_reached_by_two_relationships_keeps_both_edges(self):
        # 乳腺病 lists 乳腺癌 as its complication and the other way round: two relationships.
        groups = {"乳腺癌": [group("acompany_with", "Disease", ["乳腺病"], direction="in", total=20),
                            group("acompany_with", "Disease", ["乳腺病"], direction="out")]}
        data = hub_graph(FakeGraph(neighbour_table(groups)), "Disease", "乳腺癌")
        self.assertEqual([(edge["direction"], edge["title"], edge["to"]) for edge in data["edges"]],
                         [("in", "可能并发本病的疾病", "Disease:乳腺病"),
                          ("out", "并发症", "Disease:乳腺病")])
        self.assertEqual([node["name"] for node in data["nodes"]], ["乳腺癌", "乳腺病"])

    def test_missing_nodes_are_none_everywhere(self):
        graph = FakeGraph()
        self.assertIsNone(neighborhood(graph, "Disease", "不存在"))
        self.assertIsNone(hub_graph(graph, "Disease", "不存在"))
        self.assertIsNone(node_card(graph, "Disease", "不存在"))

    def test_node_card_groups_neighbours_with_chinese_titles(self):
        props = {"name": "乳腺癌", "desc": "乳腺恶性肿瘤。", "cause": "病因不明。", "prevent": "定期筛查。",
                 "easy_get": "", "cure_department": ["肿瘤科", "肿瘤内科"], "cure_way": ["手术治疗"],
                 "cure_lasttime": "长期", "cured_prob": "约60%"}
        graph = FakeGraph((r"properties\(n\)", [{"props": props}]), (NEIGHBOURS, self.GROUPS))
        card = node_card(graph, "Disease", "乳腺癌")
        self.assertEqual((card["label"], card["label_name"], card["name"]), ("Disease", "疾病", "乳腺癌"))
        self.assertEqual(card["properties"], {
            "名称": "乳腺癌", "简介": "乳腺恶性肿瘤。", "病因": "病因不明。", "预防": "定期筛查。",
            "就诊科室": ["肿瘤科", "肿瘤内科"], "治疗方式": ["手术治疗"], "治疗周期": "长期", "治愈率": "约60%"})
        self.assertEqual(card["facts"], 5)
        self.assertEqual([item["label"] for item in card["groups"]], ["症状", "诊断检查"])

        symptom = [group("has_symptom", "Disease", ["感冒", "流感"], direction="in")]
        graph = FakeGraph((r"properties\(n\)", [{"props": {"name": "发热"}}]), (NEIGHBOURS, symptom))
        groups = node_card(graph, "Symptom", "发热")["groups"]
        self.assertEqual([(item["label"], item["direction"]) for item in groups], [("有此症状的疾病", "in")])


class EvidenceGraphTest(unittest.TestCase):
    def graph(self, vocabulary=(), links=None):
        neighbours = {
            "乳腺癌": [group("has_symptom", "Symptom", ["乳房肿块", "发热", "剧痛"]),
                      group("need_check", "Check", ["B超"])],
            "发热": [group("has_symptom", "Disease", ["感冒", "流感"], direction="in")],
        }
        return FakeGraph(search_table(*vocabulary), neighbour_table(neighbours),
                         (r"-\[r\]->\(b:", lambda c, p: links.get((p["a"], p["b"]), []) if links else []))

    def test_evidence_graph_uses_query_parameters_as_hubs_and_marks_row_values_as_hits(self):
        queries = [
            {"cypher": "…", "parameters": {"disease": "乳腺癌", "names": ["发热", "不存在"], "limit": 5},
             "result": {"rows": [{"symptom": "乳房肿块"}, {"symptom": "发热"}], "truncated": False}},
            {"cypher": "…", "parameters": {"x": "不存在"}, "result": {"rows": [], "truncated": False}},
        ]
        data = evidence_graph(self.graph((("乳腺癌", "Disease"), ("发热", "Symptom"))), queries)
        self.assertEqual(data["hubs"], [{"name": "乳腺癌", "label": "Disease"}, {"name": "发热", "label": "Symptom"}])
        self.assertEqual([(node["name"], node["hub"], node["hit"]) for node in data["nodes"]], [
            ("乳腺癌", True, True), ("乳房肿块", False, True), ("发热", True, True), ("剧痛", False, False),
            ("B超", False, False), ("感冒", False, False), ("流感", False, False)])
        self.assertEqual([(edge["from"], edge["to"], edge["label"], edge["direction"]) for edge in data["edges"]], [
            ("Disease:乳腺癌", "Symptom:乳房肿块", "症状", "out"),
            ("Disease:乳腺癌", "Symptom:发热", "症状", "out"),
            ("Disease:乳腺癌", "Symptom:剧痛", "症状", "out"),
            ("Disease:乳腺癌", "Check:B超", "诊断检查", "out"),
            ("Symptom:发热", "Disease:感冒", "症状", "in"),
            ("Symptom:发热", "Disease:流感", "症状", "in")])
        self.assertEqual(data["truncated"], [])
        # Each edge carries a title that reads as a phrase about its hub, not just the
        # relationship's own name: the same relationship reads differently from either end.
        self.assertEqual([edge["title"] for edge in data["edges"]],
                         ["症状", "症状", "症状", "诊断检查", "有此症状的疾病", "有此症状的疾病"])

    def test_evidence_graph_keeps_few_context_neighbours_and_lets_no_group_crowd_out_the_rest(self):
        neighbours = {
            "乳腺癌": [group("has_symptom", "Symptom", [f"症状{i}" for i in range(10)]),
                      group("need_check", "Check", [f"检查{i}" for i in range(10)]),
                      group("do_eat", "Food", [f"食物{i}" for i in range(10)])],
        }
        graph = FakeGraph(search_table(("乳腺癌", "Disease")),
                          neighbour_table(neighbours))
        rows = [{"name": f"{kind}{i}"} for kind in ("症状", "检查") for i in range(10)]
        queries = [{"parameters": {"disease": "乳腺癌"}, "result": {"rows": rows}}]
        data = evidence_graph(graph, queries)
        kinds = lambda hit: sorted(node["label"] for node in data["nodes"] if node["hit"] == hit and not node["hub"])
        # Everything the answer used is kept; the food group was not evidence, so it is background only.
        self.assertEqual(kinds(True), ["Check"] * 10 + ["Symptom"] * 10)
        self.assertEqual(kinds(False), ["Food"] * 3)
        self.assertEqual(len(data["edges"]), 23)
        self.assertEqual(data["truncated"], [{"name": "乳腺癌", "type": "do_eat", "direction": "out",
                                              "title": "宜吃", "total": 10}])

        rows = [{"name": f"{kind}{i}"} for kind in ("症状", "检查", "食物") for i in range(10)]
        data = evidence_graph(graph, [{"parameters": {"disease": "乳腺癌"}, "result": {"rows": rows}}])
        # Thirty evidence nodes would not fit; the richest groups give way first, evenly.
        self.assertEqual(kinds(True), ["Check"] * 8 + ["Food"] * 8 + ["Symptom"] * 8)
        self.assertEqual(sorted((item["type"], item["total"]) for item in data["truncated"]),
                         [("do_eat", 10), ("has_symptom", 10), ("need_check", 10)])

    def test_evidence_graph_shows_every_node_that_one_relationship_returned(self):
        neighbours = {"腰痛": [group("has_symptom", "Disease", [f"疾病{i}" for i in range(14)])]}
        graph = FakeGraph(search_table(("腰痛", "Symptom")),
                          neighbour_table(neighbours))
        rows = [{"disease": f"疾病{i}"} for i in range(14)]
        data = evidence_graph(graph, [{"parameters": {"symptom": "腰痛"}, "result": {"rows": rows}}])
        self.assertEqual([node["name"] for node in data["nodes"] if node["hit"]],
                         ["腰痛"] + [f"疾病{i}" for i in range(14)])
        self.assertEqual(data["truncated"], [])

    def test_hub_takes_the_label_the_query_gave_its_name(self):
        # 头痛 is both a disease and a symptom; this query asked for the symptom.
        graph = self.graph((("头痛", "Disease"), ("头痛", "Symptom")))
        cypher = ("MATCH (d:Disease)-[:has_symptom]->(s:Symptom {name: $symptom}) "
                  "MATCH (d)-[:need_check]->(c:Check) RETURN d.name AS disease, c.name AS check")
        queries = [{"cypher": cypher, "parameters": {"symptom": "头痛"}, "result": {"rows": [{"disease": "偏头痛"}]}}]
        data = evidence_graph(graph, queries)
        self.assertEqual(data["hubs"], [{"name": "头痛", "label": "Symptom"}])

        # Without such a pattern the lookup stays by name, and a disease sorts before a symptom.
        plain = [{"cypher": "MATCH (d:Disease) WHERE d.name STARTS WITH $prefix RETURN d.name AS disease",
                  "parameters": {"prefix": "头痛"}, "result": {"rows": [{"disease": "偏头痛"}]}}]
        self.assertEqual(evidence_graph(self.graph((("头痛", "Disease"), ("头痛", "Symptom"))), plain)["hubs"],
                         [{"name": "头痛", "label": "Disease"}])

    def test_one_entity_named_in_two_query_styles_is_one_hub(self):
        # A map pattern and a WHERE clause can both bind the same name; the first version
        # looked the name up twice and drew two hubs, doubling every "not expanded" count.
        neighbours = {"乳腺癌": [group("has_symptom", "Symptom", [f"症状{i}" for i in range(10)], total=30)]}
        graph = FakeGraph(search_table(("乳腺癌", "Disease")), neighbour_table(neighbours))
        rows = {"rows": [{"disease": "乳腺癌"}], "truncated": False}
        queries = [
            {"cypher": "MATCH (d:Disease {name: $disease}) RETURN d.name AS disease",
             "parameters": {"disease": "乳腺癌"}, "result": rows},
            {"cypher": "MATCH (d:Disease) WHERE d.name = $disease RETURN d.name AS disease",
             "parameters": {"disease": "乳腺癌"}, "result": rows},
        ]
        data = evidence_graph(graph, queries)
        self.assertEqual(data["hubs"], [{"name": "乳腺癌", "label": "Disease"}])
        self.assertEqual(data["truncated"], [{"name": "乳腺癌", "type": "has_symptom", "direction": "out",
                                              "title": "症状", "total": 30}])
        self.assertEqual(len({node["id"] for node in data["nodes"]}), len(data["nodes"]))

    def test_evidence_graph_links_hubs_that_are_directly_connected(self):
        vocabulary = (("糖尿病", "Disease"), ("高血压", "Disease"))
        graph = self.graph(vocabulary, links={("糖尿病", "高血压"): [{"type": "acompany_with"}]})
        queries = [{"parameters": {"a": "糖尿病", "b": "高血压"}, "result": {"rows": [{"c": "中风"}]}}]
        data = evidence_graph(graph, queries)
        self.assertIn({"from": "Disease:糖尿病", "to": "Disease:高血压", "type": "acompany_with",
                       "label": "并发症", "direction": "out", "title": "并发症"}, data["edges"])

    def test_evidence_graph_is_empty_when_no_parameter_resolves(self):
        queries = [{"parameters": {"x": "不存在"}, "result": {"rows": [{"total": 3}]}}]
        self.assertEqual(evidence_graph(self.graph(), queries),
                         {"hubs": [], "nodes": [], "edges": [], "truncated": []})

    def test_evidence_graph_falls_back_to_a_disease_named_in_the_first_row(self):
        queries = [{"parameters": {}, "result": {"rows": [{"disease": "乳腺癌", "c": 9}]}}]
        data = evidence_graph(self.graph((("乳腺癌", "Disease"),)), queries)
        self.assertEqual(data["hubs"], [{"name": "乳腺癌", "label": "Disease"}])


class QuizAndStatsTest(unittest.TestCase):
    def test_quiz_hides_the_answer_and_check_explains_a_distractor(self):
        graph = FakeGraph((r"rand\(\)", POOL), (r"<-\[:has_symptom\]-\(o:Disease\)", SIMILAR))
        quiz = build_quiz(graph, random.Random(7))
        self.assertEqual(quiz["disease"], "甲病")
        self.assertEqual(len(quiz["clues"]), 4)
        self.assertTrue(set(quiz["clues"]) <= {"s1", "s2", "s3", "s4", "s5"}, quiz["clues"])
        self.assertEqual(sorted(quiz["options"]), sorted(["甲病", *quiz["shared"]]))
        self.assertEqual(len(set(quiz["options"])), 4)
        self.assertEqual(len(quiz["shared"]), 3)
        self.assertNotIn("answer", quiz)

        picked = next(name for name in quiz["options"] if name != "甲病")
        self.assertEqual(check_quiz(quiz, picked), {"correct": False, "answer": "甲病", "picked": picked,
                                                    "shared": quiz["shared"][picked], "clues": quiz["clues"]})
        self.assertTrue(check_quiz(quiz, "甲病")["correct"])
        again = build_quiz(graph, random.Random(7))
        self.assertNotEqual(again["id"], quiz["id"])
        self.assertEqual({key: value for key, value in again.items() if key != "id"},
                         {key: value for key, value in quiz.items() if key != "id"})

    def test_quiz_uses_symptoms_that_do_not_give_away_the_disease_name(self):
        graph = FakeGraph((r"rand\(\)", POOL), (r"<-\[:has_symptom\]-\(o:Disease\)", SIMILAR))
        for seed in range(20):
            quiz = build_quiz(graph, random.Random(seed))
            for clue in quiz["clues"]:
                self.assertNotIn(quiz["disease"], clue)

    def test_top_diseases_and_stats_use_real_counts(self):
        graph = FakeGraph(
            (r"labels\(n\)\[0\] AS label, count\(\*\)", [{"label": "Disease", "n": 8807}, {"label": "Symptom", "n": 5998}]),
            (r"MATCH \(\)-\[r\]->\(\) RETURN count", [{"n": 291112}]),
            (r"ORDER BY facts DESC", lambda c, p: [{"name": "休克", "facts": 266}, {"name": "贫血", "facts": 258}][:p["limit"]]))
        self.assertEqual(graph_stats(graph), {"nodes": 14805, "relationships": 291112,
                                              "labels": {"Disease": 8807, "Symptom": 5998}})
        self.assertEqual(top_diseases(graph, limit=2), [{"name": "休克", "facts": 266}, {"name": "贫血", "facts": 258}])
        self.assertEqual(graph.calls[-1][1], {"limit": 2})


class PublicVocabularyTest(unittest.TestCase):
    def test_public_names_cover_every_label_and_relationship(self):
        self.assertEqual(graph_explore.LABEL_NAMES["Disease"], "疾病")
        self.assertEqual(graph_explore.REL_NAMES["need_check"], "诊断检查")


class ReverseInferTest(unittest.TestCase):
    def test_reverse_infer_ranks_candidates_and_aggregates_visit_and_lifestyle_guidance(self):
        vocab = (("口渴", "Symptom"), ("多尿", "Symptom"), ("发热", "Symptom"), ("糖尿病", "Disease"), ("感冒", "Disease"))
        inferred_rows = [
            {"name": "糖尿病", "matched": ["口渴", "多尿"], "hits": 2, "total_symptoms": 6},
            {"name": "感冒", "matched": ["发热"], "hits": 1, "total_symptoms": 5},
        ]
        props_by_name = {
            "糖尿病": {"name": "糖尿病", "cure_department": ["内分泌科"], "cure_way": ["药物治疗", "饮食控制"],
                    "prevent": "控制总热量摄入，规律运动。"},
            "感冒": {"name": "感冒", "cure_department": ["呼吸内科"], "cure_way": ["对症治疗"], "prevent": "注意保暖。"},
        }
        neighbours = {
            "糖尿病": [
                group("has_symptom", "Symptom", ["口渴", "多尿", "消瘦"]),
                group("belongs_to", "Department", ["内分泌科"]),
                group("need_check", "Check", ["空腹血糖", "糖化血红蛋白"]),
                group("acompany_with", "Disease", ["糖尿病肾病"]),
                group("do_eat", "Food", ["苦瓜", "燕麦"]),
                group("no_eat", "Food", ["白糖", "蜂蜜"]),
                group("recommand_eat", "Food", ["苦瓜炒蛋"]),
            ],
            "感冒": [
                group("has_symptom", "Symptom", ["发热", "鼻塞"]),
                group("need_check", "Check", ["血常规"]),
            ],
        }
        graph = FakeGraph(
            search_table(*vocab),
            (r"WHERE s\.name IN \$symptoms", inferred_rows),
            (r"properties\(n\)", lambda cypher, params: [{"props": props_by_name[params["name"]]}]
             if params["name"] in props_by_name else []),
            neighbour_table(neighbours),
        )

        report = reverse_infer(graph, symptom_terms=["口渴", "多尿", "发烧"], limit=4)
        self.assertEqual(report["symptoms"], ["口渴", "多尿", "发热"])
        self.assertEqual([item["name"] for item in report["candidates"]], ["糖尿病", "感冒"])
        self.assertEqual(report["candidates"][0]["hits"], 2)
        self.assertEqual(report["visit"]["departments"], ["内分泌科", "呼吸内科"])
        self.assertEqual(report["visit"]["checks"], ["空腹血糖", "糖化血红蛋白", "血常规"])
        self.assertEqual(report["visit"]["complications"], ["糖尿病肾病"])
        self.assertEqual(report["lifestyle"]["do_eat"], ["苦瓜", "燕麦"])
        self.assertEqual(report["lifestyle"]["no_eat"], ["白糖", "蜂蜜"])
        self.assertEqual(report["lifestyle"]["recipes"], ["苦瓜炒蛋"])
        self.assertEqual(report["lifestyle"]["prevents"][0],
                         {"disease": "糖尿病", "text": "控制总热量摄入，规律运动。"})
        self.assertEqual([hub["name"] for hub in report["graph"]["hubs"]], ["糖尿病", "感冒"])

    def test_reverse_infer_falls_back_to_mentioned_diseases_when_no_symptoms_match(self):
        graph = FakeGraph(
            search_table(("糖尿病", "Disease")),
            (r"properties\(n\)", [{"props": {"name": "糖尿病", "cure_department": ["内分泌科"]}}]),
            neighbour_table({"糖尿病": [group("do_eat", "Food", ["苦瓜"])]}),
        )
        report = reverse_infer(graph, symptom_terms=[], disease_terms=["糖尿病"])
        self.assertEqual(report["mentioned_diseases"], ["糖尿病"])
        self.assertEqual(len(report["candidates"]), 1)
        self.assertTrue(report["candidates"][0]["mentioned"])
        self.assertEqual(report["visit"]["departments"], ["内分泌科"])
        self.assertEqual(report["lifestyle"]["do_eat"], ["苦瓜"])
