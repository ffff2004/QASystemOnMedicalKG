import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from build_medicalgraph import MedicalGraph

TESTS = os.getcwd()


class MedicalGraphTest(unittest.TestCase):
    def test_data_file_does_not_depend_on_the_working_directory(self):
        # The script once split its own path on "/" to find the repository, which on Windows
        # leaves an empty directory and a path relative to wherever it was started.
        with TemporaryDirectory() as directory:
            os.chdir(directory)
            try:
                with patch("build_medicalgraph.connect_graph"):
                    graph = MedicalGraph()
                # Judge the path where the script would stand, not after returning to the repository.
                found = Path(graph.data_path).resolve()
                exists = Path(graph.data_path).is_file()
            finally:
                os.chdir(TESTS)  # Windows refuses to delete a directory that is in use
        expected = Path(__file__).resolve().parent.parent / "data" / "medical.json"
        self.assertEqual(found, expected)
        self.assertTrue(exists)
