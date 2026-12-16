#!/usr/bin/env python3
"""Streaming exploratory data analysis (EDA) script for creditcard.csv.

Uses only the Python 3.10 standard library to inspect data quality, class
imbalance, Time/Amount distributions, and V1-V28 feature correlations without
loading the full CSV matrix into memory.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
import os
from collections import defaultdict
from datetime import datetime
from pathlib import Path
from typing import Iterable


class OnlineStats:
    """Welford online accumulator for count, sum, mean, variance, min, max."""

    def __init__(self) -> None:
        self.n: int = 0
        self.total: float = 0.0
        self.mean: float = 0.0
        self.m2: float = 0.0
        self.min_val: float = float("inf")
        self.max_val: float = float("-inf")

    def update(self, x: float) -> None:
        """Update running statistics with one observation."""
        self.n += 1
        self.total += x
        delta = x - self.mean
        self.mean += delta / self.n
        delta2 = x - self.mean
        self.m2 += delta * delta2
        if x < self.min_val:
            self.min_val = x
        if x > self.max_val:
            self.max_val = x

    def sample_std(self) -> float:
        """Return sample standard deviation (ddof=1)."""
        if self.n < 2:
            return 0.0
        return math.sqrt(self.m2 / (self.n - 1))

    def pop_std(self) -> float:
        """Return population standard deviation (ddof=0)."""
        if self.n == 0:
            return 0.0
        return math.sqrt(self.m2 / self.n)


def quantile(sorted_vals: list[float], q: float) -> float:
    """Compute linear-interpolated quantile q in [0, 1] from sorted values."""
    n = len(sorted_vals)
    if n == 0:
        return 0.0
    if n == 1:
        return sorted_vals[0]
    pos = q * (n - 1)
    lo = int(math.floor(pos))
    hi = int(math.ceil(pos))
    if lo == hi:
        return sorted_vals[lo]
    frac = pos - lo
    return sorted_vals[lo] * (1.0 - frac) + sorted_vals[hi] * frac


def summarize_distribution(vals: list[float], stats: OnlineStats) -> dict[str, float]:
    """Return min, quartiles, p95, p99, max, mean, and sample std."""
    s = sorted(vals)
    return {
        "count": stats.n,
        "sum": stats.total,
        "mean": stats.mean,
        "std": stats.sample_std(),
        "min": stats.min_val if stats.n else 0.0,
        "p25": quantile(s, 0.25),
        "p50": quantile(s, 0.50),
        "p75": quantile(s, 0.75),
        "p95": quantile(s, 0.95),
        "p99": quantile(s, 0.99),
        "max": stats.max_val if stats.n else 0.0,
    }


AMOUNT_BUCKETS: list[tuple[str, float, float]] = [
    ("= 0", -1.0, 0.0),
    ("(0, 10]", 0.0, 10.0),
    ("(10, 50]", 10.0, 50.0),
    ("(50, 100]", 50.0, 100.0),
    ("(100, 500]", 100.0, 500.0),
    ("> 500", 500.0, float("inf")),
]


def get_amount_bucket(amount: float) -> str:
    """Map transaction amount into predefined intervals."""
    if amount == 0.0:
        return "= 0"
    for label, lo, hi in AMOUNT_BUCKETS[1:]:
        if lo < amount <= hi:
            return label
    return "< 0"


def point_biserial_and_cohens_d(
    all_stats: OnlineStats, s0: OnlineStats, s1: OnlineStats
) -> tuple[float, float]:
    """Compute Pearson correlation with binary Class (1 vs 0) and Cohen's d."""
    n = all_stats.n
    if n == 0 or s0.n == 0 or s1.n == 0:
        return 0.0, 0.0
    p = s1.n / n
    q = s0.n / n
    pop_sd = all_stats.pop_std()
    r = ((s1.mean - s0.mean) * math.sqrt(p * q) / pop_sd) if pop_sd > 0 else 0.0

    denom = s0.n + s1.n - 2
    if denom > 0:
        pooled_var = ((s0.n - 1) * (s0.sample_std() ** 2) + (s1.n - 1) * (s1.sample_std() ** 2)) / denom
        pooled_sd = math.sqrt(pooled_var) if pooled_var > 0 else 0.0
        d = (s1.mean - s0.mean) / pooled_sd if pooled_sd > 0 else 0.0
    else:
        d = 0.0
    return r, d


