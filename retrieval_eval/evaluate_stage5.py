import gc
import hashlib
import json
import math
import sys
import time
import tracemalloc
import unicodedata
from collections import Counter, defaultdict
from pathlib import Path

import evaluate_stage2 as retrieval


ROOT = Path(__file__).resolve().parents[1]
EVAL_DIR = Path(__file__).resolve().parent
DOCUMENTS_PATH = ROOT / "vector_embedding" / "documents.json"
QUERIES_PATH = EVAL_DIR / "stage5_queries.json"
OUTPUT_PATH = EVAL_DIR / "results_stage5.json"
PREVIOUS_QUERY_PATHS = (
    EVAL_DIR / "queries.json",
    EVAL_DIR / "holdout_queries.json",
)

BODY_WEIGHT = 1.0
METADATA_WEIGHT = retrieval.METADATA_WEIGHT
PROFILE_TARGET_SPECIFICITY = 0.90
PROFILE_TARGET_RECALL = 0.90
POLICY_NAMES = (
    "A_fixed_top3",
    "B_top_score",
    "C_top_gap",
    "D_top_score_and_gap",
    "E_length_normalized_score",
)
PROFILE_NAMES = (
    "balanced_f1",
    "high_specificity",
    "high_recall",
)


def load_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def normalized_query(text):
    return unicodedata.normalize("NFKC", text).casefold().strip()


def validate_annotations(documents, data, previous_queries):
    calibration = data["calibration"]
    test = data["test"]
    if len(calibration) != 32:
        raise RuntimeError("Calibration split must contain 32 queries.")
    if len(test) != 50:
        raise RuntimeError("Test split must contain 50 queries.")
    if sum(bool(query["in_scope"]) for query in calibration) != 16:
        raise RuntimeError(
            "Calibration split must contain 16 in-scope queries."
        )
    if sum(not query["in_scope"] for query in calibration) != 16:
        raise RuntimeError(
            "Calibration split must contain 16 out-of-scope queries."
        )
    if sum(bool(query["in_scope"]) for query in test) != 30:
        raise RuntimeError("Test split must contain 30 in-scope queries.")
    if sum(not query["in_scope"] for query in test) != 20:
        raise RuntimeError("Test split must contain 20 out-of-scope queries.")

    required = {
        "query_id",
        "query",
        "expected_doc_ids",
        "in_scope",
        "category",
        "annotation_reason",
    }
    all_queries = calibration + test
    query_ids = [query["query_id"] for query in all_queries]
    query_texts = [normalized_query(query["query"]) for query in all_queries]
    if len(set(query_ids)) != len(query_ids):
        raise RuntimeError("Stage 5 query IDs must be unique.")
    if len(set(query_texts)) != len(query_texts):
        raise RuntimeError("Calibration and test queries must be unique.")
    previous_texts = {
        normalized_query(query["query"])
        for query in previous_queries
    }
    if previous_texts.intersection(query_texts):
        raise RuntimeError(
            "Stage 5 queries must not duplicate earlier query text."
        )

    known_docs = {document["doc_id"] for document in documents}
    for query in all_queries:
        if not required.issubset(query):
            raise RuntimeError(
                "Incomplete annotation for {}".format(query["query_id"])
            )
        if not query["annotation_reason"].strip():
            raise RuntimeError(
                "Missing annotation reason for {}".format(query["query_id"])
            )
        expected = query["expected_doc_ids"]
        if query["in_scope"]:
            if not expected or not set(expected).issubset(known_docs):
                raise RuntimeError(
                    "Invalid expected documents for {}".format(
                        query["query_id"]
                    )
                )
        elif expected:
            raise RuntimeError(
                "Out-of-scope query must have an empty expected_doc_ids: "
                + query["query_id"]
            )

    return {
        "calibration_count": len(calibration),
        "test_count": len(test),
        "calibration_in_scope": sum(
            bool(query["in_scope"]) for query in calibration
        ),
        "calibration_out_of_scope": sum(
            not query["in_scope"] for query in calibration
        ),
        "test_in_scope": sum(bool(query["in_scope"]) for query in test),
        "test_out_of_scope": sum(not query["in_scope"] for query in test),
        "unique_ids": len(set(query_ids)) == len(query_ids),
        "unique_texts": len(set(query_texts)) == len(query_texts),
        "no_exact_overlap_with_previous_queries": True,
    }


