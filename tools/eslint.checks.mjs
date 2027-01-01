// 會讓別人的程式混進網頁的寫法（docs/網站規格.md〈資安檢查〉）。受守門員保護：AI 要改，先問使用者。
// 一般的寫法問題由 Biome 檢查，這裡只看資安。執行時指定只用這一份，專案裡其他的 ESLint 設定不會影響結果。
import unsanitized from "eslint-plugin-no-unsanitized";
import globals from "globals";

export default [
  // 下載來的、工具自己產生的，不是專案的程式
  { ignores: ["**/node_modules/", ".venv/", "mutants/", "spec-mutants/", ".stryker-tmp/"] },
  {
    files: ["**/*.{js,mjs,cjs}"],
    plugins: { "no-unsanitized": unsanitized },
    languageOptions: { globals: { ...globals.browser, ...globals.node } },
    rules: {
      "no-unsanitized/method": "error",
      "no-unsanitized/property": "error",
      "no-eval": "error",
      "no-implied-eval": "error",
      "no-new-func": "error",
      "no-script-url": "error",
    },
  },
];
