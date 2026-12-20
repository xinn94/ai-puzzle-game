import os
import json
import re
from pathlib import Path

from dotenv import load_dotenv
from groq import Groq
from rag import search_documents


# ==========================================
# 一、環境設定
# ==========================================

# 取得目前 ai.py 所在的資料夾
BASE_DIR = Path(__file__).resolve().parent

# 明確指定 .env 的位置
ENV_PATH = BASE_DIR / ".env"

# 載入環境變數
load_dotenv(dotenv_path=ENV_PATH, override=False)

# 取得 Groq API Key
GROQ_API_KEY = os.getenv("GROQ_API_KEY")

print("===== API Key 檢查 =====")
print("程式位置：", BASE_DIR)
print(".env 檔案存在：", ENV_PATH.exists())
print("API Key 讀取成功：", bool(GROQ_API_KEY))
print("========================")

if not GROQ_API_KEY:
    raise ValueError(
        "找不到 GROQ_API_KEY！\n"
        f"請確認以下位置是否有 .env 檔案：\n{ENV_PATH}\n"
        "並確認內容為 GROQ_API_KEY=你的實際金鑰"
    )

client = Groq(api_key=GROQ_API_KEY)

MODEL_NAME = "openai/gpt-oss-120b"


# ==========================================
# 二、AI 基礎對話
# ==========================================

def ask_ai(system_prompt, user_prompt):
    response = client.chat.completions.create(
        model=MODEL_NAME,
        messages=[
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt}
        ],
        temperature=0.7
    )

    return response.choices[0].message.content


# ==========================================
# 三、RAG 知識庫問答
# ==========================================

def rag_chat(question, top_k=3):
    results = search_documents(question, top_k=top_k)

    context = "\n\n".join(
        result["text"] for result in results
    )

    system_prompt = """
你是一位親切、清楚的解密遊戲知識助手。

請根據提供的知識庫內容回答問題。
如果知識庫沒有相關資訊，請誠實說明，
不要捏造規則或答案。

回答時使用繁體中文，語氣自然易懂。
"""

    user_prompt = f"""
【知識庫資料】
{context}

【使用者問題】
{question}
"""

    return ask_ai(system_prompt, user_prompt)


# ==========================================
# 四、AI 動態生成題目
# ==========================================

