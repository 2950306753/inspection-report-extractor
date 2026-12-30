# -*- coding: utf-8 -*-
"""可打包入口：python -m code.predict；仅复用解析、转换、抽取和离线导出。"""

import argparse
import json
import os
import sys
import tempfile
from pathlib import Path

from code.output.finals_generator import (
    DEFAULT_CACHE, DEFAULT_OUTPUT, PROJECT_ROOT, export_results,
    incomplete_reasons, load_checkpoint, output_filename, validate_extraction,
    warn_cached,
)

DEFAULT_INPUT = PROJECT_ROOT / "测试集" / "赛题一第1阶段测试集"


def scan_inputs(path):
    """显式输入优先；不导入构建知识库的扫描器，避免引入向量库依赖。"""
    path = Path(path).resolve()
    if not path.exists():
        raise FileNotFoundError(f"输入不存在：{path}")
    candidates = [path] if path.is_file() else path.rglob("*")
    files = sorted((p for p in candidates if p.is_file()
                    and p.suffix.lower() in (".doc", ".docx")
                    and not p.name.startswith("~$")), key=lambda p: str(p).casefold())
    if not files:
        raise ValueError(f"未发现 .doc/.docx 报告：{path}")
    seen = {}
    for p in files:
        name = output_filename(p.stem).casefold()
        if name in seen:
            raise ValueError(f"输入报告同名，无法唯一配对：{seen[name]} 和 {p}")
        seen[name] = p
    return files


def save_checkpoint(path, predictions):
    """逐份原子替换裸预测字典，成功前保留原缓存，兼容已有脚本。"""
    path = Path(path).resolve()
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as stream:
            json.dump(predictions, stream, ensure_ascii=False, indent=1)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def predict_files(files, predictions, cache_path, rules_only=False):
    """串行处理未缓存报告；终止类异常原样上抛，不继续下一份。"""
    todo = []
    for path in files:
        if path.stem in predictions:
            print(f"[跳过已缓存] {path.stem}")
            warn_cached(path.stem, predictions[path.stem])
        else:
            todo.append(path)
    if not todo:
        return []

    # --export-only 和全缓存命中均不会导入模型客户端或触发转换。
    from code.utils.doc_converter import batch_convert
    from code.parser.report_parser import parse_report
    from code.extractor.entity_extractor import extract_one_report
    from code.utils.llm_client import LLMTerminalError
    from code.config import LLM_CONFIG

    if not rules_only and not LLM_CONFIG.get("api_key"):
        raise ValueError("未配置 LLM_API_KEY；离线请使用 --export-only 或 --rules-only")
    failed = []
    for path in todo:
        errors = []
        try:
            original = str(path)
            converted = batch_convert([original]).get(original)
            if not converted:
                raise ValueError("文档转换失败或命中转换失败名单")
            report = parse_report(converted, use_cache=True, orig_path=original)
            result = extract_one_report(report, use_llm=not rules_only, errors=errors)
            validate_extraction(result)
            if errors or result.get("errors") or result.get("_errors"):
                raise ValueError(f"抽取不完整，不写入成功缓存：{errors or result.get('errors') or result.get('_errors')}")
            if not rules_only:
                reasons = incomplete_reasons(result)
                if reasons:
                    raise ValueError("抽取不完整，不写入成功缓存：" + "；".join(reasons))
        except LLMTerminalError:
            # 不吞成普通失败、不缓存当前残缺结果、不再处理其余报告。
            raise
        except Exception as exc:
            failed.append(path.stem)
            print(f"[失败，不缓存] {path.stem}：{exc}", file=sys.stderr)
            continue
        updated = dict(predictions)
        updated[path.stem] = result
        save_checkpoint(cache_path, updated)
        predictions[path.stem] = result
        print(f"[已保存{'规则结果' if rules_only else '预测'}] {path.stem}")
    return failed


def main(argv=None):
    parser = argparse.ArgumentParser(description="从报告生成同名 DOCX，断点续跑；缺省调用已配置的 LLM")
    parser.add_argument("--input", type=Path, help="单份报告或目录；预测缺省为当前阶段测试集")
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT, help="DOCX 输出目录")
    parser.add_argument("--cache", type=Path, default=DEFAULT_CACHE, help="裸预测字典 checkpoint 路径")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--rules-only", action="store_true", help="只抽规则字段，不调用 LLM；建议使用独立缓存")
    mode.add_argument("--export-only", action="store_true", help="只读 checkpoint 导出，不解析原报告、不调用模型")
    args = parser.parse_args(argv)
    try:
        predictions = load_checkpoint(args.cache, missing_ok=not args.export_only)
        files = scan_inputs(args.input or DEFAULT_INPUT) if args.input or not args.export_only else None
        if files:
            for path in files:
                if (args.output / output_filename(path.stem)).resolve() == path.resolve():
                    raise ValueError("输出会覆盖原始报告，请使用独立 --output 目录")
        if args.rules_only:
            print("[规则模式] 软字段不生成；请使用独立 --cache，避免将规则结果用于正式 LLM 续跑", file=sys.stderr)
        failed = []
        if not args.export_only:
            failed = predict_files(files, predictions, args.cache, args.rules_only)
        if files:
            missing = [p.stem for p in files if p.stem not in predictions]
            if args.export_only and missing:
                raise ValueError("checkpoint 缺少输入报告：" + "、".join(missing))
            selected = {p.stem: predictions[p.stem] for p in files if p.stem in predictions}
        else:
            selected = predictions
        if selected:
            export_results(selected, args.output)
        else:
            raise ValueError("没有可导出的成功结果")
        if failed:
            print(f"{len(failed)} 份失败，已保存其他成功结果；修复原因后可续跑", file=sys.stderr)
            return 1
    except (OSError, ValueError) as exc:
        print(f"运行失败：{exc}", file=sys.stderr)
        return 1
    # LLMTerminalError 是 RuntimeError：不被上面的常规错误分支吞掉。
    return 0


if __name__ == "__main__":
    sys.exit(main())
