"""不開瀏覽器，直接問 site/js/rules.js（由 AI 維護）。變異測試改壞規則檔時跑的就是這一種。

文字從 site/js/text.js 拿，和網站用的是同一份。
"""
import json
import subprocess

from browser import ROOT, question

PRELUDE = """
import { createInterface } from "node:readline";
const rules = await import(process.argv[1] + "rules.js");
const { TEXT } = await import(process.argv[1] + "text.js");
for await (const line of createInterface({ input: process.stdin })) {
  const { name, args } = JSON.parse(line);
  const value = name === "TEXT" ? TEXT : name === "EMPTY" ? rules.EMPTY : rules[name](...args);
  console.log(JSON.stringify({ value }));
}
"""


class Rules:
    def __init__(self):
        base = (ROOT / "site/js").as_uri() + "/"
        self.node = subprocess.Popen(["node", "--input-type=module", "-e", PRELUDE, base], cwd=ROOT, encoding="utf-8",
                                     stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        self.words, self.state = self.ask("TEXT"), self.ask("EMPTY")
        self.saving, self.at, self.result = True, None, None

    def ask(self, name, *args):
        self.node.stdin.write(json.dumps({"name": name, "args": args}) + "\n")
        self.node.stdin.flush()
        line = self.node.stdout.readline()
        assert line, f"規則 {name} 執行出錯"
        return json.loads(line)["value"]

    def close(self):
        self.node.stdin.close()
        self.node.wait()
        self.node.stdout.close()

    def say(self, key, **values):
        return self.ask("say", self.words[key], values)

    # ── 操作 ──

    def block_storage(self):
        self.saving = False

    def open(self, page):
        assert page == "首頁"
        self.at = None

    def open_step(self, chapter, number):
        self.state = self.ask("visit", self.state, chapter, "step", number)

    def open_question(self, chapter, number):
        self.at, self.choice, self.result, self.done = (chapter, number), None, None, False
        self.state = self.ask("visit", self.state, chapter, "quiz", number)

    def choose(self, letter):
        self.choice = "ABCD".index(letter)

    def press(self, name):
        chapter, number = self.at
        if name == self.words["try"]:
            answer = question(chapter, number)["answer"]
            out = self.ask("tryOption", self.state, chapter, 5, number - 1, self.choice, answer)
            self.state, self.result = out["state"], out["result"]
        elif name == self.words["result"]:
            assert self.main_button() == name
            self.done = True
        else:
            assert name == self.words["redo"]
            self.state, self.done = self.ask("redo", self.state, chapter), False

    def miss(self, chapter, number):
        self.open_question(chapter, number)
        self.choice = (question(chapter, number)["answer"] + 1) % 4
        self.press(self.words["try"])

    def solve(self, chapter, number):
        self.open_question(chapter, number)
        self.choice = question(chapter, number)["answer"]
        self.press(self.words["try"])

    def reload(self):
        self.state = self.ask("load", json.dumps(self.state))

    # ── 結果 ──

    def questions(self, chapter):
        return self.ask("questions", self.state, chapter, 5)

    def text(self):
        chapter, _ = self.at
        lines = [] if self.saving else [self.words["no_save"]]
        if self.done:
            summary = self.ask("summary", self.questions(chapter))
            lines += [self.say("all_solved", chapter=chapter), self.say("first", first=summary["first"])]
            lines += [self.words["again"]] if summary["again"] else []
        else:
            lines += [self.words[self.result or "pick"]]
        return "\n".join(lines)

    def why(self):
        assert self.result in ("no", "yes")
        return question(*self.at)["options"][self.choice]["why"]

    def gives_away(self, chapter, number):
        return [] if self.result != "yes" else ["已經顯示可以解決"]

    def misses(self, chapter, number):
        return self.questions(chapter)[number - 1]["misses"]

    def solved_count(self, chapter):
        return self.ask("summary", self.questions(chapter))["solved"]

    def question_mark(self, number):
        return self.words["mark"] if self.questions(self.at[0])[number - 1]["solved"] else ""

    def main_button(self):
        if self.at is None:
            return self.say(**self._button("button"))
        chapter, number = self.at
        after = self.ask("nextQuestion", self.questions(chapter), number - 1)
        return self.words["result" if after is None else "next"]

    def button_note(self):
        return self.say(**self._button("note"))

    def _button(self, part):
        found = self.ask("homeButton", self.state)
        return found | {"key": f"{part}_{found['key']}"}

    def chapter_status(self, chapter):
        found = self.ask("chapterStatus", self.state, chapter)
        return self.say(**found | {"key": f"status_{found['key']}"})
