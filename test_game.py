from game import check_answer, get_hint

# 模擬一道 AI 生成的題目
puzzle = {
    "title": "字母的秘密",
    "answer": "HELLO",
    "hints": [
        "試著觀察字母之間的排列。",
        "想想看字母是否曾經移動過位置。",
        "可以試試看凱撒密碼的概念。"
    ]
}

print("========== 答案判定測試 ==========")

print("輸入 HELLO：", check_answer("HELLO", puzzle, "字母密碼"))
print("輸入 hello：", check_answer("hello", puzzle, "字母密碼"))
print("輸入 WORLD：", check_answer("WORLD", puzzle, "字母密碼"))

print("\n========== 提示功能測試 ==========")

print("提示一：", get_hint(puzzle, 1))
print("提示二：", get_hint(puzzle, 2))
print("提示三：", get_hint(puzzle, 3))