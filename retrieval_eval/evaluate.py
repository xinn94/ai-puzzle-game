import gc
import json
import math
import os
import re
import sys
import time
import tracemalloc
import unicodedata
from collections import Counter
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
EVAL_DIR = Path(__file__).resolve().parent
MODEL_ID = "google/embeddinggemma-2"
MODEL_REVISION = "f9972ac22e696a105c482202646979e33e4b5a1e"
RESULTS_PATH = EVAL_DIR / "results.json"

os.environ["HF_HUB_OFFLINE"] = "1"
os.environ["TRANSFORMERS_OFFLINE"] = "1"
sys.path.insert(0, str(ROOT))

CJK_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]+")
TOKEN_RE = re.compile(r"[a-z0-9]+|[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]+")

EXPANSION_GROUPS = (
    (
        ("字母密碼", "密碼", "密文", "暗號", "解碼", "解密", "加密", "凱薩", "凱撒", "rot13", "維吉尼亞", "金鑰", "密鑰"),
        ("英文字母", "字母對應", "位移", "明文", "密文", "凱薩密碼", "阿特巴希", "維吉尼亞密碼", "ROT13", "解密"),
    ),
    (
        ("數字推理", "數列", "序列", "下一項", "數字規律", "公差", "公比", "等差", "等比", "遞迴", "平方數", "立方數"),
        ("數字推理", "數列規律", "等差數列", "等比數列", "平方", "立方", "遞迴數列", "交錯數列", "差值", "倍數"),
    ),
    (
        ("字詞推理", "文字推理", "同義詞", "反義詞", "諧音", "雙關", "海龜湯", "射覆", "情境推理", "拆字"),
        ("字詞推理", "字義聯想", "同義詞", "反義詞", "同音", "雙關語", "字詞拆解", "情境推理", "海龜湯", "射覆"),
    ),
    (
        ("邏輯推理", "條件推理", "排除法", "真假話", "排列", "先後次序", "順序", "集合分類", "唯一解"),
        ("邏輯推理", "條件", "線索排除", "真假話推理", "人物位置", "順序關係", "集合分類", "條件組合", "唯一答案"),
    ),
    (
        ("難度", "簡單", "普通", "中等", "困難", "專家", "自適應", "動態調整", "解題步驟"),
        ("難度分級", "推理步驟", "線索整合", "簡單", "普通", "困難", "專家", "自適應難度", "逐級調整"),
    ),
    (
        ("提示", "答案判定", "可接受答案", "合理答案", "海龜湯互動", "解析"),
        ("方向提示", "方法提示", "分階段提示", "答案判定", "部分正確", "合理但非標準答案", "解題解析"),
    ),
    (
        ("題目品質", "生成品質", "可解性", "一致性", "唯一性", "答案洩漏", "無用線索", "品質驗證"),
        ("題目驗證", "可解性", "條件一致", "答案唯一", "線索有效", "答案洩漏", "清晰度", "公平性"),
    ),
    (
        ("遊戲流程", "闖關", "跳過", "內容警告", "分數", "計分", "完成紀錄", "遊戲結果"),
        ("遊戲流程", "關卡", "題目提醒", "跳過規則", "不扣分", "答題判定", "遊戲紀錄", "成績呈現"),
    ),
    (
        ("圖形", "圖案", "符號", "視覺", "形狀變化"),
        ("符號規律", "圖案序列", "分類推理", "交錯數列", "數字規律"),
    ),
)


