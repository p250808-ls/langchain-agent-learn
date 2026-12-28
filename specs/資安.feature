# language: zh-TW
# 金鑰、套件漏洞、程式寫法由 CI 的「資安檢查」工作檢查；這裡是網站本身的防護。

功能: 網站的資安防護

  場景大綱: 每一頁都有防護設定
    當 打開「<頁面>」
    那麼 網站設定「<設定>」是「<內容>」

    例子:
      | 頁面        | 設定                   | 內容        |
      | 首頁        | X-Content-Type-Options | nosniff     |
      | 首頁        | Referrer-Policy        | no-referrer |
      | 首頁        | X-Frame-Options        | DENY        |
      | 第 6 章     | X-Content-Type-Options | nosniff     |
      | 第 6 章     | Referrer-Policy        | no-referrer |
      | 第 6 章     | X-Frame-Options        | DENY        |
      | 第 6 章測驗 | X-Content-Type-Options | nosniff     |
      | 第 6 章測驗 | Referrer-Policy        | no-referrer |
      | 第 6 章測驗 | X-Frame-Options        | DENY        |

  場景大綱: 只能載入自己網站的內容
    當 讀取網站的內容安全設定
    那麼 「<項目>」只允許「<來源>」

    例子:
      | 項目            | 來源   |
      | default-src     | 'self' |
      | script-src      | 'self' |
      | object-src      | 'none' |
      | base-uri        | 'none' |
      | frame-ancestors | 'none' |

  場景: 網頁裡沒有直接寫進 HTML 的程式
    當 檢查產生的全部網頁
    那麼 寫在 HTML 裡的程式有「0」段
    而且 用 on 開頭的事件有「0」個

  場景: 打開網站時不會連到外部
    當 依序打開每一頁
    那麼 連到其他網站的次數是「0」

  場景: 題目裡的程式碼只會顯示，不會執行
    假設 題目「6-1」的情境是「<img src=x onerror=alert(1)>」
    當 打開那一題
    那麼 畫面上看得到文字「<img src=x onerror=alert(1)>」
    而且 沒有跳出任何視窗

  場景: 網站檔案裡沒有金鑰和 .env
    當 檢查產生的網站資料夾
    那麼 看起來像金鑰的內容有「0」個
    而且 網站裡只有這幾種檔案「.css、.html、.js、.svg、.txt、.woff2、_headers」
