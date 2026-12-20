import gc
import hashlib
import json
import re
import sys
import time
import tracemalloc
import unicodedata
from collections import defaultdict
from pathlib import Path

import evaluate_stage2 as retrieval


ROOT = Path(__file__).resolve().parents[1]
EVAL_DIR = Path(__file__).resolve().parent
DOCUMENTS_PATH = ROOT / "vector_embedding" / "documents.json"
DEV_QUERIES_PATH = EVAL_DIR / "queries.json"
DEV_RESULTS_PATH = EVAL_DIR / "results.json"
HOLDOUT_QUERIES_PATH = EVAL_DIR / "holdout_queries.json"
HOLDOUT_RESULTS_PATH = EVAL_DIR / "results_holdout.json"
RULES_PATH = EVAL_DIR / "synonym_rules.json"
OUTPUT_PATH = EVAL_DIR / "results_stage4.json"

METHODS = (
    "bm25",
    "bm25_metadata",
    "bm25_fielded",
    "bm25_preprocessed_fielded",
)
BODY_WEIGHT = 1.0
TITLE_WEIGHT = 1.5
METADATA_WEIGHT = 0.5
METADATA_FIELDS = ("document_type", "source_url", "date")
HEADING_RE = re.compile(r"^\s*(#{1,6})\s+(.+?)\s*$")
BULLET_RE = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s+")
FENCE_RE = re.compile(r"^\s*(```+|~~~+)")
HEADER_RE = re.compile(r"^\s*文件標題\s*[:：].*$")
HORIZONTAL_RULE_RE = re.compile(r"^\s*(?:[-*_]\s*){3,}$")


def load_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def metadata_text(document, fields):
    metadata = document["metadata"]
    values = []
    for field in fields:
        value = metadata.get(field)
        if value is not None and str(value).strip():
            values.append(str(value))
    return " ".join(dict.fromkeys(values))


def existing_metadata_text(document):
    metadata = document["metadata"]
    return " ".join(
        dict.fromkeys(
            value
            for value in (
                metadata.get("title"),
                metadata.get("document_type"),
            )
            if value
        )
    )


def measured_build(factory):
    gc.collect()
    before = retrieval.baseline.process_memory()
    tracemalloc.start()
    started = time.perf_counter()
    value = factory()
    elapsed_ms = (time.perf_counter() - started) * 1000.0
    _current, python_peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    after = retrieval.baseline.process_memory()
    return value, {
        "build_ms": elapsed_ms,
        "python_heap_peak_bytes": python_peak,
        "process_rss_before_bytes": before["rss_bytes"],
        "process_rss_after_bytes": after["rss_bytes"],
        "process_peak_rss_bytes": after["peak_rss_bytes"],
    }


def clean_markdown_line(line):
    line = unicodedata.normalize("NFKC", line).strip()
    if not line or HORIZONTAL_RULE_RE.fullmatch(line):
        return ""
    if FENCE_RE.match(line):
        return ""
    line = BULLET_RE.sub("", line)
    return line.strip()


def section_rows(documents):
    rows = []
    for document_position, document in enumerate(documents):
        text = unicodedata.normalize("NFKC", document["text"])
        lines = [
            line for line in text.splitlines()
            if not HEADER_RE.fullmatch(line)
        ]
        heading_stack = []
        section_body = []

        def append_section():
            body = "\n".join(
                line for line in section_body if line
            ).strip()
            if not body:
                return
            section_path = " > ".join(heading_stack)
            title = " ".join(
                part
                for part in (
                    document["metadata"].get("title", ""),
                    section_path,
                )
                if part
            )
            rows.append({
                "document_position": document_position,
                "doc_id": document["doc_id"],
                "title": title,
                "metadata": metadata_text(document, METADATA_FIELDS),
                "body": body,
            })

        for line in lines:
            match = HEADING_RE.match(line)
            if match:
                append_section()
                level = len(match.group(1))
                heading = clean_markdown_line(match.group(2))
                heading_stack = heading_stack[:level - 1]
                heading_stack.append(heading)
                section_body = []
                continue
            cleaned = clean_markdown_line(line)
            if cleaned:
                section_body.append(cleaned)
        append_section()

    return rows