def process_memory():
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes

        class MemoryCounters(ctypes.Structure):
            _fields_ = [
                ("cb", wintypes.DWORD),
                ("PageFaultCount", wintypes.DWORD),
                ("PeakWorkingSetSize", ctypes.c_size_t),
                ("WorkingSetSize", ctypes.c_size_t),
                ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                ("PagefileUsage", ctypes.c_size_t),
                ("PeakPagefileUsage", ctypes.c_size_t),
                ("PrivateUsage", ctypes.c_size_t),
            ]

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        psapi = ctypes.WinDLL("psapi", use_last_error=True)
        kernel32.GetCurrentProcess.restype = wintypes.HANDLE
        psapi.GetProcessMemoryInfo.argtypes = [
            wintypes.HANDLE,
            ctypes.POINTER(MemoryCounters),
            wintypes.DWORD,
        ]
        psapi.GetProcessMemoryInfo.restype = wintypes.BOOL

        counters = MemoryCounters()
        counters.cb = ctypes.sizeof(counters)
        handle = kernel32.GetCurrentProcess()
        ok = psapi.GetProcessMemoryInfo(
            handle,
            ctypes.byref(counters),
            counters.cb
        )
        if ok:
            return {
                "rss_bytes": int(counters.WorkingSetSize),
                "peak_rss_bytes": int(counters.PeakWorkingSetSize),
                "private_bytes": int(counters.PrivateUsage),
            }
    else:
        status = Path("/proc/self/status")
        if status.exists():
            values = {}
            for line in status.read_text(encoding="ascii").splitlines():
                if line.startswith(("VmRSS:", "VmHWM:")):
                    name, amount, _unit = line.split()
                    values[name[:-1]] = int(amount) * 1024
            return {
                "rss_bytes": values.get("VmRSS"),
                "peak_rss_bytes": values.get("VmHWM"),
                "private_bytes": None,
            }
    return {"rss_bytes": None, "peak_rss_bytes": None, "private_bytes": None}


def load_local_model_cache_check():
    from huggingface_hub import try_to_load_from_cache

    required = ("modules.json", "config.json", "model.safetensors")
    missing = [
        filename for filename in required
        if not isinstance(
            try_to_load_from_cache(
                MODEL_ID,
                filename,
                revision=MODEL_REVISION
            ),
            str
        )
    ]
    if missing:
        raise RuntimeError(
            "本機缺少基準模型快取檔案，為避免網路下載已停止："
            + ", ".join(missing)
        )


def normalize(text):
    return unicodedata.normalize("NFKC", text).casefold()


def split_text(text):
    return TOKEN_RE.findall(normalize(text))


def lexical_tokens(text):
    tokens = []
    for piece in split_text(text):
        if CJK_RE.fullmatch(piece):
            if len(piece) == 1:
                tokens.append(piece)
            for size in (2, 3):
                tokens.extend(
                    piece[start:start + size]
                    for start in range(max(0, len(piece) - size + 1))
                )
        else:
            tokens.append(piece)
    return tokens


def character_ngrams(text):
    tokens = []
    for piece in split_text(text):
        if len(piece) == 1:
            tokens.append(piece)
        for size in (2, 3, 4):
            tokens.extend(
                piece[start:start + size]
                for start in range(max(0, len(piece) - size + 1))
            )
    return tokens


class BM25:
    def __init__(self, documents):
        self.tokens = [lexical_tokens(text) for text in documents]
        self.lengths = [len(tokens) for tokens in self.tokens]
        self.average_length = sum(self.lengths) / max(1, len(self.lengths))
        self.document_frequency = Counter(
            term for tokens in self.tokens for term in set(tokens)
        )
        self.k1 = 1.5
        self.b = 0.75

    def score(self, query):
        query_terms = set(lexical_tokens(query))
        count = len(self.tokens)
        scores = [0.0] * count
        for term in query_terms:
            df = self.document_frequency.get(term, 0)
            if not df:
                continue
            inverse_frequency = math.log(
                1.0 + (count - df + 0.5) / (df + 0.5)
            )
            for position, tokens in enumerate(self.tokens):
                term_frequency = tokens.count(term)
                if not term_frequency:
                    continue
                length_factor = self.k1 * (
                    1.0 - self.b
                    + self.b * self.lengths[position] / max(1.0, self.average_length)
                )
                scores[position] += inverse_frequency * (
                    term_frequency * (self.k1 + 1.0)
                    / (term_frequency + length_factor)
                )
        return scores


