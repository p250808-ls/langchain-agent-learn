// 畫面的互動：按鈕、換步驟、作答、複製（由 AI 維護）。
// 只負責呼叫 rules.js 和顯示結果；對錯、進度怎麼算都在 rules.js。
import * as rules from "./rules.js";
import { TEXT } from "./text.js";

const KEY = "course";
const QUESTIONS = 5;
const say = (key, values) => rules.say(TEXT[key], values);
const one = (selector, root = document) => root.querySelector(selector);
const all = (selector, root = document) => [...root.querySelectorAll(selector)];

// ── 進度存在這台裝置的瀏覽器；不能存時，這一頁照常可以用 ──

let state = rules.EMPTY;
let canSave = true;
refresh();

/** 拿最新的進度：別的分頁可能剛存過。不能存的時候，用這一頁自己記得的。 */
function refresh() {
  try {
    if (canSave) state = rules.load(localStorage.getItem(KEY));
  } catch {
    canSave = false;
  }
}

/** change 拿到最新的進度，回傳改好的進度。先拿最新的再改，才不會蓋掉別的分頁剛存的。 */
function save(change) {
  refresh();
  state = change(state);
  try {
    localStorage.setItem(KEY, JSON.stringify(state));
  } catch {
    canSave = false;
    one("#no-save").hidden = false;
  }
}

/** 移到新內容：捲到最上面，焦點也跟過去，用鍵盤或報讀軟體的人才知道換了。 */
function moveTo(target, moved) {
  if (!moved) return;
  scrollTo(0, 0);
  target.focus({ preventScroll: true });
  target.scrollIntoView({ block: "nearest" });
}

function hashNumber(prefix) {
  const found = location.hash.match(new RegExp(`^#${prefix}(\\d+)$`));
  return found ? Number(found[1]) : null;
}

// ── 首頁 ──

function home() {
  const button = rules.homeButton(state);
  const start = one("#start");
  start.textContent = say(`button_${button.key}`, button);
  one("#start-note").textContent = say(`note_${button.key}`, button);
  if (button.key === "step") start.href = `/ch${button.chapter}/#step-${button.number}`;
  if (button.key === "quiz") start.href = `/ch${button.chapter}/quiz/#q${button.number}`;
  for (const row of all("[data-chapter]")) {
    const chapter = Number(row.dataset.chapter);
    const status = rules.chapterStatus(state, chapter);
    one(".status-text", row).textContent = say(`status_${status.key}`, status);
    one(".status-seal", row).hidden = status.key !== "done";
    row.classList.toggle("is-done", status.key === "done");
    row.classList.toggle("is-here", ["step", "quiz"].includes(status.key));
  }
}

// ── 教材 ──

function lesson(root) {
  const chapter = Number(root.dataset.lesson);
  const steps = all(".step", root);

  function show(moved) {
    const asked = hashNumber("step-");
    const known = asked >= 1 && asked <= steps.length;
    const number = known ? asked : rules.lastStep(state, chapter);
    // 把步驟寫進網址，按瀏覽器的「上一頁」才回得到這一步
    if (!known) history.replaceState(null, "", `#step-${number}`);
    save((now) => rules.visit(now, chapter, "step", number));
    steps.forEach((step, i) => {
      step.hidden = i !== number - 1;
    });
    all(".steps a").forEach((link, i) => {
      if (i === number - 1) link.setAttribute("aria-current", "step");
      else link.removeAttribute("aria-current");
    });
    moveTo(one("h2", steps[number - 1]), moved);
  }

  function showModel() {
    for (const part of all("[data-model]", root)) part.hidden = part.dataset.model !== state.model;
    for (const button of all("[data-choose]", root)) {
      button.setAttribute("aria-pressed", String(button.dataset.choose === state.model));
    }
  }

  for (const button of all("[data-choose]", root)) {
    button.addEventListener("click", () => {
      save((now) => rules.chooseModel(now, button.dataset.choose));
      showModel();
    });
  }
  for (const button of all(".copy", root)) button.addEventListener("click", () => copy(button));
  addEventListener("hashchange", () => show(true));
  showModel();
  show(false);
}

