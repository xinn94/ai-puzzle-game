import gc
import hashlib
import json
import sys
import time
import tracemalloc
from collections import defaultdict
from pathlib import Path

import evaluate_stage2 as retrieval


ROOT = Path(__file__).resolve().parents[1]
EVAL_DIR = Path(__file__).resolve().parent
HOLDOUT_PATH = EVAL_DIR / "holdout_queries.json"
OLD_QUERIES_PATH = EVAL_DIR / "queries.json"
RULES_PATH = EVAL_DIR / "synonym_rules.json"
OUTPUT_PATH = EVAL_DIR / "results_holdout.json"
METHODS = (
    "bm25",
    "bm25_synonym",
    "bm25_metadata",
    "bm25_synonym_metadata",
)


def load_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def measured_build(factory):
    gc.collect()
    before_memory = retrieval.baseline.process_memory()
    tracemalloc.start()
    started = time.perf_counter()
    value = factory()
    elapsed_ms = (time.perf_counter() - started) * 1000.0
    _current, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    after_memory = retrieval.baseline.process_memory()
    return value, {
        "build_ms": elapsed_ms,
        "python_heap_peak_bytes": peak,
        "process_rss_before_bytes": before_memory["rss_bytes"],
        "process_rss_after_bytes": after_memory["rss_bytes"],
    }


def character_trigrams(text):
    normalized = retrieval.baseline.normalize(text)
    return {
        normalized[index:index + 3]
        for index in range(max(0, len(normalized) - 2))
    }


def maximum_old_query_similarity(holdout_queries, old_queries):
    old_grams = [
        (query["id"], character_trigrams(query["query"]))
        for query in old_queries
    ]
    maximum = {
        "similarity": 0.0,
        "holdout_query_id": None,
        "old_query_id": None,
    }
    for query in holdout_queries:
        holdout_grams = character_trigrams(query["query"])
        for old_id, grams in old_grams:
            union = holdout_grams.union(grams)
            similarity = (
                len(holdout_grams.intersection(grams)) / len(union)
                if union
                else 0.0
            )
            if similarity > maximum["similarity"]:
                maximum = {
                    "similarity": similarity,
                    "holdout_query_id": query["id"],
                    "old_query_id": old_id,
                }
    return maximum


def validate_holdout(queries, old_queries, documents):
    if len(queries) < 30:
        raise RuntimeError("The holdout must contain at least 30 queries.")
    if sum(query["scope"] == "out_of_scope" for query in queries) < 5:
        raise RuntimeError(
            "The holdout must contain at least five out-of-scope diagnostics."
        )
    if len({query["id"] for query in queries}) != len(queries):
        raise RuntimeError("Holdout query IDs must be unique.")
    if len({query["query"] for query in queries}) != len(queries):
        raise RuntimeError("Holdout query text must be unique.")

    old_ids = {query["id"] for query in old_queries}
    old_texts = {
        retrieval.baseline.normalize(query["query"])
        for query in old_queries
    }
    document_ids = {document["doc_id"] for document in documents}
    for query in queries:
        if not query.get("annotation_reason", "").strip():
            raise RuntimeError(
                "Missing manual annotation reason for {}.".format(
                    query["id"]
                )
            )
        if query["id"] in old_ids:
            raise RuntimeError(
                "Holdout ID already exists in the development query set."
            )
        if retrieval.baseline.normalize(query["query"]) in old_texts:
            raise RuntimeError(
                "Holdout query duplicates an existing query."
            )
        if query["scope"] == "in_scope":
            if not query["expected_doc_ids"]:
                raise RuntimeError(
                    "In-scope query requires expected document IDs."
                )
            if not set(query["expected_doc_ids"]).issubset(document_ids):
                raise RuntimeError(
                    "Unknown expected document ID for {}.".format(
                        query["id"]
                    )
                )
        elif query["scope"] == "out_of_scope":
            if query["expected_doc_ids"]:
                raise RuntimeError(
                    "Out-of-scope diagnostics must not be assigned relevant "
                    "documents."
                )
        else:
            raise RuntimeError(
                "Unknown scope value for {}.".format(query["id"])
            )

    similarity = maximum_old_query_similarity(queries, old_queries)
    if similarity["similarity"] >= 0.45:
        raise RuntimeError(
            "A holdout query is too textually similar to the development set: "
            + str(similarity)
        )
    return similarity


