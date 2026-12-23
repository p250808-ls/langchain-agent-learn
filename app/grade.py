"""分數換成等第（範例，由 AI 維護）。"""
import re
import unicodedata

LEVELS = ((90, "A"), (80, "B"), (70, "C"), (60, "D"), (0, "F"))


class GradeError(ValueError):
    """str(錯誤) 就是給使用者看的原因。"""


def to_grade(text: str) -> str:
    raw = unicodedata.normalize("NFKC", text or "").strip()
    if not raw:
        raise GradeError("請輸入分數")
    if re.fullmatch(r"-?\d+\.\d+", raw):
        raise GradeError("分數請輸入整數")
    if not re.fullmatch(r"-?\d+", raw):
        raise GradeError("分數請輸入數字")
    score = int(raw)
    if not 0 <= score <= 100:
        raise GradeError("分數要在 0 到 100 之間")
    return next(grade for floor, grade in LEVELS if score >= floor)
