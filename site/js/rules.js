// 答題和進度的規則：只計算，不碰畫面、也不碰瀏覽器的儲存空間（由 AI 維護）。
// 這個檔案會做變異測試：故意改壞，看 specs/測驗.feature 和 specs/畫面.feature 抓不抓得到。
//
// 進度的樣子：
//   model  選的模型            last  最後停在哪一章
//   at     每一章停在哪裡      quiz  每一章每一題的作答    done  已完成的章

export const EMPTY = { version: 1, model: "Claude", last: null, at: {}, quiz: {}, done: [] };

/** 讀出存下來的進度；沒有、看不懂或是舊格式，都當作第一次來。 */
export function load(text) {
  try {
    const saved = JSON.parse(text);
    return saved.version === EMPTY.version ? saved : EMPTY;
  } catch {
    return EMPTY;
  }
}

export function chooseModel(state, model) {
  return { ...state, model };
}

/** 記住停在哪裡。part 是 "step"（教材）或 "quiz"（測驗）；做測驗時，教材停在哪一步也留著。 */
export function visit(state, chapter, part, number) {
  const step = part === "step" ? number : lastStep(state, chapter);
  return { ...state, last: chapter, at: { ...state.at, [chapter]: { part, number, step } } };
}

/** 這一章的教材上次停在哪一步；沒看過就是第 1 步。 */
export function lastStep(state, chapter) {
  return state.at[chapter]?.step ?? 1;
}

export function questions(state, chapter, count) {
  return state.quiz[chapter] ?? Array.from({ length: count }, () => ({ solved: false, misses: 0 }));
}

/** 試一個方法。choice 是 null 代表還沒選，不算答錯。結果："pick"、"no" 或 "yes"。 */
export function tryOption(state, chapter, count, index, choice, answer) {
  if (choice === null) return { state, result: "pick" };
  const solved = choice === answer;
  const quiz = questions(state, chapter, count).map((question, i) => {
    if (i !== index) return question;
    return solved ? { ...question, solved } : { ...question, misses: question.misses + 1 };
  });
  const finished = quiz.every((question) => question.solved) && !state.done.includes(chapter);
  return {
    state: {
      ...state,
      quiz: { ...state.quiz, [chapter]: quiz },
      done: finished ? [...state.done, chapter] : state.done,
    },
    result: solved ? "yes" : "no",
  };
}

/** 從這一題往後找下一個還沒解決的題目，找到最後再從頭找；全部解決就是 null。 */
export function nextQuestion(quiz, index) {
  const order = quiz.map((_, i) => (index + 1 + i) % quiz.length);
  return order.find((i) => !quiz[i].solved) ?? null;
}

/** 「一次就解決」是指那一題沒有答錯過；有題目答錯過，才建議隔天再做。 */
export function summary(quiz) {
  const solved = quiz.filter((question) => question.solved);
  const first = solved.filter((question) => question.misses === 0).length;
  return { solved: solved.length, first, again: first < quiz.length };
}

/** 重做：清掉這一章的作答，首頁的「完」字章保留。 */
export function redo(state, chapter) {
  const { [chapter]: _, ...quiz } = state.quiz;
  return { ...state, quiz };
}

/** 首頁主要按鈕："start" 第一次來，"step" 上次停在教材，"quiz" 上次停在測驗。 */
export function homeButton(state) {
  if (state.last === null) return { key: "start" };
  const { part, number } = state.at[state.last];
  return { key: part, chapter: state.last, number };
}

/** 首頁一章的狀態："done"、"step"、"quiz" 或 "new"。 */
export function chapterStatus(state, chapter) {
  if (state.done.includes(chapter)) return { key: "done" };
  const at = state.at[chapter];
  return at ? { key: at.part, number: at.number } : { key: "new" };
}

/** 把文案裡的 {chapter}、{number}、{first} 換成數字。 */
export function say(text, values) {
  return text.replace(/\{(\w+)\}/g, (_, name) => values[name]);
}
