# ==========================================
# 遊戲核心功能：答案判定與提示
# ==========================================


# 一、答案判定
def check_answer(user_answer, puzzle, puzzle_type=None):
    """
    判斷玩家輸入的答案是否正確。

    user_answer：玩家輸入的答案
    puzzle：AI 生成的題目資料
    puzzle_type：目前題型
    """

    # 檢查輸入
    if not isinstance(user_answer, str) or not user_answer.strip():
        return False

    correct_answer = puzzle.get("answer")

    if correct_answer is None:
        return False

    user_answer = user_answer.strip()
    correct_answer = str(correct_answer).strip()

    # 字母密碼：不區分大小寫
    if puzzle_type == "字母密碼":
        return user_answer.upper() == correct_answer.upper()

    # 數字推理：允許忽略數字前面的零
    if puzzle_type == "數字推理":
        try:
            return int(user_answer) == int(correct_answer)
        except ValueError:
            return user_answer == correct_answer

    # 其他題型：比對答案
    return user_answer == correct_answer


# ==========================================
# 二、取得提示
# ==========================================

def get_hint(puzzle, hint_number):
    """
    根據玩家要求，取得指定階段的提示。

    puzzle：AI 生成的題目資料
    hint_number：提示階段（1～3）
    """

    # 確認提示編號
    if (
        not isinstance(hint_number, int)
        or isinstance(hint_number, bool)
        or hint_number not in (1, 2, 3)
    ):
        return "提示編號必須是 1、2 或 3。"

    hints = puzzle.get("hints", [])

    # 確認提示資料
    if not isinstance(hints, list) or len(hints) < hint_number:
        return "目前沒有可用的提示。"

    hint = hints[hint_number - 1]

    if not isinstance(hint, str) or not hint.strip():
        return "這個提示目前無法使用。"

    return hint