def measure_stage(factory):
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
        "elapsed_ms": elapsed_ms,
        "python_heap_peak_bytes": python_peak,
        "process_rss_before_bytes": before["rss_bytes"],
        "process_rss_after_bytes": after["rss_bytes"],
        "process_peak_rss_bytes": after["peak_rss_bytes"],
    }


def build_method_b_scores(queries, documents, body_index, metadata_index):
    records = []
    elapsed_total_ms = 0.0
    average_length = max(1.0, body_index.average_length)

    for query in queries:
        started = time.perf_counter()
        body_scores = body_index.score(query["query"])
        metadata_scores = metadata_index.score(query["query"])
        scores = [
            BODY_WEIGHT * body_score
            + METADATA_WEIGHT * metadata_score
            for body_score, metadata_score in zip(
                body_scores,
                metadata_scores,
            )
        ]
        ranked_positions = retrieval.baseline.rank_scores(scores)[:3]
        elapsed_total_ms += (time.perf_counter() - started) * 1000.0

        top3 = []
        for position in ranked_positions:
            length = body_index.lengths[position]
            normalized_score = scores[position] / math.sqrt(
                max(1.0, length) / average_length
            )
            top3.append({
                "doc_id": documents[position]["doc_id"],
                "title": documents[position]["metadata"].get("title"),
                "document_type": documents[position]["metadata"].get(
                    "document_type"
                ),
                "score": scores[position],
                "document_token_length": length,
                "length_normalized_score": normalized_score,
            })

        top_score = top3[0]["score"]
        second_score = top3[1]["score"] if len(top3) > 1 else 0.0
        records.append({
            "query_id": query["query_id"],
            "in_scope": bool(query["in_scope"]),
            "category": query["category"],
            "expected_doc_ids": query["expected_doc_ids"],
            "top3": top3,
            "top_score": top_score,
            "top_gap": top_score - second_score,
            "length_normalized_top_score": (
                top3[0]["length_normalized_score"]
            ),
            "unique_query_term_count": len(
                set(retrieval.baseline.lexical_tokens(query["query"]))
            ),
        })

    return records, elapsed_total_ms / max(1, len(queries))


def confusion_metrics(records, accepted):
    tp = fp = tn = fn = 0
    for record in records:
        is_accepted = accepted[record["query_id"]]
        if record["in_scope"] and is_accepted:
            tp += 1
        elif record["in_scope"]:
            fn += 1
        elif is_accepted:
            fp += 1
        else:
            tn += 1

    precision = tp / (tp + fp) if tp + fp else 0.0
    recall = tp / (tp + fn) if tp + fn else 0.0
    f1 = (
        2.0 * precision * recall / (precision + recall)
        if precision + recall else 0.0
    )
    in_count = tp + fn
    out_count = tn + fp
    return {
        "confusion_matrix": {
            "true_positive_in_scope_accepted": tp,
            "false_positive_out_of_scope_accepted": fp,
            "true_negative_out_of_scope_rejected": tn,
            "false_negative_in_scope_rejected": fn,
        },
        "precision": precision,
        "recall": recall,
        "f1": f1,
        "accuracy": (
            (tp + tn) / len(records) if records else None
        ),
        "correct_rejection_rate": tn / out_count if out_count else None,
        "false_accept_rate": fp / out_count if out_count else None,
        "false_rejection_rate": fn / in_count if in_count else None,
    }