def build_ranked(scores, documents):
    return retrieval.top_results(documents, scores)


def query_quality(query, ranked_docs):
    relevant = set(query["expected_doc_ids"])
    found = [item["doc_id"] for item in ranked_docs[:3]]
    first_rank = next(
        (
            rank for rank, doc_id in enumerate(found, start=1)
            if doc_id in relevant
        ),
        None,
    )
    return {
        "recall_at_3": (
            len(relevant.intersection(found)) / len(relevant)
            if relevant else None
        ),
        "mrr": 1.0 / first_rank if first_rank else 0.0,
        "all_expected_found": relevant.issubset(found),
    }


def summarize(queries, result_map):
    if not queries:
        return {
            "query_count": 0,
            "recall_at_3": None,
            "mrr": None,
        }
    qualities = [
        query_quality(query, result_map[query["id"]])
        for query in queries
    ]
    return {
        "query_count": len(queries),
        "recall_at_3": sum(
            item["recall_at_3"] for item in qualities
        ) / len(qualities),
        "mrr": sum(item["mrr"] for item in qualities) / len(qualities),
    }


def compare_to_original(queries, result_map):
    comparisons = {}
    for method in METHODS[1:]:
        improved_recall = []
        regressed_recall = []
        improved_mrr = []
        regressed_mrr = []
        recovered = []
        lost = []
        for query in queries:
            original = query_quality(
                query,
                result_map["bm25"][query["id"]],
            )
            candidate = query_quality(
                query,
                result_map[method][query["id"]],
            )
            if candidate["recall_at_3"] > original["recall_at_3"]:
                improved_recall.append(query["id"])
            elif candidate["recall_at_3"] < original["recall_at_3"]:
                regressed_recall.append(query["id"])
            if candidate["mrr"] > original["mrr"]:
                improved_mrr.append(query["id"])
            elif candidate["mrr"] < original["mrr"]:
                regressed_mrr.append(query["id"])
            if (
                not original["all_expected_found"]
                and candidate["all_expected_found"]
            ):
                recovered.append(query["id"])
            elif (
                original["all_expected_found"]
                and not candidate["all_expected_found"]
            ):
                lost.append(query["id"])
        comparisons[method] = {
            "recall_at_3_improved_query_ids": improved_recall,
            "recall_at_3_regressed_query_ids": regressed_recall,
            "mrr_improved_query_ids": improved_mrr,
            "mrr_regressed_query_ids": regressed_mrr,
            "original_failure_recovered_query_ids": recovered,
            "original_success_lost_query_ids": lost,
        }
    return comparisons


def query_groups(queries, dataset):
    if dataset == "original_27":
        selected = [query for query in queries if query["direct_fit"]]
    else:
        selected = [
            query for query in queries if query["scope"] == "in_scope"
        ]
    categories = defaultdict(list)
    for query in selected:
        categories[query["category"]].append(query)
    return selected, categories


def combine_scores(body, title, metadata):
    return [
        BODY_WEIGHT * body_score
        + TITLE_WEIGHT * title_score
        + METADATA_WEIGHT * metadata_score
        for body_score, title_score, metadata_score in zip(
            body, title, metadata
        )
    ]