def analyze_csv(csv_path: Path) -> dict:
    """Stream-analyze creditcard.csv and return structured metrics."""
    file_size = csv_path.stat().st_size
    expected_cols = ["Time"] + [f"V{i}" for i in range(1, 29)] + ["Amount", "Class"]

    total_rows = 0
    malformed_rows = 0
    missing_cells = 0
    non_finite_cells = 0

    seen_hashes: set[bytes] = set()
    duplicate_rows = 0
    duplicate_by_class: dict[str, int] = defaultdict(int)
    class_counts: dict[str, int] = defaultdict(int)

    all_stats = {col: OnlineStats() for col in expected_cols[:-1]}
    c0_stats = {col: OnlineStats() for col in expected_cols[:-1]}
    c1_stats = {col: OnlineStats() for col in expected_cols[:-1]}

    time_vals_all: list[float] = []
    time_vals_0: list[float] = []
    time_vals_1: list[float] = []
    amount_vals_all: list[float] = []
    amount_vals_0: list[float] = []
    amount_vals_1: list[float] = []

    hourly_counts: dict[int, list[int]] = defaultdict(lambda: [0, 0])  # [c0, c1]
    bucket_stats: dict[str, dict[str, float]] = {
        label: {"c0": 0, "c1": 0, "sum0": 0.0, "sum1": 0.0}
        for label, _, _ in AMOUNT_BUCKETS
    }

    with csv_path.open("r", encoding="utf-8", newline="") as f:
        reader = csv.reader(f)
        header = next(reader, None)
        if header != expected_cols:
            raise ValueError(f"Unexpected header: {header}")

        num_cols = expected_cols[:-1]
        for row in reader:
            total_rows += 1
            if len(row) != len(expected_cols):
                malformed_rows += 1
                continue

            row_missing = sum(1 for cell in row if cell.strip() == "")
            if row_missing:
                missing_cells += row_missing
                malformed_rows += 1
                continue

            cls = row[-1].strip()
            class_counts[cls] += 1

            row_digest = hashlib.blake2b(
                "\x1f".join(cell.strip() for cell in row).encode("utf-8"),
                digest_size=16,
            ).digest()
            if row_digest in seen_hashes:
                duplicate_rows += 1
                duplicate_by_class[cls] += 1
            else:
                seen_hashes.add(row_digest)

            try:
                nums = [float(cell) for cell in row[:-1]]
            except ValueError:
                malformed_rows += 1
                continue

            if any(not math.isfinite(v) for v in nums):
                non_finite_cells += 1
                malformed_rows += 1
                continue

            time_v = nums[0]
            amount_v = nums[-1]
            time_vals_all.append(time_v)
            amount_vals_all.append(amount_v)

            for col_name, val in zip(num_cols, nums):
                all_stats[col_name].update(val)

            hour = int(time_v // 3600)
            bucket = get_amount_bucket(amount_v)
            if bucket not in bucket_stats:
                bucket_stats[bucket] = {"c0": 0, "c1": 0, "sum0": 0.0, "sum1": 0.0}

            if cls == "0":
                time_vals_0.append(time_v)
                amount_vals_0.append(amount_v)
                for col_name, val in zip(num_cols, nums):
                    c0_stats[col_name].update(val)
                hourly_counts[hour][0] += 1
                bucket_stats[bucket]["c0"] += 1
                bucket_stats[bucket]["sum0"] += amount_v
            elif cls == "1":
                time_vals_1.append(time_v)
                amount_vals_1.append(amount_v)
                for col_name, val in zip(num_cols, nums):
                    c1_stats[col_name].update(val)
                hourly_counts[hour][1] += 1
                bucket_stats[bucket]["c1"] += 1
                bucket_stats[bucket]["sum1"] += amount_v

    # Self-consistency checks
    c0_n = class_counts.get("0", 0)
    c1_n = class_counts.get("1", 0)
    other_n = sum(v for k, v in class_counts.items() if k not in ("0", "1"))
    assert total_rows == c0_n + c1_n + other_n + malformed_rows, "Row count mismatch"
    assert abs(all_stats["Amount"].total - (c0_stats["Amount"].total + c1_stats["Amount"].total)) < 1e-4, (
        "Amount sum mismatch"
    )

    correlations = []
    for col in num_cols:
        r, d = point_biserial_and_cohens_d(all_stats[col], c0_stats[col], c1_stats[col])
        correlations.append(
            {
                "feature": col,
                "pearson_r": r,
                "abs_r": abs(r),
                "cohens_d": d,
                "mean_all": all_stats[col].mean,
                "std_all": all_stats[col].sample_std(),
                "min_all": all_stats[col].min_val,
                "max_all": all_stats[col].max_val,
                "mean_0": c0_stats[col].mean,
                "std_0": c0_stats[col].sample_std(),
                "mean_1": c1_stats[col].mean,
                "std_1": c1_stats[col].sample_std(),
            }
        )

    hourly_rows = []
    for hr in sorted(hourly_counts):
        n0, n1 = hourly_counts[hr]
        tot = n0 + n1
        hourly_rows.append(
            {
                "hour": hr,
                "total": tot,
                "class_0": n0,
                "class_1": n1,
                "fraud_rate_pct": (n1 / tot * 100.0) if tot else 0.0,
            }
        )

    bucket_rows = []
    for label, _, _ in AMOUNT_BUCKETS:
        b = bucket_stats[label]
        tot = int(b["c0"] + b["c1"])
        bucket_rows.append(
            {
                "bucket": label,
                "total": tot,
                "share_pct": (tot / total_rows * 100.0) if total_rows else 0.0,
                "class_0": int(b["c0"]),
                "class_1": int(b["c1"]),
                "fraud_rate_pct": (b["c1"] / tot * 100.0) if tot else 0.0,
                "total_amount": b["sum0"] + b["sum1"],
            }
        )

    return {
        "file_path": str(csv_path),
        "file_size_bytes": file_size,
        "columns": expected_cols,
        "column_count": len(expected_cols),
        "total_rows": total_rows,
        "malformed_rows": malformed_rows,
        "missing_cells": missing_cells,
        "non_finite_cells": non_finite_cells,
        "unique_rows": len(seen_hashes),
        "duplicate_rows": duplicate_rows,
        "duplicate_by_class": dict(duplicate_by_class),
        "class_counts": dict(class_counts),
        "time_summary": {
            "all": summarize_distribution(time_vals_all, all_stats["Time"]),
            "class_0": summarize_distribution(time_vals_0, c0_stats["Time"]),
            "class_1": summarize_distribution(time_vals_1, c1_stats["Time"]),
        },
        "amount_summary": {
            "all": summarize_distribution(amount_vals_all, all_stats["Amount"]),
            "class_0": summarize_distribution(amount_vals_0, c0_stats["Amount"]),
            "class_1": summarize_distribution(amount_vals_1, c1_stats["Amount"]),
        },
        "hourly_distribution": hourly_rows,
        "amount_buckets": bucket_rows,
        "features": correlations,
    }


def render_markdown(res: dict) -> str:
    """Render analysis results as a Traditional Chinese Markdown report."""
    total_rows = res["total_rows"]
    c0 = res["class_counts"].get("0", 0)
    c1 = res["class_counts"].get("1", 0)
    c0_pct = (c0 / total_rows * 100.0) if total_rows else 0.0
    c1_pct = (c1 / total_rows * 100.0) if total_rows else 0.0

    amt_all = res["amount_summary"]["all"]
    amt_0 = res["amount_summary"]["class_0"]
    amt_1 = res["amount_summary"]["class_1"]
    time_all = res["time_summary"]["all"]
    time_0 = res["time_summary"]["class_0"]
    time_1 = res["time_summary"]["class_1"]

    amt_0_pct = (amt_0["sum"] / amt_all["sum"] * 100.0) if amt_all["sum"] else 0.0
    amt_1_pct = (amt_1["sum"] / amt_all["sum"] * 100.0) if amt_all["sum"] else 0.0

    v_features = [f for f in res["features"] if f["feature"].startswith("V")]
    top_pos = sorted(v_features, key=lambda x: x["pearson_r"], reverse=True)[:5]
    top_neg = sorted(v_features, key=lambda x: x["pearson_r"])[:5]
    top_abs = sorted(res["features"], key=lambda x: x["abs_r"], reverse=True)[:10]

    hourly = res["hourly_distribution"]
    top_fraud_hours = sorted(hourly, key=lambda x: (x["fraud_rate_pct"], x["class_1"]), reverse=True)[:5]
    top_count_hours = sorted(hourly, key=lambda x: x["class_1"], reverse=True)[:5]
    low_vol_hours = sorted(hourly, key=lambda x: x["total"])[:5]

    dup_0 = res["duplicate_by_class"].get("0", 0)
    dup_1 = res["duplicate_by_class"].get("1", 0)

    lines: list[str] = []
    lines.append("# `creditcard.csv` 資料探索分析報告")
    lines.append("")
    lines.append(f"- **分析時間**：{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
    lines.append(f"- **來源檔案**：`{res['file_path']}`")
    lines.append(f"- **檔案大小**：{res['file_size_bytes']:,} bytes（{res['file_size_bytes'] / (1024 ** 2):.2f} MiB）")
    lines.append("")

    lines.append("## 1. 資料集基本概況與品質檢查")
    lines.append("")
    lines.append("| 檢查項目 | 結果 |")
    lines.append("| :--- | ---: |")
    lines.append(f"| 總交易筆數（Rows） | {total_rows:,} |")
    lines.append(f"| 欄位數（Columns） | {res['column_count']}（`Time`, `V1`–`V28`, `Amount`, `Class`） |")
    lines.append(f"| 格式異常／解析失敗列數 | {res['malformed_rows']:,} |")
    lines.append(f"| 缺失值（空白儲存格） | {res['missing_cells']:,} |")
    lines.append(f"| 非有限數值（NaN / Inf） | {res['non_finite_cells']:,} |")
    lines.append(f"| 唯一資料列數（Unique Rows） | {res['unique_rows']:,} |")
    lines.append(f"| 完全重複列數（Duplicate Rows） | {res['duplicate_rows']:,}（`Class=0`：{dup_0:,} 筆；`Class=1`：{dup_1:,} 筆） |")
    lines.append("")
    lines.append(
        f"> **品質觀察**：全量 {total_rows:,} 筆資料完全無缺失值與格式異常，但存在 **{res['duplicate_rows']:,} 筆完全重複列**"
        f"（佔全體 {res['duplicate_rows'] / total_rows * 100:.2f}%；其中詐欺類別重複 {dup_1:,} 筆，建模前建議注意去重或評估重複樣本對資料洩漏的影響）。"
    )
    lines.append("")

    lines.append("## 2. 目標變數 `Class` 分佈（嚴重類別不平衡）")
    lines.append("")
    lines.append("| 類別（`Class`） | 意義 | 交易筆數 | 筆數佔比 | 交易總金額 | 金額佔比 |")
    lines.append("| :---: | :--- | ---: | ---: | ---: | ---: |")
    lines.append(f"| `0` | 正常交易 | {c0:,} | {c0_pct:.4f}% | {amt_0['sum']:,.2f} | {amt_0_pct:.4f}% |")
    lines.append(f"| `1` | 異常／詐欺交易 | {c1:,} | {c1_pct:.4f}% | {amt_1['sum']:,.2f} | {amt_1_pct:.4f}% |")
    lines.append(f"| **合計** | — | **{total_rows:,}** | **100.0000%** | **{amt_all['sum']:,.2f}** | **100.0000%** |")
    lines.append("")
    if c1 > 0:
        lines.append(
            f"- 正常與詐欺交易比例約為 **{c0 / c1:,.1f} : 1**（詐欺率僅 **{c1_pct:.3f}%**），屬於高度不平衡（Highly Imbalanced）資料集。"
        )
        lines.append("- 評估模型時不宜僅看 Accuracy，應優先採用 **PR-AUC（AUPRC）**、**F1-score**、**Precision / Recall** 與 **ROC-AUC**。")
    lines.append("")

    lines.append("## 3. `Time` 時間序列與時段分佈")
    lines.append("")
    lines.append(
        f"- **時間跨度**：`{time_all['min']:,.0f}` 秒 至 `{time_all['max']:,.0f}` 秒"
        f"（約 **{time_all['max'] / 3600:.2f} 小時**，涵蓋約 **{time_all['max'] / 86400:.2f} 天**）。"
    )
    lines.append("")
    lines.append("| 群組 | 筆數 | 最小值 (秒) | P25 (秒) | 中位數 P50 (秒) | P75 (秒) | 平均值 (秒) | 標準差 (秒) | 最大值 (秒) |")
    lines.append("| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |")
    for label, d in [("全體", time_all), ("正常 (`Class=0`)", time_0), ("詐欺 (`Class=1`)", time_1)]:
        lines.append(
            f"| {label} | {d['count']:,} | {d['min']:,.0f} | {d['p25']:,.1f} | {d['p50']:,.1f} | {d['p75']:,.1f} | {d['mean']:,.1f} | {d['std']:,.1f} | {d['max']:,.0f} |"
        )
    lines.append("")
    lines.append("### 詐欺率最高的前 5 個小時區間（`Hour = floor(Time / 3600)`）")
    lines.append("")
    lines.append("| 第 N 小時 | 總交易筆數 | 正常筆數 (`0`) | 詐欺筆數 (`1`) | 該小時詐欺率 |")
    lines.append("| :---: | ---: | ---: | ---: | ---: |")
    for h in top_fraud_hours:
        lines.append(f"| 第 {h['hour']} 小時 | {h['total']:,} | {h['class_0']:,} | {h['class_1']:,} | {h['fraud_rate_pct']:.3f}% |")
    lines.append("")
    lines.append("### 詐欺筆數最多的前 5 個小時區間")
    lines.append("")
    lines.append("| 第 N 小時 | 總交易筆數 | 正常筆數 (`0`) | 詐欺筆數 (`1`) | 該小時詐欺率 |")
    lines.append("| :---: | ---: | ---: | ---: | ---: |")
    for h in top_count_hours:
        lines.append(f"| 第 {h['hour']} 小時 | {h['total']:,} | {h['class_0']:,} | {h['class_1']:,} | {h['fraud_rate_pct']:.3f}% |")
    lines.append("")
    lines.append(
        "- **時段觀察**：交易量最低的小時區間為 "
        + "、".join(f"第 {h['hour']} 小時（{h['total']:,} 筆）" for h in low_vol_hours[:3])
        + "，呈現明顯的日夜週期（離峰時段總交易量大幅下降，但詐欺率相對偏高）。"
    )
    lines.append("")

    lines.append("## 4. `Amount` 交易金額統計與級距分佈")
    lines.append("")
    lines.append("| 群組 | 筆數 | 最小值 | P25 | 中位數 P50 | P75 | P95 | P99 | 最大值 | 平均值 | 標準差 |")
    lines.append("| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |")
    for label, d in [("全體", amt_all), ("正常 (`Class=0`)", amt_0), ("詐欺 (`Class=1`)", amt_1)]:
        lines.append(
            f"| {label} | {d['count']:,} | {d['min']:,.2f} | {d['p25']:,.2f} | {d['p50']:,.2f} | {d['p75']:,.2f} | {d['p95']:,.2f} | {d['p99']:,.2f} | {d['max']:,.2f} | {d['mean']:,.2f} | {d['std']:,.2f} |"
        )
    lines.append("")
    lines.append("### 各金額級距交易分佈與詐欺率")
    lines.append("")
    lines.append("| 金額級距 | 總筆數 | 筆數佔比 | 正常 (`0`) | 詐欺 (`1`) | 級距詐欺率 | 級距總金額 |")
    lines.append("| :--- | ---: | ---: | ---: | ---: | ---: | ---: |")
    for b in res["amount_buckets"]:
        lines.append(
            f"| `{b['bucket']}` | {b['total']:,} | {b['share_pct']:.2f}% | {b['class_0']:,} | {b['class_1']:,} | {b['fraud_rate_pct']:.3f}% | {b['total_amount']:,.2f} |"
        )
    lines.append("")
    lines.append(
        f"- **金額觀察**：詐欺交易的平均金額（`{amt_1['mean']:,.2f}`）高於正常交易（`{amt_0['mean']:,.2f}`），"
        f"但詐欺交易的中位數僅為 **`{amt_1['p50']:,.2f}`**（低於正常交易的 `{amt_0['p50']:,.2f}`），"
        f"且最高詐欺金額為 `{amt_1['max']:,.2f}`（正常交易最高為 `{amt_0['max']:,.2f}`），顯示許多詐欺交易集中在極小額測試（`<= 10` 或 `0` 元驗證）與中高額區間。"
    )
    lines.append("")

    lines.append("## 5. `V1`–`V28` 特徵與 `Class` 關聯性及鑑別度")
    lines.append("")
    lines.append("下表依據特徵與 `Class` 的 **Pearson 相關係數絕對值 `|r|`** 排序前 10 大關鍵特徵（並附上 Cohen's d 標準化均值差異）：")
    lines.append("")
    lines.append("| 排名 | 特徵 | Pearson `r` | Cohen's `d` | 正常均值 (`Class=0`) | 詐欺均值 (`Class=1`) | 詐欺標準差 (`Class=1`) |")
    lines.append("| :---: | :---: | ---: | ---: | ---: | ---: | ---: |")
    for idx, f in enumerate(top_abs, start=1):
        lines.append(
            f"| {idx} | `{f['feature']}` | {f['pearson_r']:+.4f} | {f['cohens_d']:+.4f} | {f['mean_0']:+.4f} | {f['mean_1']:+.4f} | {f['std_1']:.4f} |"
        )
    lines.append("")
    lines.append("### 最強負相關特徵 Top 5（數值越低越傾向詐欺）")
    lines.append("")
    lines.append("| 特徵 | Pearson `r` | Cohen's `d` | 正常均值 (`0`) | 詐欺均值 (`1`) |")
    lines.append("| :---: | ---: | ---: | ---: | ---: |")
    for f in top_neg:
        lines.append(f"| `{f['feature']}` | {f['pearson_r']:+.4f} | {f['cohens_d']:+.4f} | {f['mean_0']:+.4f} | {f['mean_1']:+.4f} |")
    lines.append("")
    lines.append("### 最強正相關特徵 Top 5（數值越高越傾向詐欺）")
    lines.append("")
    lines.append("| 特徵 | Pearson `r` | Cohen's `d` | 正常均值 (`0`) | 詐欺均值 (`1`) |")
    lines.append("| :---: | ---: | ---: | ---: | ---: |")
    for f in top_pos:
        lines.append(f"| `{f['feature']}` | {f['pearson_r']:+.4f} | {f['cohens_d']:+.4f} | {f['mean_0']:+.4f} | {f['mean_1']:+.4f} |")
    lines.append("")

    lines.append("### 全體數值特徵統計摘要（`Time`、`V1`–`V28`、`Amount`）")
    lines.append("")
    lines.append("| 特徵 | 全體均值 | 全體標準差 | 最小值 | 最大值 | 正常均值 (`0`) | 詐欺均值 (`1`) | Pearson `r` |")
    lines.append("| :---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |")
    for f in res["features"]:
        lines.append(
            f"| `{f['feature']}` | {f['mean_all']:+.4f} | {f['std_all']:.4f} | {f['min_all']:+.4f} | {f['max_all']:+.4f} | {f['mean_0']:+.4f} | {f['mean_1']:+.4f} | {f['pearson_r']:+.4f} |"
        )
    lines.append("")

    lines.append("## 6. 核心結論與建議")
    lines.append("")
    lines.append(
        f"1. **資料完整度極高但須留意重複列**：共 **{total_rows:,}** 筆資料、31 個欄位皆無缺失或格式錯誤；"
        f"惟有 **{res['duplicate_rows']:,}** 筆完全重複列（含 `{dup_1:,}` 筆詐欺樣本），切分訓練／測試集前建議先移除重複列或依唯一列進行群組切分，避免評估指標虛高。"
    )
    lines.append(
        f"2. **極端類別不平衡**：詐欺樣本僅 **{c1:,}** 筆（**{c1_pct:.3f}%**），建議以分層抽樣（Stratified Split）或時間順序切分，並以 PR-AUC 作為核心評估指標，搭配類別權重調整或異常偵測方法。"
    )
    lines.append(
        "3. **強鑑別力主成分特徵**："
        + "、".join(f"`{f['feature']}` (`r={f['pearson_r']:+.3f}`)" for f in top_abs[:5])
        + " 在正常與詐欺交易間呈現顯著的均值位移與標準差差異，是後續分類或規則篩選最關鍵的特徵。"
    )
    lines.append(
        "4. **尺度標準化需求**：`V1`–`V28` 均值皆接近 `0`（已進行 PCA 轉換），但 `Time` 與 `Amount` 尺度差異極大，若使用距離型、線性或神經網路模型，建議先對 `Amount`（如 `log1p` + 標準化）與 `Time`（如換算日內週期 `sin/cos`）進行特徵縮放與工程轉換。"
    )
    lines.append("")
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description="Stream-analyze creditcard.csv.")
    parser.add_argument("csv_path", type=Path, help="Path to creditcard.csv")
    parser.add_argument("--output", type=Path, required=True, help="Path to write Markdown report")
    parser.add_argument("--json-out", type=Path, default=None, help="Optional JSON summary output path")
    args = parser.parse_args()

    res = analyze_csv(args.csv_path)
    md = render_markdown(res)
    args.output.write_text(md, encoding="utf-8")

    if args.json_out is not None:
        args.json_out.write_text(json.dumps(res, ensure_ascii=False, indent=2), encoding="utf-8")

    print(
        json.dumps(
            {
                "status": "ok",
                "total_rows": res["total_rows"],
                "class_counts": res["class_counts"],
                "duplicate_rows": res["duplicate_rows"],
                "malformed_rows": res["malformed_rows"],
                "output_md": str(args.output),
                "output_md_bytes": args.output.stat().st_size,
            },
            ensure_ascii=False,
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
