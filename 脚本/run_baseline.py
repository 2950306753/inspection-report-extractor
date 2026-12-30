# -*- coding: utf-8 -*-
"""30 份训练子集基线：跑完整 LLM 管线并用 code/evaluator.py 打分。

样本：2017年/2018年各 15 份可直接解析（.docx 或已有转换缓存）的报告，
排序后等间隔抽取保证多样性。断点：每份成功即原子写入 数据/baseline/preds/。
额度/认证 terminal 错误立即停止全部调度（llm_client 全局事件），已完成样本保留。
运行：
  set LLM_API_KEY=... && set LLM_MODEL=gpt-6-astra && set LLM_BASE_URL=https://oslovelace.com/v1
  py -3.13 -B 脚本/run_baseline.py            # 跑预测+评测
  py -3.13 -B 脚本/run_baseline.py --eval-only  # 只用已有预测评测
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.dont_write_bytecode = True
sys.path.insert(0, str(ROOT))
# code/evaluator.py 以顶层 `config` 引用 code/config.py，需把 code/ 也加入路径
sys.path.insert(0, str(ROOT / "code"))

from code.config import DOCX_CACHE_DIR, TRAIN_REPORTS_DIR
from code.extractor.entity_extractor import extract_one_report
from code.parser.report_parser import parse_report
from code.utils.doc_converter import _make_cache_name

PER_YEAR = 15
WORKERS = 3
BASELINE_DIR = ROOT / "数据" / "baseline"
PREDS_DIR = BASELINE_DIR / "preds"


def atomic_json(path: Path, value) -> None:
    fd, tmp = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as stream:
            json.dump(value, stream, ensure_ascii=False, indent=1, allow_nan=False)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def pick_samples(per_year: int = PER_YEAR) -> list:
    by_year = {}
    for src in sorted(Path(TRAIN_REPORTS_DIR).rglob("*")):
        if src.suffix.lower() not in (".doc", ".docx"):
            continue
        if src.parent.name not in ("2017年", "2018年"):
            continue
        if src.name.startswith("~$"):
            continue
        usable = src.suffix.lower() == ".docx"
        if not usable:
            converted = Path(DOCX_CACHE_DIR) / (_make_cache_name(str(src)) + ".docx")
            usable = converted.is_file() and converted.stat().st_size > 0
        if usable:
            by_year.setdefault(src.parent.name, []).append(src)
    samples = []
    for year in ("2017年", "2018年"):
        items = by_year.get(year, [])
        if len(items) < per_year:
            raise SystemExit(f"{year} 可用样本不足 {per_year}")
        step = len(items) / per_year
        picked = [items[int(i * step)] for i in range(per_year)]
        samples.extend(picked)
    return samples


def run_one(src: Path, out_dir: Path = None, use_llm: bool = True) -> tuple:
    out_dir = out_dir or PREDS_DIR
    out_path = out_dir / (src.stem + ".json")
    if out_path.exists():
        return src.stem, "cached", None
    if src.suffix.lower() == ".docx":
        converted = src
    else:
        converted = Path(DOCX_CACHE_DIR) / (_make_cache_name(str(src)) + ".docx")
        if not converted.is_file():
            return src.stem, "no-cache", None
    report = parse_report(str(converted), use_cache=True, orig_path=str(src))
    errors: list = []
    try:
        pred = extract_one_report(report, use_llm=use_llm, errors=errors)
    except Exception as exc:
        # LLMTerminalError 会向上传播终止全部调度；其余为单份失败
        raise
    if errors or not pred.get("brief_info", {}).get("总体结论"):
        return src.stem, f"incomplete(errors={errors[:2]})", None
    payload = {
        "brief_info": pred["brief_info"],
        "suggestions": pred["suggestions"],
        "diseases": pred["diseases"],
        "sections": pred["sections"],
    }
    atomic_json(out_path, payload)
    return src.stem, "ok", None


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--eval-only", action="store_true")
    parser.add_argument("--workers", type=int, default=WORKERS)
    parser.add_argument("--preds-dir", type=Path, default=PREDS_DIR)
    parser.add_argument("--summary", type=Path, default=BASELINE_DIR / "summary.json")
    parser.add_argument("--samples", type=int, default=PER_YEAR)
    args = parser.parse_args()
    PREDS_DIR.mkdir(parents=True, exist_ok=True)
    samples = pick_samples(args.samples)
    print(f"样本 {len(samples)} 份；并发 {args.workers}")

    if not args.eval_only:
        from code.utils.llm_client import LLMTerminalError
        done = fail = 0
        try:
            with ThreadPoolExecutor(max_workers=args.workers) as pool:
                futures = {pool.submit(run_one, src, args.preds_dir, True): src for src in samples}
                for fut in as_completed(futures):
                    src = futures[fut]
                    try:
                        stem, status, _ = fut.result()
                    except LLMTerminalError as exc:
                        print(f"[额度/认证终止] 停止全部调度：{exc}")
                        pool.shutdown(wait=False, cancel_futures=True)
                        raise
                    except Exception as exc:
                        fail += 1
                        print(f"FAIL {src.stem[:40]}: {type(exc).__name__} {str(exc)[:80]}")
                        continue
                    done += 1
                    print(f"{status.upper()} {stem[:44]}")
        except LLMTerminalError:
            print("额度不足：已完成样本已保存，稍后可重跑续接。", file=sys.stderr)
            return 2
        print(f"预测完成：成功/缓存 {done}，失败 {fail}")

    # ---- 评测 ----
    from code.evaluator import evaluate
    preds = {}
    for path in sorted(args.preds_dir.glob("*.json")):
        preds[path.stem] = json.loads(path.read_text(encoding="utf-8"))
    paths = [src for src in samples if src.stem in preds]
    summary = evaluate(preds, report_paths=paths)
    args.summary.parent.mkdir(parents=True, exist_ok=True)
    args.summary.write_text(
        json.dumps(summary, ensure_ascii=False, indent=1), encoding="utf-8")
    keys = ["matched_docs", "unmatched_docs", "brief_hard_accuracy", "brief_soft_accuracy",
            "disease_f1", "disease_recall", "disease_precision", "suggestion_f1",
            "suggestion_recall", "suggestion_precision"]
    print("\n==== 基线指标 ====")
    for k in keys:
        print(f"{k}: {summary.get(k)}")
    print("软字段分项:", summary.get("brief_soft_fields"))
    print("对比列:", summary.get("disease_col_accuracy"))
    print("错误归因:", summary.get("error_taxonomy"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
