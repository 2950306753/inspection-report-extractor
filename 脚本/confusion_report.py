# -*- coding: utf-8 -*-
"""对比某一臂的预测与官方标签，输出错配结构（是否新增 / 上一次定检状态 / 发展程度）。

用法: py -3.13 脚本/confusion_report.py <preds_dir>
"""
import json
import sys
import io
from collections import Counter
from pathlib import Path

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8')
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'code'))

from code.evaluator import (build_match_index, parse_label_docx, disease_match,
                            prev_state_ok, is_new_ok, dev_ok, _normalize)


def shape(label: str) -> str:
    n = _normalize(label)
    if not n or n in ('无', '/', '否'):
        return '无'
    return '未发现' if '未发现' in n else '已发现'


def main(preds_dir: str) -> None:
    preds_dir = Path(preds_dir)
    pred_dict = {p.stem: json.loads(p.read_text(encoding='utf-8'))
                 for p in preds_dir.glob('*.json')}
    idx = build_match_index(pred_dict)
    conf = Counter()
    dev_conf = Counter()
    sug_conf = Counter()
    n_rows = 0
    for stem, pred in pred_dict.items():
        if stem not in idx:
            continue
        lab = parse_label_docx(idx[stem]['label'])
        lab_dis = lab.get('diseases') or []
        used = set()
        for pr in pred.get('diseases') or []:
            hit = next((li for li, g in enumerate(lab_dis)
                        if li not in used and disease_match(pr, g)), None)
            if hit is None:
                continue
            used.add(hit)
            g = lab_dis[hit]
            n_rows += 1
            ls = shape(g.get('上一次定检状态', ''))
            ps = shape(pr.get('上一次定检状态', ''))
            okn = is_new_ok(pr.get('是否新增', ''), g.get('是否新增', ''))
            okp = prev_state_ok(pr.get('上一次定检状态', ''), g.get('上一次定检状态', ''))
            okd = dev_ok(pr.get('发展程度', ''), g.get('发展程度', ''))
            conf[(ls, ps, okn, okp)] += 1
            dev_conf[(('pred有发展' if _normalize(pr.get('发展程度', '')) not in ('无', '')
                       else 'pred无发展'),
                      ('lab有发展' if _normalize(g.get('发展程度', '')) not in ('无', '')
                       else 'lab无发展'), okd)] += 1
        # 建议条数
        lsug = lab.get('suggestions') or []
        lc = Counter(s.get('建议类别', '') for s in lsug)
        pc = Counter(s.get('建议类别', '') for s in pred.get('suggestions') or [])
        sug_conf[(tuple(sorted(lc.items())), tuple(sorted(pc.items())))] += 1

    print(f'匹配病害行 {n_rows}')
    print('\n== 上一次定检状态 混淆 (标签形态, 预测形态, 是否新增对, 上次状态对) ==')
    tot_ok = 0
    for k, v in conf.most_common(20):
        print(f'  {k}  x{v}')
        tot_ok += v if k[3] else 0
    print(f'  上一次定检状态 准确率 = {tot_ok}/{n_rows} = {tot_ok/max(n_rows,1)*100:.2f}%')
    print('\n== 发展程度 混淆 ==')
    d_ok = sum(v for k, v in dev_conf.items() if k[2])
    for k, v in dev_conf.most_common(8):
        print(f'  {k}  x{v}')
    print(f'  发展程度 准确率 = {d_ok}/{n_rows} = {d_ok/max(n_rows,1)*100:.2f}%')
    print('\n== 建议 类别计数 不一致的文档 ==')
    bad = [(k, v) for k, v in sug_conf.items() if k[0] != k[1]]
    for (lc, pc), v in bad[:12]:
        print(f'  标签{dict(lc)} 我们{dict(pc)}  x{v}')
    print(f'  不一致 {len(bad)}/{sum(sug_conf.values())}')


if __name__ == '__main__':
    main(sys.argv[1] if len(sys.argv) > 1 else '数据/baseline/preds')
