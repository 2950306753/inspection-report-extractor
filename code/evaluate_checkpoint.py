"""兼容入口：不修改旧评测器，评测本地checkpoint。"""
import argparse
import json
from pathlib import Path
import sys


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--cache', type=Path, required=True)
    parser.add_argument('--reports', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    from code import config
    sys.modules.setdefault('config', config)
    from code.evaluator import evaluate
    from code.output.finals_generator import load_checkpoint
    paths = [str(p) for p in args.reports.rglob('*')
             if p.suffix.lower() in ('.doc', '.docx') and not p.name.startswith('~$')]
    result = evaluate(load_checkpoint(args.cache), report_paths=paths)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open('x', encoding='utf-8') as stream:
        json.dump(result, stream, ensure_ascii=False, indent=2)
    print({k: v for k, v in result.items() if k != 'details'})


if __name__ == '__main__':
    main()