def query_metrics(query, ranked_docs):
    relevant = set(query["expected_doc_ids"])
    found = [item["doc_id"] for item in ranked_docs[:3]]
    first_relevant_rank = next(
        (
            index
            for index, doc_id in enumerate(found, start=1)
            if doc_id in relevant
        ),
        None,
    )
    return {
        "recall_at_3": len(relevant.intersection(found)) / len(relevant),
        "mrr": 1.0 / first_relevant_rank if first_relevant_rank else 0.0,
    }


def summarize(query_items, result_map):
    if not query_items:
        return {
            "query_count": 0,
            "recall_at_3": None,
            "mrr": None,
        }
    metrics = [
        query_metrics(query, result_map[query["id"]])
        for query in query_items
    ]
    return {
        "query_count": len(query_items),
        "recall_at_3": sum(item["recall_at_3"] for item in metrics)
        / len(metrics),
        "mrr": sum(item["mrr"] for item in metrics) / len(metrics),
    }


def compare_to_original_bm25(query_items, result_map):
    comparison = {}
    for method in METHODS[1:]:
        mrr_better = []
        mrr_worse = []
        mrr_equal = []
        recall_better = []
        recall_worse = []
        recall_equal = []
        for query in query_items:
            candidate = query_metrics(
                query,
                result_map[method][query["id"]],
            )
            original = query_metrics(
                query,
                result_map["bm25"][query["id"]],
            )
            if candidate["mrr"] > original["mrr"]:
                mrr_better.append(query["id"])
            elif candidate["mrr"] < original["mrr"]:
                mrr_worse.append(query["id"])
            else:
                mrr_equal.append(query["id"])
            if candidate["recall_at_3"] > original["recall_at_3"]:
                recall_better.append(query["id"])
            elif candidate["recall_at_3"] < original["recall_at_3"]:
                recall_worse.append(query["id"])
            else:
                recall_equal.append(query["id"])

        comparison[method] = {
            "mrr_improved_query_ids": mrr_better,
            "mrr_regressed_query_ids": mrr_worse,
            "mrr_tied_query_ids": mrr_equal,
            "recall_improved_query_ids": recall_better,
            "recall_regressed_query_ids": recall_worse,
            "recall_tied_query_ids": recall_equal,
        }
    return comparison