def retrieval_metrics(
    records,
    returned_doc_ids,
    raw_top3_doc_ids,
    cutoff=3,
):
    in_scope = [record for record in records if record["in_scope"]]
    if not in_scope:
        return {
            "query_count": 0,
            "recall_at_{}".format(cutoff): None,
            "mrr": None,
            "any_relevant_document_rate": None,
        }

    recall_values = []
    reciprocal_ranks = []
    returned_relevant = 0
    returned_total = 0
    irrelevant_total = 0
    raw_hits = 0
    gated_hits = 0
    returned_counts = []
    for record in in_scope:
        expected = set(record["expected_doc_ids"])
        returned = returned_doc_ids[record["query_id"]]
        raw = raw_top3_doc_ids[record["query_id"]]
        found = [doc_id for doc_id in returned if doc_id in expected]
        recall_values.append(len(found) / len(expected))
        first_rank = next(
            (
                rank for rank, doc_id in enumerate(returned, start=1)
                if doc_id in expected
            ),
            None,
        )
        reciprocal_ranks.append(1.0 / first_rank if first_rank else 0.0)
        returned_relevant += len(found)
        returned_total += len(returned)
        irrelevant_total += sum(doc_id not in expected for doc_id in returned)
        raw_hits += bool(expected.intersection(raw))
        gated_hits += bool(expected.intersection(returned))
        returned_counts.append(len(returned))

    return {
        "query_count": len(in_scope),
        "recall_at_{}".format(cutoff): (
            sum(recall_values) / len(recall_values)
        ),
        "mrr": sum(reciprocal_ranks) / len(reciprocal_ranks),
        "raw_top3_any_relevant_rate": raw_hits / len(in_scope),
        "returned_any_relevant_rate": gated_hits / len(in_scope),
        "returned_document_precision": (
            returned_relevant / returned_total if returned_total else 0.0
        ),
        "returned_document_count": returned_total,
        "irrelevant_returned_document_count": irrelevant_total,
        "average_documents_returned_per_in_scope_query": (
            sum(returned_counts) / len(returned_counts)
        ),
    }


def evaluate_policy(records, accepted):
    returned = {}
    raw = {}
    for record in records:
        query_id = record["query_id"]
        raw[query_id] = [item["doc_id"] for item in record["top3"]]
        returned[query_id] = (
            raw[query_id] if accepted[query_id] else []
        )
    wrong_accepts = [
        record["query_id"]
        for record in records
        if not record["in_scope"] and accepted[record["query_id"]]
    ]
    wrong_rejections = [
        record["query_id"]
        for record in records
        if record["in_scope"] and not accepted[record["query_id"]]
    ]
    return {
        "classification": confusion_metrics(records, accepted),
        "in_scope_retrieval": retrieval_metrics(records, returned, raw),
        "error_query_ids": {
            "false_accepts": wrong_accepts,
            "false_rejections": wrong_rejections,
        },
    }


def candidate_thresholds(values):
    unique = sorted(set(float(value) for value in values))
    if not unique:
        return [0.0]
    return [
        math.nextafter(unique[0], -math.inf),
        *unique,
        math.nextafter(unique[-1], math.inf),
    ]


def binary_metrics(records, predictions, label_key="in_scope"):
    tp = fp = tn = fn = 0
    for record, prediction in zip(records, predictions):
        label = bool(record[label_key])
        if label and prediction:
            tp += 1
        elif label:
            fn += 1
        elif prediction:
            fp += 1
        else:
            tn += 1
    precision = tp / (tp + fp) if tp + fp else 0.0
    recall = tp / (tp + fn) if tp + fn else 0.0
    specificity = tn / (tn + fp) if tn + fp else 0.0
    f1 = (
        2.0 * precision * recall / (precision + recall)
        if precision + recall else 0.0
    )
    accuracy = (tp + tn) / len(records) if records else 0.0
    return {
        "tp": tp,
        "fp": fp,
        "tn": tn,
        "fn": fn,
        "precision": precision,
        "recall": recall,
        "specificity": specificity,
        "f1": f1,
        "accuracy": accuracy,
    }


def choose_profile(candidates):
    balanced = max(
        candidates,
        key=lambda item: (
            item["metrics"]["f1"],
            item["metrics"]["accuracy"],
            item["metrics"]["specificity"],
            item["tie_key"],
        ),
    )

    high_specificity_candidates = [
        item for item in candidates
        if item["metrics"]["specificity"] >= PROFILE_TARGET_SPECIFICITY
    ]
    high_specificity = max(
        high_specificity_candidates,
        key=lambda item: (
            item["metrics"]["recall"],
            item["metrics"]["precision"],
            item["metrics"]["f1"],
            item["tie_key"],
        ),
    )

    high_recall_candidates = [
        item for item in candidates
        if item["metrics"]["recall"] >= PROFILE_TARGET_RECALL
    ]
    high_recall = max(
        high_recall_candidates,
        key=lambda item: (
            item["metrics"]["specificity"],
            item["metrics"]["precision"],
            item["metrics"]["f1"],
            item["tie_key"],
        ),
    )
    return {
        "balanced_f1": balanced,
        "high_specificity": high_specificity,
        "high_recall": high_recall,
    }


