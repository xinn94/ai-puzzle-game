import gc
import json
import math
import sys
import time
import tracemalloc
from pathlib import Path

import evaluate as baseline


ROOT = Path(__file__).resolve().parents[1]
EVAL_DIR = Path(__file__).resolve().parent
QUERIES_PATH = EVAL_DIR / "queries.json"
BASELINE_RESULTS_PATH = EVAL_DIR / "results.json"
RULES_PATH = EVAL_DIR / "synonym_rules.json"
OUTPUT_PATH = EVAL_DIR / "results_stage2.json"
METHODS = (
    "bm25",
    "bm25_synonym",
    "bm25_metadata",
    "bm25_synonym_metadata",
)
BASELINE_METHODS = ("embeddinggemma", "bm25")
METADATA_WEIGHT = 1.5


def load_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def measured_build(factory):
    gc.collect()
    before_memory = baseline.process_memory()
    tracemalloc.start()
    started = time.perf_counter()
    value = factory()
    elapsed_ms = (time.perf_counter() - started) * 1000.0
    _current, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    after_memory = baseline.process_memory()
    return value, {
        "build_ms": elapsed_ms,
        "python_heap_peak_bytes": peak,
        "process_rss_before_bytes": before_memory["rss_bytes"],
        "process_rss_after_bytes": after_memory["rss_bytes"],
    }


def weighted_bm25_scores(index, term_weights):
    scores = [0.0] * len(index.tokens)
    document_count = len(index.tokens)
    for term, query_weight in term_weights.items():
        document_frequency = index.document_frequency.get(term, 0)
        if not document_frequency:
            continue
        inverse_frequency = math.log(
            1.0
            + (document_count - document_frequency + 0.5)
            / (document_frequency + 0.5)
        )
        for position, tokens in enumerate(index.tokens):
            term_frequency = tokens.count(term)
            if not term_frequency:
                continue
            length_factor = index.k1 * (
                1.0
                - index.b
                + index.b
                * index.lengths[position]
                / max(1.0, index.average_length)
            )
            scores[position] += query_weight * inverse_frequency * (
                term_frequency
                * (index.k1 + 1.0)
                / (term_frequency + length_factor)
            )
    return scores


def make_query_weights(query, rules):
    normalized_query = baseline.normalize(query)
    original_terms = set(baseline.lexical_tokens(query))
    term_weights = {
        term: rules["query_term_weight"]
        for term in original_terms
    }
    expanded_terms = {}
    fired_rules = []
    fired_phrases = []

    for rule in rules["rules"]:
        matched = any(
            all(
                baseline.normalize(pattern) in normalized_query
                for pattern in group
            )
            for group in rule["match_groups"]
        )
        if not matched:
            continue
        fired_rules.append(rule["id"])
        for phrase in rule["expansions"]:
            for term in baseline.lexical_tokens(phrase):
                if term not in original_terms:
                    expanded_terms[term] = max(
                        expanded_terms.get(term, 0.0),
                        rules["synonym_term_weight"],
                    )
            fired_phrases.append(phrase)

    expansion_total = sum(expanded_terms.values())
    expansion_limit = rules["maximum_total_synonym_weight_per_query"]
    if expansion_total > expansion_limit:
        scale = expansion_limit / expansion_total
        expanded_terms = {
            term: weight * scale
            for term, weight in expanded_terms.items()
        }
    term_weights.update(expanded_terms)
    return term_weights, fired_rules, fired_phrases


def verify_expansion_evidence(documents, rules):
    documents_by_id = {
        document["doc_id"]: document for document in documents
    }
    evidence = {}

    for rule in rules["rules"]:
        for phrase in rule["expansions"]:
            normalized_phrase = baseline.normalize(phrase)
            matched_document_ids = []
            for document in documents:
                metadata = document["metadata"]
                searchable = baseline.normalize(
                    document["text"]
                    + " "
                    + " ".join(
                        str(metadata.get(field, ""))
                        for field in ("title", "document_type")
                    )
                )
                if normalized_phrase in searchable:
                    matched_document_ids.append(document["doc_id"])

            if not matched_document_ids:
                raise RuntimeError(
                    "Expansion phrase is not present in the knowledge base: "
                    + phrase
                )
            declared_evidence = [
                documents_by_id[doc_id]
                for doc_id in rule["evidence_doc_ids"]
            ]
            phrase_in_declared_evidence = any(
                normalized_phrase
                in baseline.normalize(
                    document["text"]
                    + " "
                    + " ".join(
                        str(document["metadata"].get(field, ""))
                        for field in ("title", "document_type")
                    )
                )
                for document in declared_evidence
            )
            if not phrase_in_declared_evidence:
                raise RuntimeError(
                    "Expansion phrase has no match in its declared evidence: "
                    + phrase
                )
            evidence[phrase] = matched_document_ids
    return evidence