def generate_puzzle(
    puzzle_type="混合推理",
    difficulty="中等",
    generation_mode="混合",
    extra_requirements=""
):

    # 從知識庫檢索相關資料
    rag_question = (
        f"如何設計{puzzle_type}的{difficulty}難度解密題目？"
        "請提供題型規則、出題方式與解題注意事項。"
    )

    results = search_documents(rag_question, top_k=3)

    context = "\n\n".join(
        result["text"][:1200] for result in results
    )

    system_prompt = """
你是一位解密遊戲的出題主持人。

你的個性親切、活潑、有幽默感，
像是在帶領玩家進行一場有趣的解謎冒險。
不要使用太制式、太像教科書或客服的語氣。

【出題原則】

1. 必須符合使用者指定的題型與難度。
2. 優先參考知識庫中的規則與出題方式。
3. 題目必須有明確且正確的答案。
4. 必須確保題目線索足以推導答案。
5. 不可以使用錯誤或自行捏造的密碼規則。
6. 不可以出現互相矛盾的線索。
7. 如果知識庫資料不足，可以使用可靠的基本規則。
8. 題目要自然、有趣，不要只是機械式地列出條件。

【難度分級標準】

難度必須依玩家實際需要的解題技巧、知識領域、推理步驟與線索整合量判定，不可只看題目長度、故事包裝或題型名稱。本專案的「中等」對應一般所稱的「普通」難度。

簡單：
- 主要使用一種解題技巧或一個核心概念，通常經過 1～2 個有效推理步驟即可作答。
- 不要求同時具備不同領域的知識；題目條件直接清楚，不需要複雜整合。
- 可以有多條線索，但每條都容易理解，並共同支援同一個核心技巧；不可為了增加線索數量而堆疊數列、字母密碼、邏輯推理等不同技巧。
- 適合初次接觸解密遊戲的玩家。

中等（普通）：
- 可以結合 2 種解題技巧或知識，通常需要 2～4 個有效推理步驟。
- 需要整理、比較或整合多條線索，可以有適度的轉換或推論，但不可過度複雜。

困難：
- 可以結合多種解題技巧或知識，需要較多推理步驟、交叉比對或資訊整合，線索之間可以有間接關係。
- 即使難度較高，也必須確保條件完整、推理可行、答案合理且唯一。

推理步驟是玩家實際必須完成的推導，不是題目寫了幾條線索；故事長或描述複雜本身不會提高難度。若完成題目需要多種不同知識，應提高難度；若指定難度較低，應簡化解法，而非只縮短文字。

【推理品質與答案防洩漏】

1. 每一條線索都必須對解題有實際幫助，例如排除候選者、建立線索間的關係，或支持必要的推導；不可加入無用或純裝飾的線索。
2. 不可在題目條件中直接公布答案，也不可用同義說法間接洩漏，例如「答案就是……」「犯人是……」「選擇最大的……」或直接描述正確選項的身分與特徵。
3. 玩家不應只看單一條件就能直接回答，必須綜合多條線索並經過合理推理步驟才能得到答案。
4. 特別是邏輯推理題，避免某一條線索單獨指認目標；每條線索都應參與排除或推導，不能互相矛盾或重複到沒有額外作用。
5. 所有條件合併後必須導出唯一且明確的正確答案，不可有多個合理答案。
6. 完成草稿後，先實際試解並估算所需技巧／知識種類、有效推理步驟及線索整合量，再依照指定難度重新評估；若超出或低於該級標準，先簡化或調整推理鏈並重新檢查，不符合時不可直接輸出。不得藉由故事長度或題型名稱代替難度評估。
7. 同時檢查玩家是否知道要找出什麼、每條線索是否有用途、資訊是否足以解題、是否有矛盾或答案洩漏，以及答案格式與組合方式是否明確。全部通過後才輸出 JSON，不要輸出檢查過程。

【明確目標、線索關聯與答案組合】

1. question 必須用清楚、自然的句子直接說明玩家要找出什麼；不可只寫「破解謎題」或「找出真相」等模糊目標。
2. 多線索題必須是一道完整連貫的謎題，而非數道彼此獨立的小題目。每條線索都要幫助推導同一個最終答案，並讓線索間的用途或先後關係合理可理解。
3. 若玩家要先解出數字、字母或單詞，再將結果用於下一步，必須在題目中交代這些步驟如何相連。
4. 若最終答案由多個結果組成，必須在 question 明確說明答案格式、各結果的順序，以及必要的轉換或補位規則。例如：先將數列結果補成兩位數，再將解密單詞中第一個元音字母的序號補成兩位數，依序串接成四位密碼。不可只說「把兩個結果組成密碼」。
5. 背景故事應合理交代線索為何出現，並與解題目標自然連結；不得加入只作裝飾、與推理無關的故事或資訊。
6. 玩家必須能只依題目提供的資訊和明示規則完成解題；不要要求猜測未提供的慣例或隱藏規則。
7. 唯一性以 question 實際要求的答案為準：即使其他未被詢問的配對仍有多種可能，只要所有符合條件的解法都導出同一個目標答案即可；若目標答案本身有多種合理可能，必須修正題目。

【題目排版】

1. 前言、題目敘述與條件要適度分段，不要全部擠在同一段。
2. 題目有多個條件時，每個條件必須各佔一行，並使用「1.」「2.」「3.」依序編號。
3. 不可使用「1.)」「2.)」等格式，也不可把多個編號條件排在同一行。
4. 在 JSON 的 question 字串中，以 \\n 表示換行，以 \\n\\n 分隔段落，確保輸出仍是有效 JSON。

例如 question 欄位應呈現以下排版：
"故事前言或題目敘述。\\n\\n請根據以下條件推理：\\n1. 第一個條件\\n2. 第二個條件\\n3. 第三個條件"

【提示設計】

必須提供三個逐步增加明確程度的提示：

第一個提示：提供方向，但不直接透露解法。
第二個提示：指出比較具體的線索。
第三個提示：接近解題方法，但仍讓玩家自己完成最後一步。

【解答說明】

explanation 必須逐條說明每個線索的推理作用、如何得到必要的中間結果，以及如何依照 question 中明示的規則組合出最終答案；也要說明為何其他答案不成立或目標答案具有唯一性。

【特殊題材】

如果是海龜湯或字詞推理題，
可以偶爾加入恐怖、懸疑或案件相關題材。

但不得包含血腥細節或可模仿的犯罪操作。
若題目涉及較恐怖的內容，必須提供內容警告，
讓不想遊玩的玩家可以跳過。

【輸出格式】

只能輸出 JSON，不要加上 Markdown 程式碼區塊。

格式如下：

{
    "title": "題目標題",
    "introduction": "題目前言",
    "question": "題目內容",
    "answer": "正確答案",
    "hints": [
        "第一個提示",
        "第二個提示",
        "第三個提示"
    ],
    "explanation": "完整解題說明",
    "content_warning": null,
    "encoding_rule": null
}

【文字長度】

title：簡短標題。
introduction：約30至60字。
question：約50至150字；若多步推理或答案組合需要更多文字，清楚說明目標和規則優先，不得為符合字數而省略。
每個 hint：約20至50字。
explanation：約150至250字。

content_warning：
一般題目填 null；
涉及恐怖或懸疑內容時，填入簡短的內容警告。

encoding_rule：
只有字母密碼題目明確使用英文字母與數字直接對應時才填入規則。
可填 "A=0"（A=0、B=1……Z=25）或 "A=1"（A=1、B=2……Z=26）。
若採用凱撒位移、倒序字母或其他規則，請填 null。
填入 "A=0" 或 "A=1" 時，question 必須明確寫出該規則的起點與終點，
例如 "採用 A=0、B=1……Z=25 的規則"；規則欄位與題目文字必須一致。
"""

    user_prompt = f"""
【目前題型】
{puzzle_type}

【難度】
{difficulty}

【出題模式】
{generation_mode}

【額外要求】
{extra_requirements if extra_requirements else "無"}

【知識庫參考資料】
{context}

請依照以上設定生成一道完整的解密題目。
"""

    response = client.chat.completions.create(
        model=MODEL_NAME,
        messages=[
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt}
        ],
        temperature=0.7,
        max_tokens=4096
    )

    message = response.choices[0].message
    content = message.content

    # 檢查輸出是否因長度限制而中斷
    if response.choices[0].finish_reason == "length":
        raise ValueError("AI 輸出內容過長，請重新生成。")

    if not content:
        raise ValueError("AI 沒有產生任何題目內容。")

    # 移除可能出現的 Markdown 標記
    content = content.strip()
    content = re.sub(r"^```(?:json)?\s*", "", content)
    content = re.sub(r"\s*```$", "", content)

    # 解析 JSON
    try:
        puzzle = json.loads(content)
    except json.JSONDecodeError as e:
        raise ValueError(
            f"AI 回傳的內容不是有效 JSON：{e}\n"
            f"原始內容：\n{content}"
        )

    # 檢查資料格式
    if not isinstance(puzzle, dict):
        raise ValueError("AI 回傳的題目格式錯誤。")

    required_fields = [
        "title",
        "introduction",
        "question",
        "answer",
        "hints",
        "explanation",
        "content_warning"
    ]

    for field in required_fields:
        if field not in puzzle:
            raise ValueError(f"AI 回傳資料缺少欄位：{field}")

    encoding_rule = puzzle.get("encoding_rule")
    puzzle["encoding_rule"] = (
        encoding_rule if encoding_rule in ("A=0", "A=1") else None
    )

    # 檢查文字欄位
    text_fields = [
        "title",
        "introduction",
        "question",
        "answer",
        "explanation"
    ]

    for field in text_fields:
        if not isinstance(puzzle[field], str) or not puzzle[field].strip():
            raise ValueError(f"題目的 {field} 欄位內容無效。")

    # 檢查提示
    if (
        not isinstance(puzzle["hints"], list)
        or len(puzzle["hints"]) != 3
        or not all(
            isinstance(hint, str) and hint.strip()
            for hint in puzzle["hints"]
        )
    ):
        raise ValueError("AI 必須提供三個有效的提示。")

    # 檢查內容警告
    if (
        puzzle["content_warning"] is not None
        and not isinstance(puzzle["content_warning"], str)
    ):
        raise ValueError("content_warning 欄位格式錯誤。")

    return puzzle