def fit_scalar_profiles(records, feature):
    candidates = []
    values = [record[feature] for record in records]
    for threshold in candidate_thresholds(values):
        predictions = [
            record[feature] >= threshold for record in records
        ]
        candidates.append({
            "threshold": threshold,
            "metrics": binary_metrics(records, predictions),
            "tie_key": (threshold,),
        })
    return choose_profile(candidates)


def fit_score_and_gap_profiles(records):
    score_thresholds = candidate_thresholds(
        [record["top_score"] for record in records]
    )
    gap_thresholds = candidate_thresholds(
        [record["top_gap"] for record in records]
    )
    candidates = []
    for score_threshold in score_thresholds:
        for gap_threshold in gap_thresholds:
            predictions = [
                record["top_score"] >= score_threshold
                and record["top_gap"] >= gap_threshold
                for record in records
            ]
            candidates.append({
                "thresholds": {
                    "top_score": score_threshold,
                    "top_gap": gap_threshold,
                },
                "metrics": binary_metrics(records, predictions),
                "tie_key": (score_threshold, gap_threshold),
            })
    return choose_profile(candidates), {
        "score_threshold_candidate_count": len(score_thresholds),
        "gap_threshold_candidate_count": len(gap_thresholds),
        "threshold_pair_count": len(candidates),
    }


def serialize_profiles(profiles):
    serialized = {}
    for name, result in profiles.items():
        serialized[name] = {
            key: value
            for key, value in result.items()
            if key != "tie_key"
        }
    return serialized


def fit_document_threshold(calibration_records):
    candidates = []
    document_candidates = []
    for record in calibration_records:
        expected = set(record["expected_doc_ids"])
        for item in record["top3"]:
            document_candidates.append({
                "score": item["score"],
                "is_relevant": item["doc_id"] in expected,
                "in_scope": item["doc_id"] in expected,
            })

    values = [item["score"] for item in document_candidates]
    for threshold in candidate_thresholds(values):
        predictions = [
            item["score"] >= threshold for item in document_candidates
        ]
        candidates.append({
            "threshold": threshold,
            "metrics": binary_metrics(
                document_candidates,
                predictions,
                label_key="is_relevant",
            ),
            "tie_key": (threshold,),
        })
    chosen = max(
        candidates,
        key=lambda item: (
            item["metrics"]["f1"],
            item["metrics"]["accuracy"],
            item["metrics"]["specificity"],
            item["tie_key"],
        ),
    )
    return {
        "threshold": chosen["threshold"],
        "calibration_metrics": chosen["metrics"],
        "candidate_document_count": len(document_candidates),
        "candidate_relevant_count": sum(
            item["is_relevant"] for item in document_candidates
        ),
        "candidate_irrelevant_count": sum(
            not item["is_relevant"] for item in document_candidates
        ),
        "selection_rule": (
            "Among calibration Top-3 document candidates, select the score "
            "threshold maximizing document-level F1; ties use accuracy, "
            "specificity, then the higher threshold."
        ),
    }


def fit_all_thresholds(calibration_records):
    profiles = {
        "B_top_score": fit_scalar_profiles(
            calibration_records,
            "top_score",
        ),
        "C_top_gap": fit_scalar_profiles(
            calibration_records,
            "top_gap",
        ),
        "E_length_normalized_score": fit_scalar_profiles(
            calibration_records,
            "length_normalized_top_score",
        ),
    }
    profiles["D_top_score_and_gap"], pair_counts = (
        fit_score_and_gap_profiles(calibration_records)
    )
    return {
        "query_level": {
            method: serialize_profiles(method_profiles)
            for method, method_profiles in profiles.items()
        },
        "D_candidate_search": pair_counts,
        "dynamic_document_count": fit_document_threshold(
            calibration_records
        ),
        "selection_profiles": {
            "balanced_f1": (
                "Maximize calibration F1; ties maximize accuracy, "
                "specificity, then prefer stricter threshold(s)."
            ),
            "high_specificity": (
                "Among calibration thresholds with specificity >= {:.2f}, "
                "maximize recall, then precision and F1.".format(
                    PROFILE_TARGET_SPECIFICITY
                )
            ),
            "high_recall": (
                "Among calibration thresholds with recall >= {:.2f}, "
                "maximize specificity, then precision and F1.".format(
                    PROFILE_TARGET_RECALL
                )
            ),
        },
    }


