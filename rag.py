import json
import math
import re
import unicodedata
from collections import Counter
from pathlib import Path


BASE_DIR = Path(__file__).resolve().parent
KB_DIR = BASE_DIR / "vector_embedding"
DOCUMENTS_PATH = KB_DIR / "documents.json"

CJK_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]+")
TOKEN_RE = re.compile(r"[a-z0-9]+|[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]+")
METADATA_WEIGHT = 1.5


def _load_documents(path):
    try:
        with open(path, "r", encoding="utf-8") as file:
            loaded_documents = json.load(file)
    except FileNotFoundError as error:
        raise FileNotFoundError(
            "知識庫文件不存在：{}".format(path)
        ) from error
    except json.JSONDecodeError as error:
        raise ValueError(
            "知識庫 JSON 格式錯誤：{}（第 {} 行，第 {} 欄）".format(
                path,
                error.lineno,
                error.colno,
            )
        ) from error

    if not isinstance(loaded_documents, list) or not loaded_documents:
        raise ValueError("知識庫格式錯誤：根節點必須是非空文件陣列。")

    seen_doc_ids = set()
    required_metadata = ("title", "document_type")
    for position, document in enumerate(loaded_documents, start=1):
        if not isinstance(document, dict):
            raise ValueError(
                "知識庫第 {} 筆文件格式錯誤：必須是物件。".format(position)
            )

        doc_id = document.get("doc_id")
        if not isinstance(doc_id, str) or not doc_id.strip():
            raise ValueError(
                "知識庫第 {} 筆文件缺少有效的 doc_id。".format(position)
            )
        if doc_id in seen_doc_ids:
            raise ValueError(
                "知識庫第 {} 筆文件的 doc_id 重複：{}".format(position, doc_id)
            )
        seen_doc_ids.add(doc_id)

        text = document.get("text")
        if not isinstance(text, str) or not text.strip():
            raise ValueError(
                "知識庫文件 {} 缺少有效的 text。".format(doc_id)
            )

        metadata = document.get("metadata")
        if not isinstance(metadata, dict):
            raise ValueError(
                "知識庫文件 {} 缺少有效的 metadata 物件。".format(doc_id)
            )
        for field in required_metadata:
            value = metadata.get(field)
            if not isinstance(value, str) or not value.strip():
                raise ValueError(
                    "知識庫文件 {} 的 metadata 缺少有效的 {}。".format(
                        doc_id,
                        field,
                    )
                )

    return loaded_documents


def _normalize(text):
    return unicodedata.normalize("NFKC", text).casefold()


def _split_text(text):
    return TOKEN_RE.findall(_normalize(text))


def _lexical_tokens(text):
    tokens = []
    for piece in _split_text(text):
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


class _BM25:
    def __init__(self, texts):
        self.tokens = [_lexical_tokens(text) for text in texts]
        self.lengths = [len(tokens) for tokens in self.tokens]
        self.average_length = sum(self.lengths) / max(1, len(self.lengths))
        self.document_frequency = Counter(
            term for tokens in self.tokens for term in set(tokens)
        )
        self.k1 = 1.5
        self.b = 0.75

    def score(self, query):
        query_terms = set(_lexical_tokens(query))
        document_count = len(self.tokens)
        scores = [0.0] * document_count

        for term in query_terms:
            document_frequency = self.document_frequency.get(term, 0)
            if not document_frequency:
                continue

            inverse_frequency = math.log(
                1.0
                + (document_count - document_frequency + 0.5)
                / (document_frequency + 0.5)
            )
            for position, tokens in enumerate(self.tokens):
                term_frequency = tokens.count(term)
                if not term_frequency:
                    continue

                length_factor = self.k1 * (
                    1.0
                    - self.b
                    + self.b
                    * self.lengths[position]
                    / max(1.0, self.average_length)
                )
                scores[position] += inverse_frequency * (
                    term_frequency
                    * (self.k1 + 1.0)
                    / (term_frequency + length_factor)
                )

        return scores


documents = _load_documents(DOCUMENTS_PATH)

_body_index = _BM25([
    document["text"]
    for document in documents
])
_metadata_index = _BM25([
    " ".join(dict.fromkeys((
        document["metadata"]["title"],
        document["metadata"]["document_type"],
    )))
    for document in documents
])


def search_documents(question, top_k=3):
    if not isinstance(top_k, int) or isinstance(top_k, bool) or top_k < 1:
        raise ValueError("top_k 必須是正整數。")
    if not isinstance(question, str) or not question.strip():
        raise ValueError("搜尋問題不可為空。")

    body_scores = _body_index.score(question)
    metadata_scores = _metadata_index.score(question)
    scores = [
        body_score + METADATA_WEIGHT * metadata_score
        for body_score, metadata_score in zip(body_scores, metadata_scores)
    ]
    ranked_positions = sorted(
        range(len(scores)),
        key=lambda position: (-scores[position], position),
    )[:min(top_k, len(documents))]

    return [
        {
            "rank": rank,
            "score": float(scores[position]),
            "doc_id": documents[position]["doc_id"],
            "text": documents[position]["text"],
            "metadata": documents[position]["metadata"],
        }
        for rank, position in enumerate(ranked_positions, start=1)
    ]
