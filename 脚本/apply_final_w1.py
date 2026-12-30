# -*- coding: utf-8 -*-
"""把 数据/final_w1_outputs 的 LLM 产出应用到 result/final_test_cache.json（备份+原子写）。"""
import json
import os
import shutil
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CACHE = ROOT / "result" / "final_test_cache.json"
W1 = ROOT / "数据" / "final_w1_outputs"


def load(path):
    with path.open(encoding="utf-8-sig") as f:
        return json.load(f)


def main():
    cache = load(CACHE)
    keys = set(cache)
    applied, skipped = [], []
    for p in sorted(W1.glob("*.json")):
        stem = p.stem
        if stem not in keys:
            skipped.append((stem, "缓存无同名键"))
            continue
        w1 = load(p)
        pred = cache[stem]
        c = w1.get("conclusion") or {}
        for field in ("病害发展趋势与具体说明", "总体结论", "主要风险点", "建议"):
            if c.get(field):
                pred["brief_info"][field] = c[field]
        adv = w1.get("advice") or {}
        pred["suggestions"] = [
            {"序号": str(i + 1), "建议类别": it.get("建议类别", ""),
             "建议内容": it.get("建议内容", ""), "病害部位": it.get("病害部位", "")}
            for i, it in enumerate(adv.get("建议明细") or [])]
        for field in ("病害成因", "处置建议", "安全影响"):
            if adv.get(field):
                pred["sections"][field] = adv[field]
        diseases = pred.get("diseases") or []
        cmp_list = w1.get("compare")
        if w1.get("compare_done") == 1 and isinstance(cmp_list, list):
            if len(cmp_list) != len(diseases):
                skipped.append((stem, f"compare {len(cmp_list)} != diseases {len(diseases)}"))
            for i, row in enumerate(diseases):
                if i >= len(cmp_list):
                    break
                rec = cmp_list[i]
                row["是否新增"] = rec["是否新增"]
                row["上一次定检状态"] = rec["上一次定检状态"]
                row["发展程度"] = rec["发展程度"]
        else:
            # 无历次检测记录（无对比年度）：标签口径为 是否新增=否、上一次定检状态=无、发展程度=无
            for row in diseases:
                row["是否新增"] = "否"
                row["上一次定检状态"] = "无"
                row["发展程度"] = "无"
        applied.append(stem)

    stamp = datetime.now().strftime("%Y%m%dT%H%M%S%fZ")
    backup = CACHE.with_suffix(CACHE.suffix + f".bak.w1apply.{stamp}")
    shutil.copy2(CACHE, backup)
    tmp = CACHE.with_suffix(CACHE.suffix + ".tmp")
    with tmp.open("w", encoding="utf-8-sig") as f:
        json.dump(cache, f, ensure_ascii=False, indent=1)
    os.replace(tmp, CACHE)
    print(f"应用 {len(applied)} 份；备份 {backup.name}")
    if skipped:
        print("跳过/警告：")
        for s, why in skipped:
            print("  ", s, why)


if __name__ == "__main__":
    sys.exit(main())
