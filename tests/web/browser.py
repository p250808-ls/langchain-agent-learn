"""用真的瀏覽器操作網站（由 AI 維護）。網站在這台電腦裡開，照 site/_headers 加上防護設定，不連到外部。"""
import json
import re
import shutil
import threading
from functools import partial
from html.parser import HTMLParser
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
# 變異測試會把專案複製到別的資料夾執行，那裡沒有 node_modules，所以往上找
AXE = next((p / "node_modules/axe-core/axe.min.js" for p in ROOT.joinpath("x").parents
            if (p / "node_modules/axe-core/axe.min.js").is_file()), None)
QUIZ = json.loads((ROOT / "docs/題庫.json").read_text(encoding="utf-8"))
PAGES = {"首頁": "/", "第 6 章": "/ch6/", "第 6 章測驗": "/ch6/quiz/", "綜合測驗": "/final/", "踩坑筆記": "/notes/",
         **{f"第 {n} 章": f"/ch{n}/" for n in (1, 2, 3, 4, 5, 7)}}


def question(chapter, number):
    return next(c for c in QUIZ["chapters"] if c["chapter"] == chapter)["questions"][number - 1]


def read_headers(site):
    """site/_headers 裡套用到每一頁（/*）的設定。"""
    rules, inside = {}, False
    for line in (site / "_headers").read_text(encoding="utf-8").splitlines():
        if line.startswith("/"):
            inside = line.strip() == "/*"
        elif inside and line.startswith(" "):
            name, _, value = line.strip().partition(":")
            rules[name] = value.strip()
    return rules


class Server:
    def __init__(self, site):
        rules = read_headers(site)

        class Handler(SimpleHTTPRequestHandler):
            extensions_map = SimpleHTTPRequestHandler.extensions_map | {
                ".js": "text/javascript", ".woff2": "font/woff2"}

            def log_message(self, *args):
                pass

            def end_headers(self):
                for name, value in rules.items():
                    self.send_header(name, value)
                super().end_headers()

        self.http = ThreadingHTTPServer(("127.0.0.1", 0), partial(Handler, directory=str(site)))
        self.url = f"http://127.0.0.1:{self.http.server_port}"
        threading.Thread(target=self.http.serve_forever, daemon=True).start()

    def close(self):
        self.http.shutdown()
        self.http.server_close()


class Markup(HTMLParser):
    """找出寫在 HTML 裡的程式，和 on 開頭的事件。"""

    def __init__(self):
        super().__init__()
        self.scripts, self.events = [], []

    def handle_starttag(self, tag, attrs):
        if tag == "script" and not dict(attrs).get("src"):
            self.scripts.append(self.getpos())
        self.events += [f"{tag} {name}" for name, _ in attrs if name.startswith("on")]