def accepted_for(method, profile_name, record, thresholds):
    if method == "A_fixed_top3":
        return True
    threshold = thresholds["query_level"][method][profile_name]
    if method in ("B_top_score", "E_length_normalized_score"):
        feature = (
            "top_score"
            if method == "B_top_score"
            else "length_normalized_top_score"
        )
        return record[feature] >= threshold["threshold"]
    if method == "C_top_gap":
        return record["top_gap"] >= threshold["threshold"]
    if method == "D_top_score_and_gap":
        pair = threshold["thresholds"]
        return (
            record["top_score"] >= pair["top_score"]
            and record["top_gap"] >= pair["top_gap"]
        )
    raise ValueError("Unknown decision method: " + method)


def per_query_decisions(records, thresholds):
    output = []
    for record in records:
        top3_ids = [item["doc_id"] for item in record["top3"]]
        policy_results = {}
        for method in POLICY_NAMES:
            if method == "A_fixed_top3":
                accepted = True
                profile_results = {
                    "always_accept": {
                        "accepted": True,
                        "returned_doc_ids": top3_ids,
                    }
                }
            else:
                profile_results = {}
                for profile_name in PROFILE_NAMES:
                    accepted = accepted_for(
                        method,
                        profile_name,
                        record,
                        thresholds,
                    )
                    profile_results[profile_name] = {
                        "accepted": accepted,
                        "returned_doc_ids": top3_ids if accepted else [],
                    }
            policy_results[method] = profile_results

        dynamic_threshold = thresholds["dynamic_document_count"]["threshold"]
        dynamic_ids = [
            item["doc_id"]
            for item in record["top3"]
            if item["score"] >= dynamic_threshold
        ]
        fixed_k = {
            "top1": top3_ids[:1],
            "top2": top3_ids[:2],
            "top3": top3_ids[:3],
        }
        output.append({
            **record,
            "decisions": policy_results,
            "fixed_k_returned_doc_ids": fixed_k,
            "dynamic_0_to_3": {
                "document_score_threshold": dynamic_threshold,
                "accepted": bool(dynamic_ids),
                "result_count": len(dynamic_ids),
                "returned_doc_ids": dynamic_ids,
            },
        })
    return output


def decisions_map(per_query, method, profile):
    accepted = {}
    returned = {}
    for record in per_query:
        decision = record["decisions"][method][profile]
        accepted[record["query_id"]] = decision["accepted"]
        returned[record["query_id"]] = decision["returned_doc_ids"]
    return accepted, returned


def policy_summary(records, accepted, returned, cutoff=3):
    raw = {
        record["query_id"]: [item["doc_id"] for item in record["top3"]]
        for record in records
    }
    base = evaluate_policy(records, accepted)
    base["in_scope_retrieval"] = retrieval_metrics(
        records,
        returned,
        raw,
        cutoff=cutoff,
    )
    base["returned_document_count"] = sum(
        len(returned[record["query_id"]]) for record in records
    )
    base["irrelevant_returned_document_count"] = sum(
        doc_id not in set(record["expected_doc_ids"])
        for record in records
        for doc_id in returned[record["query_id"]]
    )
    return base


def evaluation_summaries(records, per_query):
    summaries = {}
    categories = defaultdict(list)
    for record in records:
        categories[record["category"]].append(record)

    for method in POLICY_NAMES:
        profiles = (
            ("always_accept",)
            if method == "A_fixed_top3"
            else PROFILE_NAMES
        )
        summaries[method] = {}
        for profile in profiles:
            accepted, returned = decisions_map(
                per_query,
                method,
                profile,
            )
            summaries[method][profile] = {
                "overall": policy_summary(records, accepted, returned),
                "by_category": {},
            }
            for category, group in sorted(categories.items()):
                category_ids = {row["query_id"] for row in group}
                category_per_query = [
                    row for row in per_query
                    if row["query_id"] in category_ids
                ]
                category_accepted, category_returned = decisions_map(
                    category_per_query,
                    method,
                    profile,
                )
                summaries[method][profile]["by_category"][category] = (
                    policy_summary(
                        category_per_query,
                        category_accepted,
                        category_returned,
                    )
                )
    return summaries


