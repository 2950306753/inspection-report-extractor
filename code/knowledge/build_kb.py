# -*- coding: utf-8 -*-
"""
知识库一键构建脚本
==================
功能：扫描数据目录 → 转换 doc → 解析报告 → 同时建好结构化库和向量库。
支持增量：已经解析过的报告走缓存，秒级完成。
"""

import os
import glob
from tqdm import tqdm

from code.config import (TRAIN_REPORTS_DIR, TEST_REPORTS_DIR, TEST_YEAR_SUBDIRS)
from code.utils.doc_converter import batch_convert
from code.parser.report_parser import parse_report
from code.knowledge.structured_db import StructuredDB
from code.knowledge.vector_db import VectorDB, chunk_report


def _is_temp_lock(path: str) -> bool:
    """判断是否是 Word 临时锁文件（文件还没关就生成的 ~$xxx.docx）。"""
    return os.path.basename(path).startswith("~$")


def scan_all_reports() -> list:
    """
    扫描数据目录，收集所有需要处理的报告文件路径。
    返回 [(文件路径, 所属集合), ...]，所属集合用于区分训练集/测试集。
    """
    files = []

    # 训练集：按年份子目录
    for year_dir in glob.glob(os.path.join(TRAIN_REPORTS_DIR, "*")):
        if os.path.isdir(year_dir):
            for f in glob.glob(os.path.join(year_dir, "*.doc*")):
                if _is_temp_lock(f):
                    continue
                files.append((f, "train"))

    # 测试集：根目录文件 + 年份子目录
    for f in glob.glob(os.path.join(TEST_REPORTS_DIR, "*.doc*")):
        if _is_temp_lock(f):
            continue
        files.append((f, "test"))
    for year_name in TEST_YEAR_SUBDIRS:
        ydir = os.path.join(TEST_REPORTS_DIR, year_name)
        if os.path.isdir(ydir):
            for f in glob.glob(os.path.join(ydir, "*.doc*")):
                if _is_temp_lock(f):
                    continue
                files.append((f, "test"))

    return files


def build_all(use_cache: bool = True):
    """
    一键构建双库。
    返回 (structured_db, vector_db, all_reports) 三元组。
    """
    print("=" * 50)
    print("步骤1：扫描所有报告文件")
    files = scan_all_reports()
    print(f"共发现 {len(files)} 份报告")

    print("步骤2：批量转换 .doc → .docx（如需要）")
    path_map = batch_convert([f for f, _ in files])

    print("步骤3：逐份解析报告")
    sdb = StructuredDB()
    all_chunks = []
    all_reports = []
    for orig_path, collection in tqdm(files, desc="解析报告"):
        docx_path = path_map.get(orig_path)
        if not docx_path:
            continue
        try:
            # orig_path 传进去：让 doc_name / file_path 用官方原始文件名
            # （.doc 转出来的缓存名带指纹后缀，不能用它当输出的 key）
            report = parse_report(docx_path, use_cache=use_cache, orig_path=orig_path)
            report["collection"] = collection   # 标记训练/测试
            all_reports.append(report)
            sdb.add_report(report)
            all_chunks.extend(chunk_report(report, None, None))
        except Exception as e:
            print(f"[build_kb] 解析失败 {os.path.basename(orig_path)}: {e}")

    print("步骤4：保存结构化库")
    sdb.save()
    print(f"  评分表 {len(sdb.scores_df)} 行，病害表 {len(sdb.diseases_df)} 行")

    print("步骤5：构建向量库（调用嵌入接口，可能需要几分钟）")
    vdb = VectorDB()
    vdb.build(all_chunks)
    vdb.save()

    print("知识库构建完成！")
    return sdb, vdb, all_reports


def build_structured_only(use_cache: bool = True):
    """
    【省钱版】只重建结构化库（scores.csv / diseases.csv），不动向量库。

    什么时候用它（小白版）：
      向量库存的是"报告原文切块后的语义指纹"，只跟原文文字有关；
      而 scores/diseases 是我们用规则从表格里抠出来的结构化数据。
      所以——只改了【提取规则】（比如病害表识别、桥名清洗）时，
      原文一个字没变，向量库完全不用重建，跑这个函数几秒钟就好，
      一分钱 embedding 都不用花。
      只有当【分块方式/原文处理】变了，才需要用 build_all() 重建向量库。
    """
    print("=" * 50)
    print("只重建结构化库（跳过向量库，不调用 embedding，不花钱）")
    files = scan_all_reports()
    print(f"共发现 {len(files)} 份报告")

    path_map = batch_convert([f for f, _ in files])

    sdb = StructuredDB()
    ok, fail = 0, 0
    for orig_path, collection in tqdm(files, desc="解析报告"):
        docx_path = path_map.get(orig_path)
        if not docx_path:
            fail += 1
            continue
        try:
            report = parse_report(docx_path, use_cache=use_cache, orig_path=orig_path)
            sdb.add_report(report)
            ok += 1
        except Exception as e:
            fail += 1
            print(f"[build_kb] 解析失败 {os.path.basename(orig_path)}: {e}")

    sdb.save()
    print(f"完成：成功 {ok} 份，失败 {fail} 份")
    print(f"  评分表 {len(sdb.scores_df)} 行，病害表 {len(sdb.diseases_df)} 行")
    return sdb


if __name__ == "__main__":
    import sys
    # 用法：py -3.13 -m code.knowledge.build_kb --structured-only
    #      加上 --structured-only 就只重建两张 CSV（免费、几秒到几分钟）；
    #      不加则连向量库一起重建（要花 embedding 额度，慢）
    if "--structured-only" in sys.argv:
        build_structured_only()
    else:
        build_all()
