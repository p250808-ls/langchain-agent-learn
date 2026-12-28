"""網站規格（測驗、畫面、資安）的步驟定義，由 AI 維護。

同一句規格可以用兩種方式檢查，差別只在 screen 是哪一個：
- test_browser_*.py：用真的瀏覽器打開 site/，按真的按鈕（browser.Screen）。
- test_rules_*.py：直接問 site/js/rules.js（rules.Rules）。變異測試故意改壞規則檔時，跑的是這一種，比較快。

步驟只負責把規格裡引號「」的字拿去比對；預期結果寫在規格裡，不寫死在這裡。
"""
import re

import pytest
from pytest_bdd import given, parsers, then, when


def step(kind, pattern):
    return kind(parsers.re(pattern))


def numbers(text):
    return [int(n) for n in re.findall(r"\d+", text)]


@pytest.fixture
def world():
    return {}


# ── 假設 ──

@given("這台裝置沒有任何進度")
def _fresh(screen):
    pass    # 每個場景都從全新的瀏覽器開始


@step(given, r"上次停在第「(?P<chapter>\d+)」章測驗的第「(?P<number>\d+)」題")
def _was_quiz(screen, chapter, number):
    screen.open_question(int(chapter), int(number))


@step(given, r"上次停在第「(?P<chapter>\d+)」章的步驟「(?P<number>\d+)」")
def _was_step(screen, chapter, number):
    screen.open_step(int(chapter), int(number))


@step(given, r"另一個分頁停在第「(?P<chapter>\d+)」章的步驟「(?P<number>\d+)」")
def _other_tab(screen, chapter, number):
    screen.open_step(int(chapter), int(number))
    screen.new_tab()


@step(given, r"第「(?P<chapter>\d+)」章已解決第「(?P<solved>[\d、]+)」題，其中第「(?P<missed>\d+)」題答錯過")
def _solved_with_miss(screen, chapter, solved, missed):
    for n in numbers(solved):
        if n == int(missed):
            screen.miss(int(chapter), n)
        screen.solve(int(chapter), n)


@step(given, r"第「(?P<chapter>\d+)」章已解決第「(?P<solved>[\d、]+)」題(，都沒有答錯過)?$")
def _solved(screen, chapter, solved):
    for n in numbers(solved):
        screen.solve(int(chapter), n)


@step(given, r"第「(?P<chapter>\d+)」章的測驗已完成")
def _completed(screen, chapter):
    for n in range(1, 6):
        screen.solve(int(chapter), n)
    screen.press("看結果")


@given("瀏覽器無法儲存資料")
def _no_storage(screen):
    screen.block_storage()


@given("瀏覽器允許複製")
def _can_copy(screen):
    screen.clipboard(True)


@given("瀏覽器不允許複製")
def _cannot_copy(screen):
    screen.clipboard(False)


@step(given, r"螢幕是「(?P<name>.+)」")
def _size(screen, name):
    screen.resize({"電腦": 1280, "窄螢幕": 700, "手機": 375}[name])


@step(given, r"題目「(?P<question>.+)」的情境是「(?P<story>.+)」")
def _story(screen, world, question, story):
    world["question"] = question
    screen.use_story(question, story)


# ── 當 ──

@when("打開首頁")
def _open_home(screen):
    screen.open("首頁")


@step(when, r"打開「(?P<page>.+)」")
def _open_page(screen, page):
    screen.open(page)


@step(when, r"打開第「(?P<chapter>\d+)」章測驗的第「(?P<number>\d+)」題")
def _open_question(screen, world, chapter, number):
    world["at"] = int(chapter), int(number)
    screen.open_question(int(chapter), int(number))


@step(when, r"打開第「(?P<chapter>\d+)」章的步驟「(?P<number>\d+)」")
def _open_step(screen, chapter, number):
    screen.open_step(int(chapter), int(number))


@when("打開那一題")
def _open_that_question(screen, world):
    chapter, number = numbers(world["question"])
    screen.open_question(chapter, number)


@step(when, r"按「(?P<button>.+)」")
def _press(screen, button):
    screen.press(button)


@step(when, r"在另一個分頁按「(?P<button>.+)」")
def _press_other_tab(screen, button):
    screen.switch_tab()
    screen.press(button)


@when("按瀏覽器的上一頁")
def _back(screen):
    screen.back()


@step(when, r"在完成畫面按「(?P<button>.+)」")
def _press_done(screen, button):
    screen.press(button)


@step(when, r"選方法「(?P<letter>[A-D])」後按「(?P<button>.+)」")
def _try(screen, letter, button):
    screen.choose(letter)
    screen.press(button)


@step(when, r"解決第「(?P<chapter>\d+)」章的第「(?P<number>\d+)」題")
def _solve(screen, chapter, number):
    screen.solve(int(chapter), int(number))


@step(when, r"選模型「(?P<model>.+)」")
def _model(screen, model):
    screen.choose_model(model)


@when("重新整理頁面")
def _reload(screen):
    screen.reload()


@when("讀取網站的內容安全設定")
def _read_policy(screen, world):
    parts = [p.split() for p in screen.headers("首頁")["content-security-policy"].split(";") if p.strip()]
    world["policy"] = {name: " ".join(allowed) for name, *allowed in parts}


@when("檢查產生的全部網頁")
def _all_pages(screen, world):
    world["markup"] = screen.markup()


@when("依序打開每一頁")
def _visit_all(screen):
    screen.visit_all()


@when("檢查產生的網站資料夾")
def _folder(screen, world):
    world["files"] = screen.files()


# ── 那麼 ──

