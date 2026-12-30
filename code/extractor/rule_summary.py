# -*- coding: utf-8 -*-
"""
规则版"总体结论"生成器（不花一分钱，零 LLM 额度也能用）
==========================================================
背景：标签里的总体结论基本都是同一个套路写的：
    本次定检结果表明，桥面系XX；上部结构XX；下部结构XX。
    整体技术状况评定为X级，属X状态。
评分用"字符集合相似度"，所以只要从病害表里把词按同样骨架拼出来，
字符重叠就很高。离线实验（79份配对）：规则版 55.06% > LLM版 44.94%。

用法（小白版）：
    rep = parse_report(...)          # 解析报告拿到病害表
    diseases = rep['diseases']       # 每行有 section / part / dtype / desc
    text = rule_conclusion(diseases, grade)   # grade 是总体等级，如 "B级"
"""
import re
import collections

# 同(部位,类型)组内最多保留几条：实验得出 K=5 时 F1 最优
# （标签爱合并写同类病害，报告逐条一行，多出的行注定是多报）
GROUP_KEEP_K = 5


def part_group(section, part):
    """判定一条病害属于三大部位（桥面系/上部结构/下部结构）的哪一块。
    先看病害表所属章节标题，章节不认识时再看构件名关键词兜底。"""
    s = section or ""
    if "桥面系" in s:
        return "桥面系"
    if "上部" in s:
        return "上部结构"
    if "下部" in s or "支座" in s:
        return "下部结构"
    p = part or ""
    if re.search(r"桥面|铺装|伸缩缝|泄水|排水|栏杆|护栏|人行道|路灯|标识", p):
        return "桥面系"
    if re.search(r"墩|台|盖梁|支座|基础|承台|系梁", p):
        return "下部结构"
    return "上部结构"


def group_phrase(rows, top_n=5):
    """把某部位的病害聚合成短语：'构件+病害类型'用逗号连起来，最多 top_n 个。"""
    cnt = collections.Counter()
    for r in rows:
        comp = (r.get("part") or "").strip()
        dt = (r.get("dtype") or "").strip()
        if not dt:
            continue
        cnt[(comp, dt)] += 1
    items = []
    for (comp, dt), _n in cnt.most_common(top_n):
        seg = f"{comp}{dt}" if comp and comp not in dt else dt
        items.append(seg)
    return "，".join(items)


def status_of(grade):
    """等级 -> 标签常用的状态措辞（从 78 份标签统计出来的对应关系）。"""
    m = re.search(r"([ABCD])级", grade or "")
    if not m:
        if "一类" in (grade or ""):
            return "综合评定为一类，处于良好状态"
        if "二类" in (grade or ""):
            return "综合评定为二类，处于较好状态"
        return ""
    g = m.group(1)
    return {"A": "评定为A级，属完好状态", "B": "评定为B级，属良好状态",
            "C": "评定为C级，属较差状态", "D": "评定为D级，属危险状态"}[g]


def dedupe_diseases(diseases, k=GROUP_KEEP_K):
    """同(部位,类型)组内只留描述最长的 k 条，压掉注定匹配不上的冗余行。
    （验证集实验：K=5 时病害 F1 75.08->83.59，精确 63->85，召回 92->82）"""
    groups = collections.OrderedDict()
    for i, d in enumerate(diseases):
        key = (d.get('病害部位', ''), d.get('病害类型', ''))
        groups.setdefault(key, []).append(i)
    keep = []
    for key, idxs in groups.items():
        if len(idxs) <= k:
            keep.extend(idxs)
        else:
            top = sorted(idxs, key=lambda i: len(diseases[i].get('病害描述', '')),
                         reverse=True)[:k]
            keep.extend(top)
    return [diseases[i] for i in keep]


def rule_conclusion(diseases, grade):
    """主入口：给病害行列表和总体等级，返回规则版总体结论文本。
    diseases 为空时返回空串（调用方自行决定是否保留旧值）。"""
    groups = collections.defaultdict(list)
    for r in diseases:
        groups[part_group(r.get("section"), r.get("part"))].append(r)
    order = ["桥面系", "上部结构", "下部结构"]
    segs = [f"{g}{group_phrase(groups[g])}" for g in order if groups.get(g)]
    if not segs:
        return ""
    text = "本次定检结果表明，" + "；".join(segs) + "。"
    st = status_of(grade)
    if st:
        text += f"整体技术状况{st}。"
    return text
