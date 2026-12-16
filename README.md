# CreditCardAnomalyDetection

信用卡交易資料集（`creditcard.csv`，284,807 筆交易）之探索式資料分析（EDA）與異常特徵統計報告。

## 檔案說明
- [`20261216.md`](./20261216.md)：完整繁體中文資料分析報告（資料品質、類別不平衡、時間與金額分佈、`V1`–`V28` 相關性排序）。
- [`analyze_creditcard.py`](./analyze_creditcard.py)：僅依賴 Python 3.10+ 標準函式庫的串流式 CSV 分析腳本。

## 使用方式
```bash
python analyze_creditcard.py <path/to/creditcard.csv> --output 20261216.md
```
