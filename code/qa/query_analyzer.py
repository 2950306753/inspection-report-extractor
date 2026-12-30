# -*- coding: utf-8 -*-
"""
查询理解模块
============
作用：把用户的自然语言问题，拆解成"要查什么"+"条件"。
思路：先正则规则抽取显式条件（桥梁名/年份/病害类型），
     剩下不好规则的再交给大模型做意图分类。
"""

import re

# 年份匹配："近3年"、"2018-2020"、"2019年"
_YEAR_RANGE_RE = re.compile(r"(近|最近|最近几|近几|前|后)?\s*(\d+)\s*年")
_YEAR_RE = re.compile(r"(\d{4})\s*年")

# 常见病害类型关键词（用于从问题里反推检索条件）
_DISEASE_KEYWORDS = [
    "裂缝", "破损", "露筋", "锈蚀", "渗水", "泛碱", "跳车", "龟裂",
    "坑槽", "沉降", "变形", "堵塞", "缺失", "脱落", "偏移", "剪切",
    "松散", "剥落", "空洞", "挠度", "位移", "错台",
]


def analyze_query(question: str) -> dict:
    """
    分析自然语言问题，提取检索条件。
    返回：
        {
          "intent": "意图类型",
          "bridge": "目标桥梁名（或空）",
          "years": [年份列表],        # 空表示不限制年份
          "year_range": (start, end), # 或年份区间
          "dtype": "病害类型（或空）",
          "keywords": [其他关键词],
        }
    """
    result = {
        "intent": "general",
        "bridge": "",
        "years": [],
        "year_range": None,
        "dtype": "",
        "keywords": [],
    }
    q = question

    # —— 意图判断 ——
    # "哪些"通常是在列举/统计符合条件的对象，归为count意图
    if re.search(r"(?:(?:多|几|多少|统计|共))(个|条|处)", q) or re.search(r"哪些", q):
        result["intent"] = "count"
    elif re.search(r"变化|趋势|对比|发展|增加|减少", q):
        result["intent"] = "trend"
    elif re.search(r"严重|风险|安全|危险|等级", q):
        result["intent"] = "risk"
    elif re.search(r"评分|指数|等级|BCI|打分", q):
        result["intent"] = "score"

    # —— 年份抽取 ——
    # 先找具体年份
    all_years = _YEAR_RE.findall(q)
    if len(all_years) >= 2:
        nums = sorted([int(y) for y in all_years])
        result["year_range"] = (nums[0], nums[-1])
    elif all_years:
        result["years"] = [int(y) for y in all_years]
    # 再找"近N年"
    m = _YEAR_RANGE_RE.search(q)
    if m and result["years"] == [] and result["year_range"] is None:
        n = int(m.group(2))
        # 这里用 2019 作为基准（数据中最新检测年份大致在 2017-2019）
        # 实际跑的时候会按知识库最新年份动态算
        result["year_range"] = (2019 - n + 1, 2019)

    # —— 病害类型抽取 ——
    for kw in _DISEASE_KEYWORDS:
        if kw in q:
            result["dtype"] = kw
            break

    # —— 桥梁名抽取 ——
    # 策略："xxx大桥/中桥/小桥/天桥" 或文档名特征
    m = re.search(r"([\u4e00-\u9fa5A-Za-z0-9（）()\+]+?(?:大桥|中桥|小桥|天桥|立交桥|立交|通道桥|桥式通道|跨线桥|匝道桥|隧道))", q)
    if m:
        result["bridge"] = m.group(1)

    return result