def fixed_k_and_dynamic_metrics(records, per_query):
    by_id = {record["query_id"]: record for record in per_query}
    output = {}
    for name in ("top1", "top2", "top3"):
        accepted = {record["query_id"]: True for record in records}
        returned = {
            record["query_id"]: by_id[record["query_id"]][
                "fixed_k_returned_doc_ids"
            ][name]
            for record in records
        }
        output["fixed_" + name] = policy_summary(
            records,
            accepted,
            returned,
            cutoff=int(name[-1]),
        )

    accepted = {
        record["query_id"]: bool(
            by_id[record["query_id"]]["dynamic_0_to_3"]["accepted"]
        )
        for record in records
    }
    returned = {
        record["query_id"]: by_id[record["query_id"]][
            "dynamic_0_to_3"
        ]["returned_doc_ids"]
        for record in records
    }
    output["dynamic_0_to_3"] = policy_summary(
        records,
        accepted,
        returned,
    )
    output["dynamic_result_count_distribution"] = dict(
        sorted(
            Counter(
                len(returned[record["query_id"]])
                for record in records
            ).items()
        )
    )
    return output


def main():
    if "rag" in sys.modules or "sentence_transformers" in sys.modules:
        raise RuntimeError("Stage 5 must not load an embedding model.")

    documents = load_json(DOCUMENTS_PATH)
    query_data = load_json(QUERIES_PATH)
    previous_queries = [
        query
        for path in PREVIOUS_QUERY_PATHS
        for query in load_json(path)
    ]
    split_validation = validate_annotations(
        documents,
        query_data,
        previous_queries,
    )
    annotation_hash = hashlib.sha256(
        QUERIES_PATH.read_bytes()
    ).hexdigest()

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
    process_before_index = retrieval.baseline.process_memory()

    def build_indices():
        return (
            retrieval.baseline.BM25(body_texts),
            retrieval.baseline.BM25(metadata_texts),
        )

    (body_index, metadata_index), index_measurement = measure_stage(
        build_indices
    )
    process_after_index = retrieval.baseline.process_memory()

    calibration_queries = query_data["calibration"]
    test_queries = query_data["test"]

    def score_calibration():
        return build_method_b_scores(
            calibration_queries,
            documents,
            body_index,
            metadata_index,
        )

    (
        (calibration_records, calibration_query_ms),
        calibration_measurement,
    ) = measure_stage(
        score_calibration
    )

    def calibrate():
        return fit_all_thresholds(calibration_records)

    thresholds, threshold_measurement = measure_stage(calibrate)

    def score_test():
        return build_method_b_scores(
            test_queries,
            documents,
            body_index,
            metadata_index,
        )

    (
        (test_records, test_query_ms),
        test_evaluation_measurement,
    ) = measure_stage(score_test)

    calibration_per_query = per_query_decisions(
        calibration_records,
        thresholds,
    )
    test_per_query = per_query_decisions(test_records, thresholds)

    calibration_metrics = evaluation_summaries(
        calibration_records,
        calibration_per_query,
    )
    test_metrics = evaluation_summaries(test_records, test_per_query)
    calibration_k_metrics = fixed_k_and_dynamic_metrics(
        calibration_records,
        calibration_per_query,
    )
    test_k_metrics = fixed_k_and_dynamic_metrics(
        test_records,
        test_per_query,
    )

    output = {
        "test_metadata": {
            "document_count": len(documents),
            "calibration_query_count": len(calibration_queries),
            "test_query_count": len(test_queries),
            "embedding_model_loaded": False,
            "external_api_calls": 0,
            "groq_api_calls": 0,
            "additional_dependencies": [],
            "annotation_created_before_retrieval": True,
            "annotation_sha256": annotation_hash,
            "split_validation": split_validation,
            "old_results_used_for_threshold_selection": False,
            "test_results_used_for_threshold_selection": False,
            "score_is_probability": False,
            "retriever": (
                "Method B: original document-text BM25 plus "
                "{:.2f} times BM25 over existing title and document_type "
                "metadata.".format(METADATA_WEIGHT)
            ),
            "normalization_definition": (
                "Top BM25+metadata score divided by the square root of "
                "top-document token length / mean body token length. BM25 "
                "already includes length normalization; this is deliberately "
                "evaluated as a separate heuristic, not as a probability."
            ),
        },
        "threshold_calibration": {
            "calibration_split_only": True,
            "calibration_split_size": len(calibration_queries),
            "test_split_size": len(test_queries),
            "profile_selection": thresholds["selection_profiles"],
            "query_level_thresholds": thresholds["query_level"],
            "D_candidate_search": thresholds["D_candidate_search"],
            "dynamic_document_count": thresholds[
                "dynamic_document_count"
            ],
        },
        "metrics": {
            "calibration": {
                "query_level_policies": calibration_metrics,
                "result_count_policies": calibration_k_metrics,
            },
            "test": {
                "query_level_policies": test_metrics,
                "result_count_policies": test_k_metrics,
            },
        },
        "per_query": {
            "calibration": calibration_per_query,
            "test": test_per_query,
        },
        "resources": {
            "index_build": index_measurement,
            "process_before_index": process_before_index,
            "process_after_index": process_after_index,
            "index_components": {
                "body_document_count": len(body_texts),
                "metadata_document_count": len(metadata_texts),
                "body_token_count": sum(body_index.lengths),
                "metadata_token_count": sum(metadata_index.lengths),
                "note": (
                    "tracemalloc peak for building both BM25 indexes is "
                    "recorded above; index token counts are provided to "
                    "distinguish index size from later threshold/evaluation "
                    "overhead."
                ),
            },
            "calibration_scoring": {
                "average_query_ms": calibration_query_ms,
                **calibration_measurement,
            },
            "threshold_calibration_processing": threshold_measurement,
            "test_scoring": {
                "average_query_ms": test_query_ms,
                **test_evaluation_measurement,
            },
            "notes": (
                "Local Windows process measurements; RSS/peak RSS are not "
                "Render benchmarks. No native-heavy or external model was "
                "loaded."
            ),
        },
        "limitations_and_recommendations": [
            (
                "The calibration split has only 16 in-scope and 16 "
                "out-of-scope queries; selected thresholds are provisional."
            ),
            (
                "BM25 scores and score gaps depend on corpus and query "
                "length and are not calibrated probabilities."
            ),
            (
                "The test split is evaluated once with frozen thresholds; "
                "do not adjust thresholds from its errors and report the "
                "same test as independent."
            ),
            (
                "A threshold can reject out-of-scope queries but also reject "
                "valid paraphrases; retain a user-facing fallback for "
                "low-score queries rather than claiming certainty."
            ),
            (
                "Evaluate on additional independently annotated queries "
                "before formal integration or treating rejection as a "
                "safety boundary."
            ),
        ],
    }
    OUTPUT_PATH.write_text(
        json.dumps(output, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )

    print("results_path={}".format(OUTPUT_PATH.resolve()))
    print(
        "calibration={} (in={}, out={}) test={} (in={}, out={})".format(
            len(calibration_queries),
            split_validation["calibration_in_scope"],
            split_validation["calibration_out_of_scope"],
            len(test_queries),
            split_validation["test_in_scope"],
            split_validation["test_out_of_scope"],
        )
    )
    print("embedding_model_loaded=false external_api_calls=0")
    for method in POLICY_NAMES:
        profiles = (
            ("always_accept",)
            if method == "A_fixed_top3"
            else PROFILE_NAMES
        )
        for profile in profiles:
            summary = test_metrics[method][profile]["overall"]
            classifier = summary["classification"]
            retrieval_result = summary["in_scope_retrieval"]
            print(
                "{}:{} precision={:.4f} recall={:.4f} f1={:.4f} "
                "FAR={} FRR={} retrieval_R@3={} MRR={}".format(
                    method,
                    profile,
                    classifier["precision"],
                    classifier["recall"],
                    classifier["f1"],
                    classifier["false_accept_rate"],
                    classifier["false_rejection_rate"],
                    retrieval_result["recall_at_3"],
                    retrieval_result["mrr"],
                )
            )


if __name__ == "__main__":
    main()
