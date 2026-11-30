import os
import unittest
from contextlib import nullcontext
from unittest.mock import patch

from neo4j.exceptions import DriverError, Neo4jError

from cypher_graph import CypherGraph, GraphQueryError


class FakeDriver:
    def __init__(self, access, rows, error=None):
        self.access = access
        self.rows = rows
        self.error = error  # raised by graph queries when set; the system status query still answers
        self.graph_queries = []

    def session(self, *, database, **kwargs):
        driver = self

        class Session:
            def begin_transaction(self, **kwargs):
                return nullcontext(self)

            def run(self, cypher, *, parameters):
                if database == 'system':
                    return [{'access': driver.access, 'currentStatus': 'online'}]
                driver.graph_queries.append((cypher, parameters))
                if driver.error is not None:
                    raise driver.error
                return iter(driver.rows)

        return nullcontext(Session())

    def close(self):
        pass


class GraphQueryTest(unittest.TestCase):
    def graph(self, driver):
        with (
            patch.dict(os.environ, {'NEO4J_PASSWORD': 'offline-test', 'NEO4J_DATABASE': 'neo4j'}),
            patch('cypher_graph.GraphDatabase.driver', return_value=driver),
        ):
            graph = CypherGraph()
        self.addCleanup(graph.close)
        return graph

    def test_refuses_execution_if_server_switches_to_read_write(self):
        driver = FakeDriver('read-only', [])
        graph = self.graph(driver)
        graph.ensure_read_only()
        driver.access = 'read-write'

        with self.assertRaises(GraphQueryError):
            graph.query('MATCH (d:Disease) RETURN d.name AS disease', {})
        self.assertEqual(driver.graph_queries, [])

    def test_returns_raw_bounded_rows_and_reports_executed_cypher(self):
        rows = [{'disease': f'疾病 {i}'} for i in range(101)]
        driver = FakeDriver('read-only', rows)
        graph = self.graph(driver)
        params = {'prefix': '疾病'}

        result = graph.query('MATCH (d:Disease) WHERE d.name STARTS WITH $prefix RETURN d.name AS disease', params)

        self.assertTrue(result['truncated'])
        self.assertLess(len(result['rows']), len(rows))
        self.assertEqual(result['rows'], rows[:len(result['rows'])])
        self.assertEqual(driver.graph_queries, [(result['executed_cypher'], params)])

    def test_read_returns_rows_without_the_model_syntax_filter(self):
        rows = [{'label': 'Disease', 'name': '感冒'}, {'label': 'Disease', 'name': '高血压'},
                {'label': 'Disease', 'name': '糖尿病'}]
        driver = FakeDriver('read-only', rows)
        graph = self.graph(driver)
        cypher = 'MATCH (n) RETURN labels(n)[0] AS label, n.name AS name'
        # labels() is not on the model's function whitelist, so model-facing queries are refused...
        with self.assertRaises(GraphQueryError):
            graph.query(cypher, {})
        # ...while application-owned Cypher may use it through read().
        self.assertEqual(graph.read(cypher, {}, max_rows=2), rows[:2])
        self.assertEqual(driver.graph_queries, [(cypher, {})])

    def test_read_still_requires_read_only(self):
        driver = FakeDriver('read-write', [{'n': 1}])
        graph = self.graph(driver)
        with self.assertRaises(GraphQueryError):
            graph.read('MATCH (n) RETURN count(*) AS n', {})
        self.assertEqual(driver.graph_queries, [])

    def test_execution_failure_exposes_a_short_reason(self):
        syntax = Neo4jError._hydrate_neo4j(
            code='Neo.ClientError.Syntax.SyntaxError',
            message='Invalid input \'FORM\': expected\n"MATCH (d) RETURN FORM"\n \x1b[31m^\x1b[0m')
        terminated = Neo4jError._hydrate_neo4j(
            code='Neo.TransientError.Transaction.Terminated',
            message='The transaction has been terminated. Retry your operation in a new transaction.')
        for error, expected in (
            (syntax, "图谱查询执行失败：Neo.ClientError.Syntax.SyntaxError：Invalid input 'FORM': expected"),
            (terminated, '图谱查询执行失败：查询超时（5 秒），请简化查询'),
            (DriverError('socket closed'), '图谱查询执行失败：无法连接图谱'),
        ):
            with self.subTest(error=type(error).__name__):
                graph = self.graph(FakeDriver('read-only', [], error=error))
                for run in (lambda: graph.query('MATCH (d:Disease) RETURN d.name AS name', {}),
                            lambda: graph.read('MATCH (d:Disease) RETURN count(*) AS n', {})):
                    with self.assertRaises(GraphQueryError) as caught:
                        run()
                    self.assertEqual(str(caught.exception), expected)
                    self.assertNotIn('\x1b', str(caught.exception))
                    self.assertLessEqual(len(str(caught.exception)), 200)