class Screen:
    def __init__(self, browser, tmp_path):
        self.browser, self.tmp = browser, tmp_path
        self.site, self.server, self.page = ROOT / "site", None, None
        self.width, self.blocked, self.copying = 1280, False, None
        self.outside, self.dialogs, self.last_response = [], [], None

    # ── 準備 ──

    def resize(self, width):
        self.width = width

    def block_storage(self):
        self.blocked = True

    def clipboard(self, allowed):
        self.copying = allowed

    def use_story(self, question_id, story):
        """只改記憶體裡的題目，產生到暫存資料夾，不動真正的檔案。"""
        from app.content import read_sources
        from app.pages import render
        sources = read_sources(ROOT)
        next(q for c in sources.quiz["chapters"] for q in c["questions"] if q["id"] == question_id)["story"] = story
        self.site = self.tmp / "site"
        shutil.copytree(ROOT / "site", self.site)
        for path, text in render(sources).items():
            (self.site / path).parent.mkdir(parents=True, exist_ok=True)
            (self.site / path).write_text(text, encoding="utf-8", newline="\n")

    def start(self):
        if self.page:
            return
        self.server = Server(self.site)
        self.context = self.browser.new_context(viewport={"width": self.width, "height": 900})
        self.context.set_default_timeout(5000)
        self.context.route(lambda url: not url.startswith(self.server.url), self._refuse)
        if self.blocked:
            self.context.add_init_script("""
                for (const name of ["getItem", "setItem"])
                  Storage.prototype[name] = () => { throw new Error("storage blocked"); };""")
        if self.copying is not None:
            self.context.add_init_script(f"""
                navigator.clipboard.writeText = async (text) => {{
                  if (!{json.dumps(self.copying)}) throw new Error("not allowed");
                  window.copied = text;
                }};""")
        self.page = self.context.new_page()
        if self.copying is not None:    # 時鐘停住，只有 advance() 會往前走；不停住的話，它自己會多走幾毫秒
            self.page.clock.install(time="2026-01-01T00:00:00")
            self.page.clock.pause_at("2026-01-01T00:00:01")
        self.page.on("dialog", self._dialog)

    def _refuse(self, route):
        self.outside.append(route.request.url)
        route.abort()

    def _dialog(self, dialog):
        self.dialogs.append(dialog.message)
        dialog.dismiss()

    def close(self):
        if self.page:
            self.context.close()
            self.server.close()

    # ── 操作 ──

    def goto(self, path):
        self.start()
        self.page.goto("about:blank")    # 只換 # 後面的部分時，瀏覽器不會重新載入
        self.last_response = self.page.goto(self.server.url + path)
        assert self.last_response.ok, f"{path} 打不開"

    def open(self, page):
        self.goto(PAGES[page])

    def open_step(self, chapter, number):
        self.goto(f"/ch{chapter}/#step-{number}")

    def open_question(self, chapter, number):
        self.goto(f"/ch{chapter}/quiz/#q{number}")

    def reload(self):
        self.page.reload()

    def press(self, name):
        exact = re.compile(rf"^\s*{re.escape(name)}\s*$")
        self.page.locator("a:visible, button:visible").filter(has_text=exact).click()
        self._settle()

    def _settle(self):
        """換步驟、看結果時，瀏覽器先改網址，畫面晚一點才換：等網址指到的那一區不再是隱藏的。"""
        self.page.locator(":target[hidden]").wait_for(state="detached")

    def back(self):
        self.page.go_back()
        self._settle()

    def new_tab(self):
        """在同一個瀏覽器開新分頁，之後的操作都在新分頁；原本的分頁留著。"""
        self.other, self.page = self.page, self.context.new_page()

    def switch_tab(self):
        self.other, self.page = self.page, self.other

    def choose(self, letter):
        self.page.locator(".option:visible").nth("ABCD".index(letter)).click()

    def choose_model(self, model):
        self.press(model)

    def miss(self, chapter, number):
        self.open_question(chapter, number)
        self.choose("ABCD"[(question(chapter, number)["answer"] + 1) % 4])
        self.press("用這個方法試試")

    def solve(self, chapter, number):
        self.open_question(chapter, number)
        self.choose("ABCD"[question(chapter, number)["answer"]])
        self.press("用這個方法試試")

    def advance(self, milliseconds):
        self.page.clock.run_for(milliseconds)

    def visit_all(self):
        for path in sorted(self.site.rglob("*.html")):
            if path.name == "index.html":
                folder = path.parent.relative_to(self.site).as_posix()
                self.goto("/" if folder == "." else f"/{folder}/")
                self.page.wait_for_load_state("networkidle")

    # ── 畫面上看到的 ──

    def text(self):
        return self.page.locator("body").inner_text()

    def why(self):
        return self.page.locator(".result:visible p").inner_text()

    def gives_away(self, chapter, number):
        """畫面上任何透露正確答案的地方：正確方法被標示，或看得到它的說明。"""
        asked = question(chapter, number)
        options = self.page.locator(".option:visible")
        marked = [n for n in range(4) if options.nth(n).get_attribute("aria-pressed") == "true"]
        found = ["正確方法被標示"] if asked["answer"] in marked else []
        text = self.text()
        return found + [t for t in (asked["options"][asked["answer"]]["why"], "○ 可以解決") if t in text]

    def _state(self, expression):
        """從瀏覽器存下來的進度，用網站自己的規則檔算出來。"""
        return self.page.evaluate(
            f"""async () => {{ const rules = await import("/js/rules.js");
                const state = rules.load(localStorage.getItem("course")); return {expression}; }}""")

    def misses(self, chapter, number):
        return self._state(f"rules.questions(state, {chapter}, 5)[{number - 1}].misses")

    def solved_count(self, chapter):
        return self._state(f"rules.summary(rules.questions(state, {chapter}, 5)).solved")

    def question_mark(self, number):
        return self.page.locator(f'.tabs a[href="#q{number}"] .mark').inner_text().strip()

    def main_button(self):
        if self.copying is not None:
            return self.page.locator(".copy:visible").inner_text()
        return self.page.locator(".main-button:visible").inner_text()

    def button_note(self):
        return self.page.locator("#start-note").inner_text()

    def chapter_status(self, chapter):
        if not self.page.url.rstrip("/") == self.server.url:
            self.open("首頁")
        return self.page.locator(f'[data-chapter="{chapter}"] .status-text').inner_text()

    def links_to(self):
        paths = {path: name for name, path in PAGES.items()}
        links = self.page.locator("main a").evaluate_all("found => found.map((a) => new URL(a.href).pathname)")
        return [paths.get(path) for path in links]

    def model(self):
        pressed = self.page.locator('.models:visible [aria-pressed="true"]')
        return pressed.inner_text()

    def doing(self):
        return self.page.locator(".doing:visible").inner_text()

    def focused(self):
        return self.page.evaluate("document.activeElement.innerText")

    def code_and_selection(self):
        code = self.page.locator("pre:visible").first.evaluate("e => e.textContent")
        return code, self.page.evaluate("getSelection().toString()")

    def overflow(self):
        root = "document.documentElement"
        return self.page.evaluate(f"{root}.scrollWidth - {root}.clientWidth")

    def accessibility(self):
        assert AXE, "找不到 axe-core，請先執行 npm ci --ignore-scripts"
        self.page.evaluate(AXE.read_text(encoding="utf-8") + "; 0")
        found = self.page.evaluate("async () => (await axe.run()).violations")
        return [(v["impact"], v["id"], v["nodes"][0]["html"]) for v in found]

    # ── 網站檔案和防護設定 ──

    def headers(self, page):
        self.open(page)
        return self.last_response.headers

    def response_header(self, name):
        return self.last_response.headers.get(name.lower())

    def files(self):
        return {p.relative_to(self.site).as_posix(): p.read_bytes() for p in self.site.rglob("*") if p.is_file()}

    def markup(self):
        found = {"scripts": [], "events": []}
        pages = [name for name in self.files() if name.endswith(".html")]
        assert pages, "沒有找到任何網頁"
        for name in pages:
            parser = Markup()
            parser.feed((self.site / name).read_text(encoding="utf-8"))
            found["scripts"] += [(name, where) for where in parser.scripts]
            found["events"] += [(name, event) for event in parser.events]
        return found