def rank(scores):
    return sorted(
        range(len(scores)),
        key=lambda position: (-scores[position], position),
    )


def top_results(documents, scores):
    return [
        {
            "doc_id": documents[position]["doc_id"],
            "title": documents[position]["metadata"].get("title"),
            "document_type": documents[position]["metadata"].get(
                "document_type"
            ),
            "score": round(scores[position], 8),
        }
        for position in rank(scores)[:3]
    ]


def metric_summary(query_items, result_map):
    if not query_items:
        return {
            "query_count": 0,
            "recall_at_3": None,
            "mrr": None,
        }

    recalls = []
    reciprocal_ranks = []
    for query in query_items:
        relevant = set(query["expected_doc_ids"])
        found = [
            item["doc_id"]
            for item in result_map[query["id"]][:3]
        ]
        recalls.append(
            len(relevant.intersection(found)) / len(relevant)
        )
        first_relevant_rank = next(
            (
                index
                for index, doc_id in enumerate(found, start=1)
                if doc_id in relevant
            ),
            None,
        )
        reciprocal_ranks.append(
            1.0 / first_relevant_rank
            if first_relevant_rank
            else 0.0
        )
    return {
        "query_count": len(query_items),
        "recall_at_3": sum(recalls) / len(recalls),
        "mrr": sum(reciprocal_ranks) / len(reciprocal_ranks),
    }


def query_quality(query, ranked_docs):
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
        "reciprocal_rank": (
            1.0 / first_relevant_rank
            if first_relevant_rank
            else 0.0
        ),
    }


def compare_to_baseline(queries, method_results, baseline_results):
    comparisons = {}
    for method in METHODS:
        improved_mrr = []
        regressed_mrr = []
        tied_mrr = []
        improved_recall = []
        regressed_recall = []
        tied_recall = []

        for query in queries:
            if not query["direct_fit"]:
                continue
            candidate = query_quality(query, method_results[method][query["id"]])
            reference = query_quality(
                query,
                baseline_results[query["id"]]["embeddinggemma"],
            )
            if candidate["reciprocal_rank"] > reference["reciprocal_rank"]:
                improved_mrr.append(query["id"])
            elif candidate["reciprocal_rank"] < reference["reciprocal_rank"]:
                regressed_mrr.append(query["id"])
            else:
                tied_mrr.append(query["id"])

            if candidate["recall_at_3"] > reference["recall_at_3"]:
                improved_recall.append(query["id"])
            elif candidate["recall_at_3"] < reference["recall_at_3"]:
                regressed_recall.append(query["id"])
            else:
                tied_recall.append(query["id"])

        comparisons[method] = {
            "vs_embeddinggemma": {
                "mrr_improved_query_ids": improved_mrr,
                "mrr_regressed_query_ids": regressed_mrr,
                "mrr_tied_query_ids": tied_mrr,
                "recall_improved_query_ids": improved_recall,
                "recall_regressed_query_ids": regressed_recall,
                "recall_tied_query_ids": tied_recall,
            }
        }

    for method in METHODS:
        improved_mrr = []
        regressed_mrr = []
        improved_recall = []
        regressed_recall = []
        for query in queries:
            if not query["direct_fit"]:
                continue
            candidate = query_quality(query, method_results[method][query["id"]])
            reference = query_quality(
                query,
                method_results["bm25"][query["id"]],
            )
            if candidate["reciprocal_rank"] > reference["reciprocal_rank"]:
                improved_mrr.append(query["id"])
            elif candidate["reciprocal_rank"] < reference["reciprocal_rank"]:
                regressed_mrr.append(query["id"])
            if candidate["recall_at_3"] > reference["recall_at_3"]:
                improved_recall.append(query["id"])
            elif candidate["recall_at_3"] < reference["recall_at_3"]:
                regressed_recall.append(query["id"])

        comparisons[method]["vs_original_bm25"] = {
            "mrr_improved_query_ids": improved_mrr,
            "mrr_regressed_query_ids": regressed_mrr,
            "recall_improved_query_ids": improved_recall,
            "recall_regressed_query_ids": regressed_recall,
        }
    return comparisons


def find_original_bm25_failures(queries, baseline_results):
    failures = []
    for query in queries:
        if not query["direct_fit"]:
            continue
        top_three = baseline_results[query["id"]]["bm25"]
        found = {item["doc_id"] for item in top_three}
        missing = sorted(set(query["expected_doc_ids"]) - found)
        if missing:
            failures.append({
                "id": query["id"],
                "style": query["style"],
                "query": query["query"],
                "missing_expected_doc_ids": missing,
                "bm25_top3_doc_ids": [
                    item["doc_id"] for item in top_three
                ],
            })
    return failures