def evaluate_dataset(
    queries,
    documents,
    indices,
    section_rows_by_doc,
):
    results = {method: {} for method in METHODS}
    timings = {method: 0.0 for method in METHODS}

    for query in queries:
        raw_query = query["query"]

        started = time.perf_counter()
        body_scores = indices["body"].score(raw_query)
        results["bm25"][query["id"]] = build_ranked(
            body_scores,
            documents,
        )
        timings["bm25"] += (
            time.perf_counter() - started
        ) * 1000.0

        started = time.perf_counter()
        metadata_body_scores = indices["body"].score(raw_query)
        metadata_scores = indices["existing_metadata"].score(raw_query)
        existing_metadata_scores = [
            body_score + retrieval.METADATA_WEIGHT * metadata_score
            for body_score, metadata_score in zip(
                metadata_body_scores,
                metadata_scores,
            )
        ]
        results["bm25_metadata"][query["id"]] = build_ranked(
            existing_metadata_scores,
            documents,
        )
        timings["bm25_metadata"] += (
            time.perf_counter() - started
        ) * 1000.0

        started = time.perf_counter()
        fielded_body_scores = indices["body"].score(raw_query)
        title_scores = indices["title"].score(raw_query)
        semantic_metadata_scores = indices["metadata"].score(raw_query)
        fielded_scores = combine_scores(
            fielded_body_scores,
            title_scores,
            semantic_metadata_scores,
        )
        results["bm25_fielded"][query["id"]] = build_ranked(
            fielded_scores,
            documents,
        )
        timings["bm25_fielded"] += (
            time.perf_counter() - started
        ) * 1000.0

        started = time.perf_counter()
        section_body_scores = indices["section_body"].score(raw_query)
        section_title_scores = indices["section_title"].score(raw_query)
        section_metadata_scores = indices["section_metadata"].score(raw_query)
        doc_scores = [float("-inf")] * len(documents)
        for row_position, row in enumerate(section_rows_by_doc):
            position = row["document_position"]
            score = (
                BODY_WEIGHT * section_body_scores[row_position]
                + TITLE_WEIGHT * section_title_scores[row_position]
                + METADATA_WEIGHT * section_metadata_scores[row_position]
            )
            if score > doc_scores[position]:
                doc_scores[position] = score
        preprocessed_ranked = build_ranked(doc_scores, documents)
        results["bm25_preprocessed_fielded"][query["id"]] = (
            preprocessed_ranked
        )
        timings["bm25_preprocessed_fielded"] += (
            time.perf_counter() - started
        ) * 1000.0

    for method in METHODS:
        timings[method] /= max(1, len(queries))
    return results, timings


def per_query_report(queries, result_map):
    report = []
    for query in queries:
        in_scope = (
            query["direct_fit"]
            if "direct_fit" in query
            else query["scope"] == "in_scope"
        )
        report.append({
            "id": query["id"],
            "category": query["category"],
            "query": query["query"],
            "expected_doc_ids": query["expected_doc_ids"],
            "in_scope": in_scope,
            "top3": {
                method: result_map[method][query["id"]]
                for method in METHODS
            },
            "metrics": (
                {
                    method: query_quality(
                        query,
                        result_map[method][query["id"]],
                    )
                    for method in METHODS
                }
                if in_scope else None
            ),
        })
    return report


def dataset_report(name, queries, result_map, timings):
    in_scope, categories = query_groups(queries, name)
    return {
        "in_scope_count": len(in_scope),
        "out_of_scope_count": len(queries) - len(in_scope),
        "metrics": {
            method: {
                "overall": summarize(in_scope, result_map[method]),
                "by_category": {
                    category: summarize(group, result_map[method])
                    for category, group in sorted(categories.items())
                },
            }
            for method in METHODS
        },
        "comparisons_to_original_bm25": compare_to_original(
            in_scope,
            result_map,
        ),
        "average_query_ms": timings,
        "per_query": per_query_report(queries, result_map),
        "out_of_scope_top3": [
            {
                "id": query["id"],
                "query": query["query"],
                "expected_doc_ids": query["expected_doc_ids"],
                "top3": {
                    method: result_map[method][query["id"]]
                    for method in METHODS
                },
            }
            for query in queries
            if (
                not query["direct_fit"]
                if name == "original_27"
                else query["scope"] == "out_of_scope"
            )
        ],
    }


def validate_inputs(
    documents,
    dev_queries,
    dev_results,
    holdout_queries,
    holdout_results,
    rules_path,
):
    if len(documents) != 21 or len(dev_queries) != 27:
        raise RuntimeError(
            "Expected the unchanged 21-document and 27-query datasets."
        )
    if len(holdout_queries) != 43:
        raise RuntimeError("Expected the unchanged 43-query holdout.")
    if set(query["id"] for query in dev_queries) != set(
        query["id"] for query in dev_results["queries"]
    ):
        raise RuntimeError("Original result IDs do not match queries.json.")
    holdout_result_ids = {
        item["id"] for item in holdout_results["per_query_results"]
    }
    if holdout_result_ids != {
        query["id"] for query in holdout_queries
    }:
        raise RuntimeError(
            "Holdout result IDs do not match holdout_queries.json."
        )
    frozen_hash = hashlib.sha256(rules_path.read_bytes()).hexdigest()
    expected_hash = holdout_results["test_metadata"].get(
        "synonym_rules_sha256"
    )
    if expected_hash and frozen_hash != expected_hash:
        raise RuntimeError(
            "synonym_rules.json differs from its frozen holdout snapshot."
        )
    document_ids = {document["doc_id"] for document in documents}
    for query in dev_queries + holdout_queries:
        if not set(query["expected_doc_ids"]).issubset(document_ids):
            raise RuntimeError(
                "Unknown expected document ID for {}.".format(query["id"])
            )
    return frozen_hash


