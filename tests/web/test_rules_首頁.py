"""把 specs/畫面.feature 裡「首頁記得上次停在哪裡」的場景，直接接到 site/js/rules.js（由 AI 維護）。變異測試用。"""
import pytest
from pytest_bdd import scenario
from rules import Rules

pytestmark = pytest.mark.rules
SPEC = "../../specs/畫面.feature"


@pytest.fixture
def screen():
    rules = Rules()
    yield rules
    rules.close()


@scenario(SPEC, "第一次來的人看到開始按鈕")
def test_第一次來():
    pass


@scenario(SPEC, "回來的人看到上次停的地方")
def test_停在測驗():
    pass


@scenario(SPEC, "上次停在教材的人，回到那一步")
def test_停在教材():
    pass