def main():
    if "rag" in sys.modules or "sentence_transformers" in sys.modules:
        raise RuntimeError(
            "Holdout evaluation must not load EmbeddingGemma."
        )

    documents = load_json(ROOT / "vector_embedding" / "documents.json")
    queries = load_json(HOLDOUT_PATH)
    old_queries = load_json(OLD_QUERIES_PATH)
    rules = load_json(RULES_PATH)
    novelty = validate_holdout(queries, old_queries, documents)
    expansion_evidence = retrieval.verify_expansion_evidence(
        documents,
        rules,
    )
    rule_digest = hashlib.sha256(RULES_PATH.read_bytes()).hexdigest()

    body_texts = [document["text"] for document in documents]
    metadata_texts = [
        " ".join(
            dict.fromkeys(
                value
                for value in (
                    document["metadata"].get("title"),
                    document["metadata"].get("document_type"),
                )
                if value
            )
        )
        for document in documents
    ]
    process_before = retrieval.baseline.process_memory()
    body_index, body_build = measured_build(
        lambda: retrieval.baseline.BM25(body_texts)
    )
    metadata_index, metadata_build = measured_build(
        lambda: retrieval.baseline.BM25(metadata_texts)
    )
    process_after = retrieval.baseline.process_memory()

    result_map = {method: {} for method in METHODS}
    per_query = []
    query_time_totals = {method: 0.0 for method in METHODS}
    rule_fire_count = 0

    for query in queries:
        raw_query = query["query"]
        started = time.perf_counter()
        raw_scores = body_index.score(raw_query)
        query_time_totals["bm25"] += (
            time.perf_counter() - started
        ) * 1000.0

        started = time.perf_counter()
        query_weights, fired_rules, expanded_phrases = (
            retrieval.make_query_weights(raw_query, rules)
        )
        rule_fire_count += len(fired_rules)
        synonym_scores = retrieval.weighted_bm25_scores(
            body_index,
            query_weights,
        )
        query_time_totals["bm25_synonym"] += (
            time.perf_counter() - started
        ) * 1000.0

        started = time.perf_counter()
        metadata_body_scores = body_index.score(raw_query)
        metadata_scores = metadata_index.score(raw_query)
        metadata_weighted_scores = [
            body + retrieval.METADATA_WEIGHT * metadata
            for body, metadata in zip(
                metadata_body_scores,
                metadata_scores,
            )
        ]
        query_time_totals["bm25_metadata"] += (
            time.perf_counter() - started
        ) * 1000.0

        started = time.perf_counter()
        combined_query_weights, combined_rules, _ = (
            retrieval.make_query_weights(raw_query, rules)
        )
        synonym_body_scores = retrieval.weighted_bm25_scores(
            body_index,
            combined_query_weights,
        )
        synonym_metadata_scores = retrieval.weighted_bm25_scores(
            metadata_index,
            combined_query_weights,
        )
        combined_scores = [
            body + retrieval.METADATA_WEIGHT * metadata
            for body, metadata in zip(
                synonym_body_scores,
                synonym_metadata_scores,
            )
        ]
        query_time_totals["bm25_synonym_metadata"] += (
            time.perf_counter() - started
        ) * 1000.0
        if combined_rules != fired_rules:
            raise RuntimeError(
                "Frozen synonym rules produced inconsistent query matches."
            )

        scores_by_method = {
            "bm25": raw_scores,
            "bm25_synonym": synonym_scores,
            "bm25_metadata": metadata_weighted_scores,
            "bm25_synonym_metadata": combined_scores,
        }
        top3_by_method = {}
        for method, scores in scores_by_method.items():
            top3 = retrieval.top_results(documents, scores)
            result_map[method][query["id"]] = top3
            top3_by_method[method] = top3

        per_query.append({
            "id": query["id"],
            "category": query["category"],
            "style": query["style"],
            "scope": query["scope"],
            "query": raw_query,
            "expected_doc_ids": query["expected_doc_ids"],
            "annotation_reason": query["annotation_reason"],
            "frozen_synonym_rules_fired": fired_rules,
            "source_phrases_added": expanded_phrases,
            "top3": top3_by_method,
            "metrics": (
                {
                    method: query_metrics(query, result_map[method][query["id"]])
                    for method in METHODS
                }
                if query["scope"] == "in_scope"
                else None
            ),
        })

    in_scope_queries = [
        query for query in queries if query["scope"] == "in_scope"
    ]
    out_of_scope_queries = [
        query for query in queries if query["scope"] == "out_of_scope"
    ]
    synonym_identical_count = 0
    synonym_metadata_identical_count = 0
    for query in queries:
        raw_ids = [
            item["doc_id"]
            for item in result_map["bm25"][query["id"]]
        ]
        synonym_ids = [
            item["doc_id"]
            for item in result_map["bm25_synonym"][query["id"]]
        ]
        metadata_ids = [
            item["doc_id"]
            for item in result_map["bm25_metadata"][query["id"]]
        ]
        combined_ids = [
            item["doc_id"]
            for item in result_map["bm25_synonym_metadata"][query["id"]]
        ]
        if synonym_ids == raw_ids:
            synonym_identical_count += 1
        if combined_ids == metadata_ids:
            synonym_metadata_identical_count += 1
        if (
            not next(
                entry for entry in per_query if entry["id"] == query["id"]
            )["frozen_synonym_rules_fired"]
            and (synonym_ids != raw_ids or combined_ids != metadata_ids)
        ):
            raise RuntimeError(
                "A query without a triggered synonym rule changed rankings."
            )
    category_groups = defaultdict(list)
    for query in in_scope_queries:
        category_groups[query["category"]].append(query)

    metrics = {
        method: {
            "all_in_scope": summarize(
                in_scope_queries,
                result_map[method],
            ),
            "by_category": {
                category: summarize(group, result_map[method])
                for category, group in sorted(category_groups.items())
            },
        }
        for method in METHODS
    }
    comparisons = compare_to_original_bm25(in_scope_queries, result_map)

    report = {
        "test_metadata": {
            "query_count": len(queries),
            "in_scope_query_count": len(in_scope_queries),
            "out_of_scope_diagnostic_count": len(out_of_scope_queries),
            "manual_annotations": True,
            "annotation_field": "annotation_reason",
            "holdout_created_without_retrieval_results": True,
            "query_set_textual_novelty": novelty,
            "synonym_rules_modified": False,
            "synonym_rules_sha256": rule_digest,
            "synonym_rule_fire_count": rule_fire_count,
            "bm25_synonym_top3_identical_to_raw_count": synonym_identical_count,
            "combined_top3_identical_to_metadata_count":
                synonym_metadata_identical_count,
            "embeddinggemma_status": "not_tested",
            "embeddinggemma_reason": (
                "Skipped to avoid loading a model previously measured at "
                "about 2.19 GB RSS and 2.37 GB peak, far above the 512 MB "
                "Render target. No prior 27-query embedding rankings were "
                "used for holdout queries."
            ),
            "external_embedding_api_calls": 0,
        },
        "configuration": {
            "metadata_weight": retrieval.METADATA_WEIGHT,
            "query_term_weight": rules["query_term_weight"],
            "synonym_term_weight": rules["synonym_term_weight"],
            "maximum_total_synonym_weight_per_query": rules[
                "maximum_total_synonym_weight_per_query"
            ],
        },
        "expansion_phrase_evidence": expansion_evidence,
        "metrics_excluding_out_of_scope": metrics,
        "comparison_to_original_bm25": comparisons,
        "out_of_scope_rankings": [
            {
                "id": query["id"],
                "category": query["category"],
                "query": query["query"],
                "annotation_reason": query["annotation_reason"],
                "expected_doc_ids": [],
                "top3": {
                    method: result_map[method][query["id"]]
                    for method in METHODS
                },
            }
            for query in out_of_scope_queries
        ],
        "per_query_results": per_query,
        "resources": {
            "process_before_indexes": process_before,
            "bm25_body_index": body_build,
            "bm25_metadata_index": metadata_build,
            "process_after_indexes": process_after,
            "average_query_ms": {
                method: query_time_totals[method] / len(queries)
                for method in METHODS
            },
            "notes": (
                "No RAG model or external embedding service was loaded. "
                "Python heap peaks use tracemalloc and exclude native "
                "allocations. Timings are local measurements, not Render "
                "benchmarks."
            ),
        },
    }
    OUTPUT_PATH.write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )

    print("results_path={}".format(OUTPUT_PATH.resolve()))
    print(
        "queries={} in_scope={} out_of_scope={} synonym_rule_fires={}".format(
            len(queries),
            len(in_scope_queries),
            len(out_of_scope_queries),
            rule_fire_count,
        )
    )
    print("embeddinggemma=not_tested external_embedding_api_calls=0")
    for method in METHODS:
        summary = metrics[method]["all_in_scope"]
        print(
            "{} Recall@3={:.4f} MRR={:.4f}".format(
                method,
                summary["recall_at_3"],
                summary["mrr"],
            )
        )
    for category, group in sorted(category_groups.items()):
        print("category={} queries={}".format(category, len(group)))


if __name__ == "__main__":
    main()
