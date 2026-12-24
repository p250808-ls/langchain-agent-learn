"""把 specs/資安.feature 接到真的瀏覽器上（步驟在 conftest.py，由 AI 維護）。"""
import pytest
from browser import Screen
from pytest_bdd import scenarios

scenarios("../../specs/資安.feature")


@pytest.fixture
def screen(chrome, tmp_path):
    screen = Screen(chrome, tmp_path)
    yield screen
    screen.close()
