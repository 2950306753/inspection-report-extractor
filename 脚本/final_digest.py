# -*- coding: utf-8 -*-
"""打印 数据/final_inputs/<stem>.json 的紧凑摘要（UTF-8 落盘，避免控制台编码问题）。
用法: py -3.13 脚本/final_digest.py <stem1> [stem2 ...]
输出写入 数据/_digest_out.txt，用 Read 工具查看。
"""
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent / "数据" / "final_inputs"
OUT = Path(__file__).resolve().parent.parent / "数据" / "_digest_out.txt"

CAP_LIST = 18      # 病害清单最多打印行数
CAP_RAW = 22       # 上一次原文/处置建议原文最多打印行数


def cut(text, start, end):
    i = text.find(start)
    j = text.find(end, i + len(start)) if i >= 0 else -1
    if i < 0:
        return ""
    return text[i + len(start):j if j >= 0 else len(text)].strip()


def cap_block(text, n):
    lines = [ln for ln in text.splitlines() if ln.strip()]
    if len(lines) <= n:
        return text.strip()
    return "\n".join(lines[:n]) + "\n……（共%d条，其余略）" % len(lines)


def score_line(cp):
    m = re.search(r"- 评分情况：(.+)", cp)
    return m.group(1) if m else ""


def digest(data):
    out = ["stem: %s | unlocked: %s" % (data.get("stem"), data.get("unlocked_count"))]
    ap = data.get("advice_prompt") or ""
    cp = data.get("conclusion_prompt") or ""
    mp = data.get("compare_prompt")
    if ap:
        out.append("[病害清单] " + cap_block(
            cut(ap, "【该桥病害清单】", "【报告中处置建议相关原文】"), CAP_LIST).replace("\n", " | "))
        out.append("[处置建议原文] " + cap_block(
            cut(ap, "【报告中处置建议相关原文】", "【任务】"), CAP_RAW).replace("\n", " | "))
    if mp:
        out.append("[评分] " + score_line(cp))
        out.append("[对比·本次清单] " + cut(
            mp, "【本次病害清单】", "【上一次检测状况原文资料】").strip().replace("\n", " | "))
        raw = cut(mp, "【上一次检测状况原文资料】", "【判断规则】")
        out.append("[上一次原文] " + cap_block(raw, CAP_RAW).replace("\n", " | "))
        i = raw.find("位置 | 上一次检测结果")
        if i >= 0:
            out.append("[对比表] " + raw[i:].replace("\n", " | "))
    elif cp:
        out.append("[检测数据] " + cap_block(
            cut(cp, "【该桥检测数据】", "【任务】"), CAP_LIST + 8).replace("\n", " | "))
    return "\n".join(out)


def main():
    buf = []
    for stem in sys.argv[1:]:
        p = ROOT / (stem + ".json")
        if not p.exists():
            buf.append("!! missing: %s" % p)
            continue
        buf.append("=" * 70)
        buf.append(digest(json.loads(p.read_text(encoding="utf-8"))))
    text = "\n\n".join(buf)
    OUT.write_text(text, encoding="utf-8")
    print("written %d bytes" % len(text.encode("utf-8")))


if __name__ == "__main__":
    main()
