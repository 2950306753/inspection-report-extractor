# -*- coding: utf-8 -*-
"""
结构化知识库
============
作用：把所有报告里抽出来的"表格型数据"（评分、病害清单）存成
     两张标准数据表（pandas DataFrame），支持精准的多条件筛选。

为什么需要它（小白版）：
  向量检索擅长"找意思相近的文字"，但不擅长精确回答
  "白房子中桥2019年的总体评分是多少" 这种问题。
  这类问题就该查表——就像查 Excel 一样，按条件筛出行来。
  所以结构化库和向量库是"左右手"，各管一段。

两张核心表：
  scores_df   —— 每行一座桥一次检测的评分记录
  diseases_df —— 每行一条病害记录
"""

import os
import pandas as pd

from code.config import KB_DIR

# 两张表在硬盘上的存档文件名
SCORES_CSV = os.path.join(KB_DIR, "scores.csv")
DISEASES_CSV = os.path.join(KB_DIR, "diseases.csv")


SCORE_COLUMNS = [
    "bridge_name",   # 桥梁名称
    "doc_name",      # 来源文档名（溯源用）
    "report_year",   # 报告年份（数字，方便跨年筛选）
    "report_date",   # 报告日期原文
    "总体评分", "总体等级",
    "上部结构评分", "上部结构等级",
    "下部结构评分", "下部结构等级",
    "桥面系评分", "桥面系等级",
]

DISEASE_COLUMNS = [
    "bridge_name",   # 桥梁名称
    "doc_name",      # 来源文档名
    "report_year",   # 报告年份
    "part",          # 病害部位
    "dtype",         # 病害类型
    "desc",          # 病害描述原文
    "photo",         # 照片编号（溯源线索）
    "section",       # 所属章节（溯源线索）
]


class StructuredDB:
    """结构化知识库：本质上就是两张可以筛选的表。"""

    def __init__(self):
        # 评分表：一行 = 一座桥的一次检测
        self.scores_df = pd.DataFrame(columns=SCORE_COLUMNS)
        # 病害表：一行 = 一条病害
        self.diseases_df = pd.DataFrame(columns=DISEASE_COLUMNS)
        # 【性能关键】新增的行先攒在普通列表里，等到要存盘/查询时再一次性
        # 拼成 DataFrame。原因：pandas 的 concat 每调一次都要把整张表复制一遍，
        # 全量 4 万多条病害逐条 concat 会变成平方级耗时（几小时都跑不完）。
        self._pending_scores = []
        self._pending_diseases = []

    def _flush(self):
        """把攒着的行一次性合并进 DataFrame（内部方法，查询/存盘前自动调用）。"""
        if self._pending_scores:
            self.scores_df = pd.concat(
                [self.scores_df, pd.DataFrame(self._pending_scores, columns=SCORE_COLUMNS)],
                ignore_index=True)
            self._pending_scores = []
        if self._pending_diseases:
            self.diseases_df = pd.concat(
                [self.diseases_df,
                 pd.DataFrame(self._pending_diseases, columns=DISEASE_COLUMNS)],
                ignore_index=True)
            self._pending_diseases = []

    # ---------------- 数据写入 ----------------
    def add_report(self, report: dict):
        """
        把一份解析好的报告（report_parser 的输出）录入知识库。
        """
        bridge = report["bridge_name"]
        year = _extract_year(report["report_date"])

        # 录入评分行
        score_row = {
            "bridge_name": bridge,
            "doc_name": report["doc_name"],
            "report_year": year,
            "report_date": report["report_date"],
        }
        score_row.update(report["scores"])
        self._pending_scores.append(score_row)

        # 录入病害行
        for d in report["diseases"]:
            self._pending_diseases.append({
                "bridge_name": bridge,
                "doc_name": report["doc_name"],
                "report_year": year,
                "part": d["part"],
                "dtype": d["dtype"],
                "desc": d["desc"],
                "photo": d["photo"],
                "section": d["section"],
            })

    # ---------------- 多维度精准查询 ----------------
    def query_scores(self, bridge: str = None, year: int = None,
                     year_range: tuple = None) -> pd.DataFrame:
        """
        查评分。支持按桥梁名、单一年份、年份区间组合筛选。
        例：query_scores(bridge="白房子中桥", year_range=(2016, 2019))
        """
        self._flush()          # 先把攒着的新行合并进来，保证查询结果完整
        df = self.scores_df
        if bridge:
            df = df[df["bridge_name"].str.contains(bridge, na=False)]
        if year is not None:
            df = df[df["report_year"] == year]
        if year_range:
            df = df[(df["report_year"] >= year_range[0]) & (df["report_year"] <= year_range[1])]
        return df.sort_values("report_year")

    def query_diseases(self, bridge: str = None, dtype: str = None,
                       part: str = None, year: int = None,
                       year_range: tuple = None) -> pd.DataFrame:
        """
        查病害。支持按桥梁、病害类型（如"裂缝"）、部位、年份组合筛选。
        例：query_diseases(bridge="白房子中桥", dtype="裂缝", year_range=(2016, 2019))
        """
        self._flush()          # 同 query_scores：先合并攒着的新行
        df = self.diseases_df
        if bridge:
            df = df[df["bridge_name"].str.contains(bridge, na=False)]
        if dtype:
            df = df[df["dtype"].str.contains(dtype, na=False)]
        if part:
            df = df[df["part"].str.contains(part, na=False)]
        if year is not None:
            df = df[df["report_year"] == year]
        if year_range:
            df = df[(df["report_year"] >= year_range[0]) & (df["report_year"] <= year_range[1])]
        return df.sort_values(["bridge_name", "report_year"])

    def list_bridges(self) -> list:
        """列出知识库里所有桥梁名称（去重）。"""
        self._flush()
        return sorted(self.scores_df["bridge_name"].dropna().unique().tolist())

    # ---------------- 存盘与读盘 ----------------
    def save(self):
        """把两张表存成 CSV 文件（UTF-8 带 BOM，Excel 打开不乱码）。"""
        self._flush()          # 存盘前一定要先合并，否则攒着的行会丢
        self.scores_df.to_csv(SCORES_CSV, index=False, encoding="utf-8-sig")
        self.diseases_df.to_csv(DISEASES_CSV, index=False, encoding="utf-8-sig")

    def load(self) -> bool:
        """从 CSV 读回两张表。文件不存在返回 False。"""
        if not (os.path.exists(SCORES_CSV) and os.path.exists(DISEASES_CSV)):
            return False
        self.scores_df = pd.read_csv(SCORES_CSV, encoding="utf-8-sig")
        self.diseases_df = pd.read_csv(DISEASES_CSV, encoding="utf-8-sig")
        return True


def _extract_year(date_text: str) -> int:
    """从 "2019年11月" 这样的文本里取出年份数字；取不到返回 0。"""
    import re
    m = re.search(r"(20\d{2})", date_text or "")
    return int(m.group(1)) if m else 0
