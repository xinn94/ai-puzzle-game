
import json
from ai import generate_puzzle, rag_chat

# 測試 AI 動態出題
puzzle = generate_puzzle(
    puzzle_type="字母密碼",
    difficulty="中等",
    generation_mode="混合"
)

print(json.dumps(puzzle, ensure_ascii=False, indent=2))

# 測試 RAG 對話
print("\n========== RAG 對話測試 ==========")
print(rag_chat("凱撒密碼是什麼？請用簡單的方式解釋。"))