class Tfidf:
    def __init__(self, documents, tokenizer):
        self.tokenizer = tokenizer
        self.document_terms = [
            Counter(tokenizer(text)) for text in documents
        ]
        self.document_frequency = Counter(
            term
            for terms in self.document_terms
            for term in terms
        )
        self.document_count = len(documents)
        self.document_vectors = [
            self._weighted_vector(terms) for terms in self.document_terms
        ]
        self.document_norms = [
            math.sqrt(sum(value * value for value in vector.values()))
            for vector in self.document_vectors
        ]

    def _idf(self, term):
        return math.log(
            (self.document_count + 1.0)
            / (self.document_frequency.get(term, 0) + 1.0)
        ) + 1.0

    def _weighted_vector(self, terms):
        return {
            term: (1.0 + math.log(count)) * self._idf(term)
            for term, count in terms.items()
        }

    def score(self, query):
        query_vector = self._weighted_vector(Counter(self.tokenizer(query)))
        query_norm = math.sqrt(
            sum(value * value for value in query_vector.values())
        )
        if not query_norm:
            return [0.0] * self.document_count
        scores = []
        for vector, document_norm in zip(
            self.document_vectors,
            self.document_norms
        ):
            dot_product = sum(
                value * vector.get(term, 0.0)
                for term, value in query_vector.items()
            )
            scores.append(
                dot_product / (query_norm * document_norm)
                if document_norm else 0.0
            )
        return scores


def expand_query(query):
    normalized = normalize(query)
    additions = []
    for triggers, expansions in EXPANSION_GROUPS:
        if any(normalize(trigger) in normalized for trigger in triggers):
            additions.extend(expansions)
    return query + " " + " ".join(dict.fromkeys(additions))


def rank_scores(scores):
    return sorted(
        range(len(scores)),
        key=lambda position: (-scores[position], position)
    )


def reciprocal_rank_fusion(rankings, document_count, constant=60):
    scores = [0.0] * document_count
    for ranking in rankings:
        for rank, position in enumerate(ranking, start=1):
            scores[position] += 1.0 / (constant + rank)
    return scores


def metric_summary(query_results, method):
    selected = [
        item for item in query_results
        if item["direct_fit"]
    ]
    if not selected:
        return {"query_count": 0, "recall_at_3": None, "mrr": None}
    recalls = []
    reciprocal_ranks = []
    for item in selected:
        relevant = set(item["expected_doc_ids"])
        found = [
            result["doc_id"]
            for result in item["results"][method]["results"][:3]
        ]
        recalls.append(len(relevant.intersection(found)) / len(relevant))
        first_rank = next(
            (rank for rank, doc_id in enumerate(found, start=1) if doc_id in relevant),
            None
        )
        reciprocal_ranks.append(1.0 / first_rank if first_rank else 0.0)
    return {
        "query_count": len(selected),
        "recall_at_3": sum(recalls) / len(recalls),
        "mrr": sum(reciprocal_ranks) / len(reciprocal_ranks),
    }


def metric_summary_all(query_results, method):
    recalls = []
    reciprocal_ranks = []
    for item in query_results:
        relevant = set(item["expected_doc_ids"])
        found = [
            result["doc_id"]
            for result in item["results"][method]["results"][:3]
        ]
        recalls.append(len(relevant.intersection(found)) / len(relevant))
        first_rank = next(
            (rank for rank, doc_id in enumerate(found, start=1) if doc_id in relevant),
            None
        )
        reciprocal_ranks.append(1.0 / first_rank if first_rank else 0.0)
    return {
        "query_count": len(query_results),
        "recall_at_3": sum(recalls) / len(recalls),
        "mrr": sum(reciprocal_ranks) / len(reciprocal_ranks),
    }


def build_with_measurement(name, factory):
    gc.collect()
    before_memory = process_memory()
    tracemalloc.start()
    started = time.perf_counter()
    value = factory()
    elapsed_ms = (time.perf_counter() - started) * 1000.0
    _current, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    after_memory = process_memory()
    return value, {
        "build_ms": elapsed_ms,
        "python_heap_peak_bytes": peak,
        "process_rss_after_bytes": after_memory["rss_bytes"],
        "process_rss_before_bytes": before_memory["rss_bytes"],
    }


def make_result(documents_by_id, scores, elapsed_ms):
    ranking = rank_scores(scores)
    return {
        "results": [
            {
                "doc_id": documents_by_id[position]["doc_id"],
                "title": documents_by_id[position]["metadata"].get("title"),
                "document_type": documents_by_id[position]["metadata"].get("document_type"),
                "score": scores[position],
                "excerpt": documents_by_id[position]["text"][:240].replace("\n", " "),
            }
            for position in ranking[:3]
        ],
        "query_ms": elapsed_ms,
    }