@step(then, r"(提示|畫面顯示|顯示)「(?P<text>.+)」")
def _shows(screen, text):
    assert text in screen.text()


@step(then, r"畫面沒有顯示「(?P<text>.+)」")
def _hides(screen, text):
    assert text not in screen.text()


@step(then, r"說明是「(?P<text>.+)」")
def _why(screen, text):
    assert screen.why() == text


@then("不顯示哪一個方法才對")
def _no_answer(screen, world):
    assert screen.gives_away(*world["at"]) == []


@step(then, r"五題答錯的次數是「(?P<counts>.+)」")
def _misses(screen, world, counts):
    assert "、".join(str(screen.misses(world["at"][0], number)) for number in range(1, 6)) == counts


@step(then, r"第「(?P<number>\d+)」題標示「(?P<mark>.+)」")
def _question_mark(screen, number, mark):
    assert screen.question_mark(int(number)) == mark


@step(then, r"(主要)?按鈕(是|變成)「(?P<text>.+)」")
def _button(screen, text):
    assert screen.main_button() == text


@step(then, r"「(?P<seconds>\d+)」秒後按鈕變回「(?P<text>.+)」")
def _button_back(screen, seconds, text):
    before = screen.main_button()
    screen.advance(int(seconds) * 1000 - 1)
    assert screen.main_button() == before
    screen.advance(1)
    assert screen.main_button() == text


@step(then, r"按鈕旁邊寫「(?P<text>.+)」")
def _note(screen, text):
    assert screen.button_note() == text


@step(then, r"首頁第「(?P<chapter>\d+)」章標示「(?P<status>.+)」")
def _chapter_status(screen, chapter, status):
    assert screen.chapter_status(int(chapter)) == status


@then("五題都變成還沒作答")
def _all_reset(screen):
    assert [screen.question_mark(n) for n in range(1, 6)] == [""] * 5
    assert screen.solved_count(6) == 0


@step(then, r"第「(?P<chapter>\d+)」章仍然解決了「(?P<count>\d+)」題")
def _still_solved(screen, chapter, count):
    assert screen.solved_count(int(chapter)) == int(count)


@then("可以選方法並看到說明")
def _still_works(screen):
    screen.choose("A")
    screen.press("用這個方法試試")
    assert screen.why() != ""


@step(then, r"有連結可以到「(?P<page>.+)」")
def _link(screen, page):
    assert page in screen.links_to()


@step(then, r"選的模型是「(?P<model>.+)」")
def _chosen_model(screen, model):
    assert screen.model() == model


@step(then, r"這段在做什麼寫到「(?P<text>.+)」")
def _doing(screen, text):
    assert text in screen.doing()


@step(then, r"焦點移到「(?P<text>.+)」")
def _focus(screen, text):
    assert screen.focused() == text


@then("整段程式碼被選取")
def _selected(screen):
    code, selected = screen.code_and_selection()
    assert selected == code != ""


@then("整頁沒有左右捲動")
def _no_scroll(screen):
    assert screen.overflow() == 0


@step(then, r"無障礙檢查沒有「(?P<a>.+)」或「(?P<b>.+)」問題")
def _accessible(screen, a, b):
    level = {"serious": "嚴重", "critical": "重大"}
    found = screen.accessibility()
    assert {level[x] for x in level} == {a, b}
    assert [v for v in found if v[0] in level] == []


@step(then, r"網站設定「(?P<name>.+)」是「(?P<value>.+)」")
def _header(screen, name, value):
    assert screen.response_header(name) == value


@step(then, r"「(?P<item>.+)」只允許「(?P<source>.+)」")
def _policy(world, item, source):
    assert world["policy"].get(item) == source


@step(then, r"寫在 HTML 裡的程式有「(?P<count>\d+)」段")
def _inline_scripts(world, count):
    assert len(world["markup"]["scripts"]) == int(count), world["markup"]["scripts"]


@step(then, r"用 on 開頭的事件有「(?P<count>\d+)」個")
def _inline_events(world, count):
    assert len(world["markup"]["events"]) == int(count), world["markup"]["events"]


@step(then, r"連到其他網站的次數是「(?P<count>\d+)」")
def _outside(screen, count):
    assert len(screen.outside) == int(count), screen.outside


@step(then, r"畫面上看得到文字「(?P<text>.+)」")
def _visible(screen, text):
    assert text in screen.text()


@then("沒有跳出任何視窗")
def _no_dialog(screen):
    assert screen.dialogs == []


@step(then, r"看起來像金鑰的內容有「(?P<count>\d+)」個")
def _secrets(world, count):
    # 常見的金鑰開頭，後面接一長串英文數字；教材裡「sk-ant-（真的金鑰）」這種說明文字不算
    key = re.compile(rb"(sk-[A-Za-z0-9_-]{16,}|gh[pousr]_[A-Za-z0-9]{20,}|AKIA[A-Z0-9]{16}|-----BEGIN [A-Z ]*PRIVATE)")
    found = [name for name, data in world["files"].items() if key.search(data)]
    assert len(found) == int(count), found


@step(then, r"網站裡只有這幾種檔案「(?P<kinds>.+)」")
def _kinds(world, kinds):
    """種類是最後一個「.」以後的字，例如 .html、.env；沒有「.」的檔案（_headers）用整個檔名。"""
    names = [path.rsplit("/", 1)[-1] for path in world["files"]]
    assert sorted({name[max(name.rfind("."), 0):] for name in names}) == kinds.split("、"), names


@pytest.fixture(scope="session")
def chrome():
    from playwright.sync_api import sync_playwright
    with sync_playwright() as p:
        browser = p.chromium.launch(channel="chrome")
        yield browser
        browser.close()
