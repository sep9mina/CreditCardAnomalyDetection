# CreditCardAnomalyDetection

信用卡交易資料集（`creditcard.csv`，284,807 筆交易）之探索式資料分析（EDA）、異常特徵統計報告、10 大異常偵測演算法教學簡報與完整執行過程紀錄。

## 檔案說明
- [`20261216.md`](./20261216.md)：完整繁體中文資料分析報告（資料品質、類別不平衡、時間與金額分佈、`V1`–`V28` 相關性排序）。
- [`20261216B.md`](./20261216B.md)：本次實作任務的完整執行過程、決策時間軸與系統工具呼叫紀錄。
- [`analyze_creditcard.py`](./analyze_creditcard.py)：僅依賴 Python 3.10+ 標準函式庫的串流式 CSV 分析腳本。
- [`CreditCardAnomalyDetection_EDA.pptx`](./CreditCardAnomalyDetection_EDA.pptx)：21 頁繁體中文教學簡報（PowerPoint 格式，含 EDA 分析、10 大監督式／異常偵測演算法教學、比較矩陣與講者備忘錄）。
- [`slides.html`](./slides.html)：21 頁單檔互動式網頁教學簡報（可使用瀏覽器直接開啟，支援方向鍵翻頁、`N` 鍵顯示講者備忘錄與列印為 PDF）。

## 使用方式
```bash
python analyze_creditcard.py <path/to/creditcard.csv> --output 20261216.md
```