def main():
    documents = json.loads(
        (ROOT / "vector_embedding" / "documents.json").read_text(encoding="utf-8")
    )
    queries = json.loads(
        (EVAL_DIR / "queries.json").read_text(encoding="utf-8")
    )
    doc_ids = [document["doc_id"] for document in documents]
    ids_path = ROOT / "vector_embedding" / "index_doc_ids.json"
    index_doc_ids = json.loads(ids_path.read_text(encoding="utf-8"))
    if len(documents) != 21 or doc_ids != index_doc_ids:
        raise RuntimeError("知識庫文件數量或順序與現有索引 ID 不一致。")
    for item in queries:
        if not item["expected_doc_ids"] or not set(item["expected_doc_ids"]).issubset(doc_ids):
            raise RuntimeError("查詢 {} 的人工標籤包含未知文件。".format(item["id"]))

    inventory = []
    for document in documents:
        metadata = document["metadata"]
        headings = [
            line.strip()
            for line in document["text"].splitlines()
            if line.strip().startswith("#")
        ]
        inventory.append({
            "doc_id": document["doc_id"],
            "title": metadata.get("title"),
            "document_type": metadata.get("document_type"),
            "parent_doc_id": metadata.get("parent_doc_id"),
            "chunk_number": metadata.get("chunk_number"),
            "text_chars": len(document["text"]),
            "headings": headings,
        })

    baseline_before = process_memory()
    load_local_model_cache_check()
    model_started = time.perf_counter()
    import rag
    model_import_ms = (time.perf_counter() - model_started) * 1000.0
    baseline_after = process_memory()
    if rag.MODEL_ID != MODEL_ID or rag.MODEL_REVISION != MODEL_REVISION:
        raise RuntimeError("目前載入的 RAG 模型版本與測試基準不一致。")
    if rag.index.d != 768 or rag.index.ntotal != len(documents):
        raise RuntimeError("現有 FAISS index 維度或文件數量與預期不一致。")

    document_texts = [document["text"] for document in documents]
    bm25, bm25_memory = build_with_measurement(
        "bm25",
        lambda: BM25(document_texts)
    )
    tfidf, tfidf_memory = build_with_measurement(
        "tfidf",
        lambda: Tfidf(document_texts, lexical_tokens)
    )
    ngram, ngram_memory = build_with_measurement(
        "char_ngram",
        lambda: Tfidf(document_texts, character_ngrams)
    )
    documents_by_id = documents
    all_results = []
    query_time_totals = Counter()

    for item in queries:
        query = item["query"]
        query_results = {}

        started = time.perf_counter()
        embedding_results = rag.search_documents(query, top_k=3)
        elapsed_ms = (time.perf_counter() - started) * 1000.0
        query_results["embeddinggemma"] = {
            "results": [
                {
                    "doc_id": result["doc_id"],
                    "title": result["metadata"].get("title"),
                    "document_type": result["metadata"].get("document_type"),
                    "score": result["score"],
                    "excerpt": result["text"][:240].replace("\n", " "),
                }
                for result in embedding_results
            ],
            "query_ms": elapsed_ms,
        }
        query_time_totals["embeddinggemma"] += elapsed_ms

        for name, retriever in (
            ("bm25", bm25),
            ("tfidf", tfidf),
            ("char_ngram", ngram),
        ):
            started = time.perf_counter()
            result = make_result(
                documents_by_id,
                retriever.score(query),
                (time.perf_counter() - started) * 1000.0
            )
            result["query_ms"] = (time.perf_counter() - started) * 1000.0
            query_results[name] = result
            query_time_totals[name] += result["query_ms"]

        expanded_query = expand_query(query)
        started = time.perf_counter()
        hybrid_rankings = [
            rank_scores(bm25.score(query)),
            rank_scores(tfidf.score(query)),
            rank_scores(ngram.score(query)),
            rank_scores(bm25.score(expanded_query)),
            rank_scores(ngram.score(expanded_query)),
        ]
        hybrid_scores = reciprocal_rank_fusion(
            hybrid_rankings,
            len(documents)
        )
        hybrid_result = make_result(
            documents_by_id,
            hybrid_scores,
            (time.perf_counter() - started) * 1000.0
        )
        hybrid_result["query_ms"] = (time.perf_counter() - started) * 1000.0
        hybrid_result["expanded_query"] = expanded_query
        query_results["hybrid"] = hybrid_result
        query_time_totals["hybrid"] += hybrid_result["query_ms"]

        all_results.append({
            "id": item["id"],
            "category": item["category"],
            "style": item["style"],
            "query": query,
            "expected_doc_ids": item["expected_doc_ids"],
            "direct_fit": item["direct_fit"],
            "results": query_results,
        })

    methods = ("embeddinggemma", "bm25", "tfidf", "char_ngram", "hybrid")
    direct_metrics = {
        method: metric_summary(all_results, method)
        for method in methods
    }
    all_metrics = {
        method: metric_summary_all(all_results, method)
        for method in methods
    }
    paraphrase_results = [
        item for item in all_results
        if item["style"] == "paraphrase" and item["direct_fit"]
    ]
    paraphrase_metrics = {
        method: metric_summary(paraphrase_results, method)
        for method in methods
    }
    comparisons = {}
    for method in ("bm25", "tfidf", "char_ngram", "hybrid"):
        better, worse, tied = [], [], []
        for item in all_results:
            if not item["direct_fit"]:
                continue
            relevant = set(item["expected_doc_ids"])

            def reciprocal_rank(name):
                found = [
                    result["doc_id"]
                    for result in item["results"][name]["results"][:3]
                ]
                first = next(
                    (rank for rank, doc_id in enumerate(found, start=1) if doc_id in relevant),
                    None
                )
                return 1.0 / first if first else 0.0

            base_rr = reciprocal_rank("embeddinggemma")
            candidate_rr = reciprocal_rank(method)
            if candidate_rr > base_rr:
                better.append(item["id"])
            elif candidate_rr < base_rr:
                worse.append(item["id"])
            else:
                tied.append(item["id"])
        comparisons[method] = {
            "better_than_embeddinggemma": better,
            "worse_than_embeddinggemma": worse,
            "tied": tied,
        }

    memory_after = process_memory()
    memory = {
        "baseline_process_before_model": baseline_before,
        "process_after_model_import": baseline_after,
        "process_after_all_retrievers": memory_after,
        "model_import_ms_in_this_process": model_import_ms,
        "lexical_index_build": {
            "bm25": bm25_memory,
            "tfidf": tfidf_memory,
            "char_ngram": ngram_memory,
        },
        "average_query_ms": {
            method: query_time_totals[method] / len(queries)
            for method in methods
        },
        "measurement_notes": (
            "Process RSS is measured by the operating system. Per-index Python heap "
            "peaks use tracemalloc and exclude native allocations. Query latency is "
            "local timing and is not a Render benchmark."
        ),
    }
    output = {
        "test_metadata": {
            "embedding_model": MODEL_ID,
            "embedding_revision": MODEL_REVISION,
            "external_embedding_api_calls": 0,
            "document_count": len(documents),
            "query_count": len(queries),
            "direct_query_count": sum(item["direct_fit"] for item in queries),
            "diagnostic_out_of_scope_query_count": sum(
                not item["direct_fit"] for item in queries
            ),
            "index_dimension": rag.index.d,
            "index_type": "IndexFlatIP",
        },
        "document_inventory": inventory,
        "metrics_direct_queries": direct_metrics,
        "metrics_including_partial_diagnostic": all_metrics,
        "metrics_traditional_chinese_paraphrases": paraphrase_metrics,
        "per_query_comparison": comparisons,
        "resource_measurements": memory,
        "queries": all_results,
    }
    RESULTS_PATH.write_text(
        json.dumps(output, ensure_ascii=False, indent=2),
        encoding="utf-8"
    )
    print("results_path={}".format(RESULTS_PATH))
    print("documents={} queries={} direct_queries={}".format(
        len(documents),
        len(queries),
        output["test_metadata"]["direct_query_count"]
    ))
    print("external_embedding_api_calls=0")
    print("index_dimension={} vectors={}".format(
        rag.index.d,
        rag.index.ntotal
    ))
    for method in methods:
        metrics = direct_metrics[method]
        print("{} Recall@3={:.4f} MRR={:.4f}".format(
            method,
            metrics["recall_at_3"],
            metrics["mrr"]
        ))


if __name__ == "__main__":
    main()
