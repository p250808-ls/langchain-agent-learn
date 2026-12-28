"""把 specs/測驗.feature 直接接到 site/js/rules.js（步驟在 conftest.py，由 AI 維護）。變異測試用。"""
import pytest
from pytest_bdd import scenarios
from rules import Rules

pytestmark = pytest.mark.rules
scenarios("../../specs/測驗.feature")


@pytest.fixture
def screen():
    rules = Rules()
    yield rules
    rules.close()