def validate_original_bm25(
    dev_queries,
    dev_results,
    holdout_queries,
    holdout_results,
    dev_map,
    holdout_map,
):
    original_by_id = {item["id"]: item for item in dev_results["queries"]}
    for query in dev_queries:
        recorded = [
            item["doc_id"]
            for item in original_by_id[query["id"]]["results"]["bm25"][
                "results"
            ][:3]
        ]
        reproduced = [
            item["doc_id"] for item in dev_map["bm25"][query["id"]]
        ]
        if recorded != reproduced:
            raise RuntimeError(
                "A baseline BM25 ranking failed reproduction: "
                + query["id"]
            )

    holdout_original = {
        item["id"]: item for item in holdout_results["per_query_results"]
    }
    for query in holdout_queries:
        recorded = [
            item["doc_id"]
            for item in holdout_original[query["id"]]["top3"]["bm25"]
        ]
        reproduced = [
            item["doc_id"] for item in holdout_map["bm25"][query["id"]]
        ]
        if recorded != reproduced:
            raise RuntimeError(
                "A holdout BM25 ranking failed reproduction: "
                + query["id"]
            )


def main():
    if "rag" in sys.modules or "sentence_transformers" in sys.modules:
        raise RuntimeError("Stage 4 must not load the embedding model.")

    documents = load_json(DOCUMENTS_PATH)
    dev_queries = load_json(DEV_QUERIES_PATH)
    dev_results = load_json(DEV_RESULTS_PATH)
    holdout_queries = load_json(HOLDOUT_QUERIES_PATH)
    holdout_results = load_json(HOLDOUT_RESULTS_PATH)
    rules_hash = validate_inputs(
        documents,
        dev_queries,
        dev_results,
        holdout_queries,
        holdout_results,
        RULES_PATH,
    )

    body_texts = [document["text"] for document in documents]
    existing_metadata_texts = [
        existing_metadata_text(document) for document in documents
    ]
    title_texts = [
        str(document["metadata"].get("title") or "")
        for document in documents
    ]
    semantic_metadata_texts = [
        metadata_text(document, METADATA_FIELDS)
        for document in documents
    ]

    process_before = retrieval.baseline.process_memory()
    body_index, body_build = measured_build(
        lambda: retrieval.baseline.BM25(body_texts)
    )
    existing_metadata_index, existing_metadata_build = measured_build(
        lambda: retrieval.baseline.BM25(existing_metadata_texts)
    )
    title_index, title_build = measured_build(
        lambda: retrieval.baseline.BM25(title_texts)
    )
    metadata_index, metadata_build = measured_build(
        lambda: retrieval.baseline.BM25(semantic_metadata_texts)
    )

    section_data, section_preprocess_build = measured_build(
        lambda: section_rows(documents)
    )
    section_body_index, section_body_build = measured_build(
        lambda: retrieval.baseline.BM25(
            [row["body"] for row in section_data]
        )
    )
    section_title_index, section_title_build = measured_build(
        lambda: retrieval.baseline.BM25(
            [row["title"] for row in section_data]
        )
    )
    section_metadata_index, section_metadata_build = measured_build(
        lambda: retrieval.baseline.BM25(
            [row["metadata"] for row in section_data]
        )
    )
    process_after = retrieval.baseline.process_memory()

    indices = {
        "body": body_index,
        "existing_metadata": existing_metadata_index,
        "title": title_index,
        "metadata": metadata_index,
        "section_body": section_body_index,
        "section_title": section_title_index,
        "section_metadata": section_metadata_index,
    }
    dev_map, dev_timings = evaluate_dataset(
        dev_queries,
        documents,
        indices,
        section_data,
    )
    holdout_map, holdout_timings = evaluate_dataset(
        holdout_queries,
        documents,
        indices,
        section_data,
    )
    validate_original_bm25(
        dev_queries,
        dev_results,
        holdout_queries,
        holdout_results,
        dev_map,
        holdout_map,
    )

    output = {
        "test_metadata": {
            "document_count": len(documents),
            "original_query_count": len(dev_queries),
            "holdout_query_count": len(holdout_queries),
            "original_baseline_in_scope_count": sum(
                query["direct_fit"] for query in dev_queries
            ),
            "holdout_in_scope_count": sum(
                query["scope"] == "in_scope"
                for query in holdout_queries
            ),
            "embedding_model_loaded": False,
            "external_embedding_api_calls": 0,
            "synonym_rules_used_for_ranking": False,
            "synonym_rules_sha256_verified": rules_hash,
            "baseline_bm25_reproduced_on_both_sets": True,
            "field_weights": {
                "body": BODY_WEIGHT,
                "title": TITLE_WEIGHT,
                "metadata": METADATA_WEIGHT,
            },
            "metadata_fields": list(METADATA_FIELDS),
            "metadata_fields_excluded_as_structural_duplicates": [
                "filename",
                "parent_doc_id",
                "chunk_number",
            ],
            "method_descriptions": {
                "bm25": (
                    "Original BM25 over the unchanged document text."
                ),
                "bm25_metadata": (
                    "Original body BM25 plus 1.5 times BM25 over the existing "
                    "title and document_type field, reproducing prior method B."
                ),
                "bm25_fielded": (
                    "Body BM25 plus independent title BM25 and descriptive "
                    "metadata BM25, using the fixed field weights above."
                ),
                "bm25_preprocessed_fielded": (
                    "The same fixed field weights over Markdown section units; "
                    "repeated document-title boilerplate and Markdown syntax "
                    "are normalized, and existing heading paths are indexed "
                    "as the title field. Section scores map back to source chunks "
                    "by the maximum section score."
                ),
            },
        },
        "resources": {
            "process_before_indexes": process_before,
            "process_after_indexes": process_after,
            "build_measurements": {
                "bm25_body": body_build,
                "bm25_metadata": existing_metadata_build,
                "fielded_title": title_build,
                "fielded_metadata": metadata_build,
                "preprocessing_to_sections": section_preprocess_build,
                "preprocessed_section_body": section_body_build,
                "preprocessed_section_title": section_title_build,
                "preprocessed_section_metadata": section_metadata_build,
            },
            "preprocessed_section_count": len(section_data),
            "query_timing_note": (
                "Average includes ranking time over all rows in the respective "
                "query set; preprocessing and index construction are excluded."
            ),
            "memory_note": (
                "RSS and peak RSS are whole-process local measurements. "
                "Per-index Python heap peaks use tracemalloc and exclude "
                "native allocations. Values are not Render benchmarks."
            ),
        },
        "datasets": {
            "original_27": dataset_report(
                "original_27",
                dev_queries,
                dev_map,
                dev_timings,
            ),
            "holdout_43": dataset_report(
                "holdout_43",
                holdout_queries,
                holdout_map,
                holdout_timings,
            ),
        },
    }
    OUTPUT_PATH.write_text(
        json.dumps(output, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )

    print("results_path={}".format(OUTPUT_PATH.resolve()))
    print(
        "documents={} original_queries={} holdout_queries={} "
        "sections={}".format(
            len(documents),
            len(dev_queries),
            len(holdout_queries),
            len(section_data),
        )
    )
    print("embedding_model_loaded=false external_embedding_api_calls=0")
    for dataset_name, report in output["datasets"].items():
        print(
            "{} in_scope={} out_of_scope={}".format(
                dataset_name,
                report["in_scope_count"],
                report["out_of_scope_count"],
            )
        )
        for method in METHODS:
            summary = report["metrics"][method]["overall"]
            print(
                "  {} Recall@3={:.4f} MRR={:.4f}".format(
                    method,
                    summary["recall_at_3"],
                    summary["mrr"],
                )
            )
        print(
            "  average_query_ms={}".format(
                json.dumps(report["average_query_ms"], sort_keys=True)
            )
        )


if __name__ == "__main__":
    main()