def main():
    if "rag" in sys.modules or "sentence_transformers" in sys.modules:
        raise RuntimeError(
            "Stage 2 must not import or load the embedding model."
        )

    documents = load_json(ROOT / "vector_embedding" / "documents.json")
    queries = load_json(QUERIES_PATH)
    previous_results = load_json(BASELINE_RESULTS_PATH)
    rules = load_json(RULES_PATH)
    expansion_evidence = verify_expansion_evidence(documents, rules)

    if len(documents) != 21 or len(queries) != 27:
        raise RuntimeError(
            "Expected the unchanged 21-document, 27-query evaluation set."
        )
    previous_queries = {
        item["id"]: item for item in previous_results["queries"]
    }
    if set(previous_queries) != {item["id"] for item in queries}:
        raise RuntimeError("The previous baseline does not cover this query set.")
    document_ids = {document["doc_id"] for document in documents}
    for query in queries:
        if not set(query["expected_doc_ids"]).issubset(document_ids):
            raise RuntimeError(
                "Unknown expected document ID for query {}.".format(
                    query["id"]
                )
            )

    process_before_indexes = baseline.process_memory()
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
    body_index, body_build = measured_build(
        lambda: baseline.BM25(body_texts)
    )
    metadata_index, metadata_build = measured_build(
        lambda: baseline.BM25(metadata_texts)
    )
    process_after_indexes = baseline.process_memory()

    method_results = {method: {} for method in METHODS}
    per_query = []
    query_time_totals = {method: 0.0 for method in METHODS}

    for query in queries:
        raw_query = query["query"]
        started = time.perf_counter()
        raw_scores = body_index.score(raw_query)
        query_time_totals["bm25"] += (
            time.perf_counter() - started
        ) * 1000.0

        started = time.perf_counter()
        synonym_weights, fired_rules, fired_phrases = make_query_weights(
            raw_query, rules
        )
        synonym_scores = weighted_bm25_scores(
            body_index,
            synonym_weights,
        )
        query_time_totals["bm25_synonym"] += (
            time.perf_counter() - started
        ) * 1000.0

        started = time.perf_counter()
        metadata_body_scores = body_index.score(raw_query)
        metadata_scores = metadata_index.score(raw_query)
        combined_metadata_scores = [
            body + METADATA_WEIGHT * metadata
            for body, metadata in zip(
                metadata_body_scores,
                metadata_scores,
            )
        ]
        query_time_totals["bm25_metadata"] += (
            time.perf_counter() - started
        ) * 1000.0

        started = time.perf_counter()
        combined_synonym_body_scores = weighted_bm25_scores(
            body_index,
            synonym_weights,
        )
        expanded_metadata_scores = weighted_bm25_scores(
            metadata_index,
            synonym_weights,
        )
        combined_synonym_metadata_scores = [
            body + METADATA_WEIGHT * metadata
            for body, metadata in zip(
                combined_synonym_body_scores,
                expanded_metadata_scores,
            )
        ]
        query_time_totals["bm25_synonym_metadata"] += (
            (time.perf_counter() - started) * 1000.0
        )

        scores_by_method = {
            "bm25": raw_scores,
            "bm25_synonym": synonym_scores,
            "bm25_metadata": combined_metadata_scores,
            "bm25_synonym_metadata": combined_synonym_metadata_scores,
        }
        output_by_method = {}
        for method, scores in scores_by_method.items():
            ranked = top_results(documents, scores)
            method_results[method][query["id"]] = ranked
            output_by_method[method] = ranked
        baseline_query = previous_queries[query["id"]]
        embedding_top3 = baseline_query["results"]["embeddinggemma"]["results"][:3]
        original_bm25_top3 = baseline_query["results"]["bm25"]["results"][:3]
        output_by_method["embeddinggemma"] = [
            {
                "doc_id": item["doc_id"],
                "title": item.get("title"),
                "document_type": item.get("document_type"),
            }
            for item in embedding_top3
        ]
        output_by_method["original_bm25_recorded"] = [
            {
                "doc_id": item["doc_id"],
                "title": item.get("title"),
                "document_type": item.get("document_type"),
            }
            for item in original_bm25_top3
        ]
        per_query.append({
            "id": query["id"],
            "category": query["category"],
            "style": query["style"],
            "query": raw_query,
            "expected_doc_ids": query["expected_doc_ids"],
            "direct_fit": query["direct_fit"],
            "synonym_rules_fired": fired_rules,
            "expanded_source_phrases": fired_phrases,
            "top3": output_by_method,
        })

    for query in queries:
        recorded = [
            item["doc_id"]
            for item in previous_queries[query["id"]]["results"]["bm25"]["results"][:3]
        ]
        reproduced = [
            item["doc_id"]
            for item in method_results["bm25"][query["id"]]
        ]
        if recorded != reproduced:
            raise RuntimeError(
                "Original BM25 ranking did not reproduce for {}.".format(
                    query["id"]
                )
            )

    direct_queries = [query for query in queries if query["direct_fit"]]
    literal_queries = [
        query for query in direct_queries if query["style"] == "literal"
    ]
    paraphrase_queries = [
        query for query in direct_queries if query["style"] == "paraphrase"
    ]
    metrics = {}
    for method in METHODS:
        metrics[method] = {
            "literal_direct_queries": metric_summary(
                literal_queries, method_results[method]
            ),
            "semantic_paraphrases": metric_summary(
                paraphrase_queries, method_results[method]
            ),
            "all_in_scope_queries": metric_summary(
                direct_queries, method_results[method]
            ),
        }

    embedding_results = {
        query["id"]: previous_queries[query["id"]]["results"][
            "embeddinggemma"
        ]["results"][:3]
        for query in queries
    }
    metrics["embeddinggemma_reference"] = {
        "literal_direct_queries": metric_summary(
            literal_queries, embedding_results
        ),
        "semantic_paraphrases": metric_summary(
            paraphrase_queries, embedding_results
        ),
        "all_in_scope_queries": metric_summary(
            direct_queries, embedding_results
        ),
    }

    baseline_results = {}
    for query in queries:
        record = previous_queries[query["id"]]["results"]
        baseline_results[query["id"]] = {
            method: record[method]["results"][:3]
            for method in BASELINE_METHODS
        }

    failures = find_original_bm25_failures(queries, baseline_results)
    diagnostic_query = next(
        query for query in queries if not query["direct_fit"]
    )
    diagnostic_results = {
        "id": diagnostic_query["id"],
        "category": diagnostic_query["category"],
        "query": diagnostic_query["query"],
        "expected_doc_ids": diagnostic_query["expected_doc_ids"],
        "note": "Out-of-scope diagnostic; excluded from all aggregate metrics.",
        "top3": {
            method: method_results[method][diagnostic_query["id"]]
            for method in METHODS
        },
        "embeddinggemma": embedding_results[diagnostic_query["id"]],
    }

    rule_bytes = len(RULES_PATH.read_bytes())
    total_queries = max(1, len(queries))
    report = {
        "test_metadata": {
            "document_count": len(documents),
            "query_count": len(queries),
            "in_scope_query_count": len(direct_queries),
            "literal_query_count": len(literal_queries),
            "paraphrase_query_count": len(paraphrase_queries),
            "out_of_scope_diagnostic_count": 1,
            "baseline_embedding_source": str(BASELINE_RESULTS_PATH.name),
            "embedding_model_loaded": False,
            "external_embedding_api_calls": 0,
            "query_set_unchanged": True,
            "metadata_weight": METADATA_WEIGHT,
            "synonym_term_weight": rules["synonym_term_weight"],
            "maximum_total_synonym_weight_per_query": rules[
                "maximum_total_synonym_weight_per_query"
            ],
        },
        "original_bm25_top3_misses": failures,
        "expansion_phrase_evidence": expansion_evidence,
        "metrics_excluding_out_of_scope_diagnostic": metrics,
        "comparisons_to_embeddinggemma_and_original_bm25":
            compare_to_baseline(queries, method_results, baseline_results),
        "out_of_scope_diagnostic": diagnostic_results,
        "resources": {
            "process_before_indexes": process_before_indexes,
            "bm25_body_index": body_build,
            "bm25_metadata_index": metadata_build,
            "process_after_indexes": process_after_indexes,
            "rules_json_bytes": rule_bytes,
            "average_query_ms": {
                method: query_time_totals[method] / total_queries
                for method in METHODS
            },
            "notes": (
                "The run does not import rag or Sentence Transformers. "
                "Python heap peaks use tracemalloc and exclude native "
                "allocations. Timings are local measurements, not Render "
                "benchmarks."
            ),
        },
        "per_query_top3": per_query,
    }
    OUTPUT_PATH.write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )

    print("results_path={}".format(OUTPUT_PATH.resolve()))
    print(
        "documents={} queries={} literal={} paraphrase={} diagnostic=1".format(
            len(documents),
            len(queries),
            len(literal_queries),
            len(paraphrase_queries),
        )
    )
    print(
        "embedding_model_loaded=False external_embedding_api_calls=0"
    )
    for method in METHODS + ("embeddinggemma_reference",):
        paraphrase = metrics[method]["semantic_paraphrases"]
        all_queries = metrics[method]["all_in_scope_queries"]
        print(
            "{} paraphrase R@3={:.4f} MRR={:.4f} "
            "all R@3={:.4f} MRR={:.4f}".format(
                method,
                paraphrase["recall_at_3"],
                paraphrase["mrr"],
                all_queries["recall_at_3"],
                all_queries["mrr"],
            )
        )
    print("original_bm25_incomplete_query_count={}".format(len(failures)))


if __name__ == "__main__":
    main()
