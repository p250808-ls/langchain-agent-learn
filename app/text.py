"""網站上給使用者看的文字，全部集中在這裡（由 AI 維護）。

SCREEN 是瀏覽器裡的程式會用到的，產生網站時寫進 site/js/text.js。
"""
SITE = "LangChain Agent 入門課"
NAV = (("/", "課程"), ("/final/", "綜合測驗"), ("/notes/", "踩坑筆記"))
AUTHOR = "AI程式設計者 張司憲"
CREDIT = "學習主題參考 YouTube 頻道「大模型教程」的影片，教材與題目重新撰寫"
NO_SCRIPT = "這個網站需要開啟 JavaScript，才能換步驟和作答。"

HOME = {
    "title": "從第一次呼叫模型，做到會看圖的 Agent",
    "intro": "跟著 7 章在自己的電腦上寫程式。範例以 Claude 為主，也示範怎麼換成 DeepSeek。",
    "scroll": "一章一步慢慢來",
    "demo": "學完第 6 章，你會寫出這段",
    "chapters": "課程章節",
    "chapters_note": "每章先實作，再用 5 題測驗確認",
    "final": "綜合測驗",
    "final_about": "3 個真實工作情境，把前面學的合起來解決問題",
    "final_status": "隨時可以先試",
    "notes": "踩坑筆記",
    "notes_about": "做這個網站時真的遇到的問題，寫下怎麼查、怎麼修、怎麼避免。",
    "notes_link": "看踩坑筆記",
}
LESSON = {
    "place": "第 {chapter} 章，共 7 章",
    "steps": "本章步驟",
    "step": "步驟 {number}：{name}",
    "quiz": "本章測驗（5 題）",
    "models": "使用的模型",
    "file": "my_agent.ipynb",
    "cell": "新增一格",
    "doing": "這段在做什麼",
    "expect": "做完應該看到什麼",
    "pitfall": "容易踩到的坑",
    "next": "完成，下一步",
    "start_quiz": "開始本章測驗",
    "help": "結果不一樣？查踩坑筆記",
    "errors_count": "這一章 {count} 種",
}
QUIZ = {
    "title": "第 {chapter} 章測驗",
    "back": "回到第 {chapter} 章：{name}",
    "tabs": "題目",
    "place": "第 {number} 題，共 5 題",
    "lessons": "每題學到的事",
    "final": "試試綜合測驗",
}
WIP = {
    "title": "這一頁還在製作中",
    "about": "目前先開放第 6 章「建立 Agent」，教材和測驗都可以試用。",
    "open": "去看第 6 章",
    "home": "回到首頁",
}
MISSING = {
    "title": "找不到這一頁",
    "why": "網址可能打錯了，或這一頁已經搬走。",
    "how": "請檢查網址，或從首頁重新開始。",
}
SCREEN = {
    "button_start": "開始第 1 章",
    "note_start": "需要一台電腦和 Python",
    "button_step": "繼續第 {chapter} 章",
    "note_step": "上次做到步驟 {number}",
    "button_quiz": "繼續第 {chapter} 章的測驗",
    "note_quiz": "上次做到第 {number} 題",
    "status_new": "還沒開始",
    "status_step": "步驟 {number}",
    "status_quiz": "測驗第 {number} 題",
    "status_done": "已完成",
    "mark": "完",
    "pick": "先選一個方法",
    "try": "用這個方法試試",
    "no": "△ 還沒解決，再試一次",
    "yes": "○ 可以解決",
    "next": "下一題",
    "result": "看結果",
    "all_solved": "第 {chapter} 章的 5 題都解決了",
    "first": "一次就解決 {first} 題。",
    "again": "其他題目建議隔天再做一次。",
    "redo": "重做這 5 題",
    "copy": "複製",
    "copied": "已複製",
    "copy_by_hand": "請按 Ctrl+C 複製",
    "no_save": "這個瀏覽器無法記住進度",
}