async function copy(button) {
  const box = button.closest(".code");
  const code = one("pre:not([hidden])", box);
  try {
    await navigator.clipboard.writeText(code.textContent);
    button.textContent = TEXT.copied;
    setTimeout(() => {
      button.textContent = TEXT.copy;
    }, 2000);
  } catch {
    getSelection().selectAllChildren(code);
    one(".copy-help", box).textContent = TEXT.copy_by_hand;
  }
}

// ── 測驗 ──

function quiz(root) {
  const chapter = Number(root.dataset.quiz);
  const sections = all(".question", root);
  const done = one("#done");
  const answers = () => rules.questions(state, chapter, QUESTIONS);

  function show(moved) {
    const next = rules.nextQuestion(answers(), -1);
    const asked = hashNumber("q");
    const finished = next === null && asked === null;
    const index = asked >= 1 && asked <= sections.length ? asked - 1 : next;
    done.hidden = !finished;
    sections.forEach((section, i) => {
      section.hidden = finished || i !== index;
    });
    if (finished) showDone();
    else {
      save((now) => rules.visit(now, chapter, "quiz", index + 1));
      if (answers()[index].solved) showSolved(sections[index], index);
    }
    marks(finished ? null : index);
    moveTo(one("h1", finished ? done : sections[index]), moved);
  }

  function marks(current) {
    all(".tabs a").forEach((tab, i) => {
      const { solved } = answers()[i];
      one(".mark", tab).textContent = solved ? `　${TEXT.mark}` : "";
      tab.classList.toggle("is-solved", solved);
      if (i === current) tab.setAttribute("aria-current", "step");
      else tab.removeAttribute("aria-current");
    });
  }

  function showDone() {
    const { first, again } = rules.summary(answers());
    one("#done-count").textContent = say("first", { first }) + (again ? TEXT.again : "");
  }

  function showResult(section, option, result) {
    const box = one(".result", section);
    one("strong", box).textContent = TEXT[result];
    one("p", box).textContent = option.dataset.why;
    box.className = `result is-${result}`;
    box.hidden = false;
    return box;
  }

  function choose(section, option) {
    for (const other of all(".option", section)) {
      other.setAttribute("aria-pressed", String(other === option));
      other.classList.remove("is-no");
    }
    one(".hint", section).textContent = "";
  }

  function showSolved(section, index) {
    const options = all(".option", section);
    const right = options[Number(section.dataset.answer)];
    choose(section, right);
    for (const option of options) option.disabled = true;
    const last = rules.nextQuestion(answers(), index) === null;
    one(".main-button", section).textContent = last ? TEXT.result : TEXT.next;
    return showResult(section, right, "yes");
  }

  function press(section, index) {
    if (answers()[index].solved) {
      const next = rules.nextQuestion(answers(), index);
      location.hash = next === null ? "done" : `q${next + 1}`;
      return;
    }
    const options = all(".option", section);
    const chosen = options.findIndex((option) => option.getAttribute("aria-pressed") === "true");
    const choice = chosen === -1 ? null : chosen;
    let result;
    save((now) => {
      const out = rules.tryOption(now, chapter, QUESTIONS, index, choice, Number(section.dataset.answer));
      result = out.result;
      return out.state;
    });
    if (result === "pick") return;
    if (result === "yes") {
      marks(index);
      showSolved(section, index).focus();
    } else {
      options[choice].classList.add("is-no");
      showResult(section, options[choice], "no").focus();
    }
  }

  sections.forEach((section, index) => {
    for (const option of all(".option", section)) {
      option.addEventListener("click", () => {
        choose(section, option);
        one(".result", section).hidden = true;
      });
    }
    one(".main-button", section).addEventListener("click", () => press(section, index));
  });
  one("#redo").addEventListener("click", () => {
    save((now) => rules.redo(now, chapter));
    history.replaceState(null, "", "#q1");
    location.reload();
  });
  addEventListener("hashchange", () => show(true));
  show(false);
}

// ── 看這一頁是哪一種 ──

const lessonRoot = one("[data-lesson]");
const quizRoot = one("[data-quiz]");
if (one("#start")) home();
if (lessonRoot) lesson(lessonRoot);
if (quizRoot) quiz(quizRoot);

// 按瀏覽器的「上一頁」回來時，畫面可能是舊的，重新載入才會顯示最新進度
addEventListener("pageshow", (event) => {
  if (event.persisted) location.reload();
});
