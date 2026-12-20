import json
import socket
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import rag


ROOT = Path(__file__).resolve().parent
EVALUATION_DIR = ROOT / "retrieval_eval"
STAGE5_QUERIES_PATH = EVALUATION_DIR / "stage5_queries.json"
STAGE5_RESULTS_PATH = EVALUATION_DIR / "results_stage5.json"
EXPECTED_QUERY_IDS = (
    "test-in-cipher-rail-fence",
    "test-in-number-factorial",
    "test-in-word-compound",
    "test-in-logic-reverse",
    "test-in-hint-partial",
    "test-in-game-restart",
)


class BM25RetrievalTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.query_data = json.loads(
            STAGE5_QUERIES_PATH.read_text(encoding="utf-8")
        )
        cls.stage5_results = json.loads(
            STAGE5_RESULTS_PATH.read_text(encoding="utf-8")
        )

    def test_loads_all_knowledge_documents(self):
        self.assertTrue((ROOT / "vector_embedding" / "documents.json").is_file())
        self.assertEqual(len(rag.documents), 21)

    def test_does_not_load_model_or_vector_search_packages(self):
        for module_name in (
            "sentence_transformers",
            "faiss",
            "torch",
            "transformers",
        ):
            self.assertNotIn(module_name, sys.modules)

    def test_top_k_and_result_format(self):
        source_documents = {
            document["doc_id"]: document for document in rag.documents
        }

        for top_k in (1, 2, 3):
            with self.subTest(top_k=top_k):
                results = rag.search_documents(
                    "請介紹邏輯推理題型。",
                    top_k=top_k,
                )
                self.assertEqual(len(results), top_k)
                self.assertEqual(
                    [result["rank"] for result in results],
                    list(range(1, top_k + 1)),
                )
                for result in results:
                    self.assertEqual(
                        set(result),
                        {"rank", "score", "doc_id", "text", "metadata"},
                    )
                    self.assertIsInstance(result["score"], float)
                    self.assertEqual(
                        result["metadata"],
                        source_documents[result["doc_id"]]["metadata"],
                    )

    def test_results_are_ordered_by_descending_bm25_score(self):
        results = rag.search_documents("數列規律和數字推理", top_k=3)
        scores = [result["score"] for result in results]
        self.assertEqual(scores, sorted(scores, reverse=True))

    def test_retrieves_relevant_documents_for_multiple_topics(self):
        queries = {
            query["query_id"]: query
            for query in self.query_data["test"]
        }
        for query_id in EXPECTED_QUERY_IDS:
            with self.subTest(query_id=query_id):
                query = queries[query_id]
                results = rag.search_documents(query["query"], top_k=3)
                found_doc_ids = {result["doc_id"] for result in results}
                self.assertTrue(
                    found_doc_ids.intersection(query["expected_doc_ids"])
                )

    def test_all_stage5_queries_match_method_b_ranks_and_scores(self):
        for split in ("calibration", "test"):
            result_rows = {
                row["query_id"]: row
                for row in self.stage5_results["per_query"][split]
            }
            self.assertEqual(
                len(result_rows),
                len(self.query_data[split]),
            )

            for query in self.query_data[split]:
                with self.subTest(
                    split=split,
                    query_id=query["query_id"],
                ):
                    expected = result_rows[query["query_id"]]["top3"]
                    actual = rag.search_documents(query["query"], top_k=3)
                    self.assertEqual(
                        [result["doc_id"] for result in actual],
                        [result["doc_id"] for result in expected],
                    )
                    for actual_result, expected_result in zip(actual, expected):
                        self.assertAlmostEqual(
                            actual_result["score"],
                            expected_result["score"],
                            places=8,
                        )

    def test_search_does_not_open_network_connections(self):
        with patch.object(
            socket.socket,
            "connect",
            side_effect=AssertionError("BM25 search must remain offline."),
        ):
            results = rag.search_documents("凱撒密碼", top_k=3)
        self.assertEqual(len(results), 3)

    def test_rejects_invalid_search_arguments(self):
        for invalid_top_k in (0, -1, True, 1.5):
            with self.subTest(top_k=invalid_top_k):
                with self.assertRaises(ValueError):
                    rag.search_documents("邏輯推理", top_k=invalid_top_k)

        for invalid_question in ("", "   ", None, 123):
            with self.subTest(question=invalid_question):
                with self.assertRaises(ValueError):
                    rag.search_documents(invalid_question)

    def test_document_loading_reports_missing_invalid_and_incomplete_data(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            directory = Path(temporary_directory)
            missing_path = directory / "missing.json"
            with self.assertRaisesRegex(FileNotFoundError, "知識庫文件不存在"):
                rag._load_documents(missing_path)

            invalid_json_path = directory / "invalid.json"
            invalid_json_path.write_text("{", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "知識庫 JSON 格式錯誤"):
                rag._load_documents(invalid_json_path)

            incomplete_path = directory / "incomplete.json"
            incomplete_path.write_text(
                json.dumps([{
                    "doc_id": "test-doc",
                    "text": "test text",
                    "metadata": {"title": "test title"},
                }]),
                encoding="utf-8",
            )
            with self.assertRaisesRegex(ValueError, "document_type"):
                rag._load_documents(incomplete_path)


if __name__ == "__main__":
    unittest.main()
