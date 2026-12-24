"""產生網站：uv run --no-project python -m app（由 AI 維護）。

改了 docs/教材.md、docs/題庫.json、examples/ 或 app/ 以後都要執行一次，再把 site/ 一起提交；
沒有重新產生時，測試會變紅。
"""
from pathlib import Path

from app.content import read_sources
from app.pages import render


def main(root: Path) -> None:
    for path, text in render(read_sources(root)).items():
        file = root / "site" / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(text, encoding="utf-8", newline="\n")


if __name__ == "__main__":    # pragma: no cover
    main(Path(__file__).resolve().parents[1])
