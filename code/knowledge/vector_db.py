# -*- coding: utf-8 -*-
"""
向量语义知识库（FAISS）
========================
作用：把报告文本切成小块，每块算出一个"语义向量"存进 FAISS 索引。
     提问时把问题也算成向量，找出"意思最接近"的原文块。

工作原理（小白版）：
  向量就像每段文字的"指纹"。意思相近的两段话，指纹也接近。
  FAISS 是 Facebook 开源的向量检索引擎，能在几十万段文字里
  瞬间找出和问题最像的几段——这就是"语义搜索"。

存三样东西（缺一不可）：
  index.faiss —— 向量索引本体
  meta.json   —— 每个向量对应的原文和元数据（文档名/章节）
"""

import os
import json
import shutil
import tempfile

import numpy as np
import faiss

from code.config import KB_DIR, RETRIEVAL_TOP_K
from code.utils.llm_client import get_embeddings

INDEX_FILE = os.path.join(KB_DIR, "index.faiss")
META_FILE = os.path.join(KB_DIR, "vector_meta.json")


class VectorDB:
    """向量知识库：负责"存向量"和"按语义找原文"。"""

    def __init__(self):
        self.index = None      # FAISS 索引对象
        self.meta = []         # 与向量一一对应的元数据列表
        self.dim = None        # 向量维度（由嵌入模型决定）

    # ---------------- 构建 ----------------
    def build(self, chunks: list, show_progress: bool = True):
        """
        从零构建向量库。
        参数 chunks：文本块列表，每块格式：
            {"text": "原文", "doc_name": "...", "section": "...", "bridge_name": "..."}
        """
        if not chunks:
            raise ValueError("没有可入库的文本块！")

        texts = [c["text"] for c in chunks]
        if show_progress:
            print(f"[vector_db] 正在为 {len(texts)} 个文本块生成向量…")

        vectors = get_embeddings(texts)   # 调统一封装层拿向量
        mat = np.array(vectors, dtype="float32")
        self.dim = mat.shape[1]

        # 归一化后用内积索引 = 余弦相似度检索
        faiss.normalize_L2(mat)
        self.index = faiss.IndexFlatIP(self.dim)
        self.index.add(mat)

        # 元数据与向量按相同顺序一一对应
        self.meta = chunks
        if show_progress:
            print(f"[vector_db] 向量库构建完成，维度 {self.dim}，共 {self.index.ntotal} 条")

    def add(self, chunks: list):
        """增量添加新文本块（不清空已有数据）。"""
        if not chunks:
            return
        texts = [c["text"] for c in chunks]
        mat = np.array(get_embeddings(texts), dtype="float32")
        faiss.normalize_L2(mat)
        if self.index is None:
            self.dim = mat.shape[1]
            self.index = faiss.IndexFlatIP(self.dim)
        self.index.add(mat)
        self.meta.extend(chunks)

    # ---------------- 检索 ----------------
    def search(self, query: str, top_k: int = RETRIEVAL_TOP_K,
               bridge_filter: str = None) -> list:
        """
        语义检索：找出与问题最相关的原文块。
        参数：
            query         —— 问题文本
            top_k         —— 返回前几条
            bridge_filter —— 只搜某座桥的文档（可选，缩小范围更准）
        返回：[{"text","doc_name","section","score"}, ...]
        """
        if self.index is None or self.index.ntotal == 0:
            return []

        qvec = np.array(get_embeddings([query]), dtype="float32")
        faiss.normalize_L2(qvec)

        # 有桥梁过滤时多召回一些再筛，防止过滤后不够数
        fetch_k = top_k * 5 if bridge_filter else top_k
        fetch_k = min(fetch_k, self.index.ntotal)
        scores, idxs = self.index.search(qvec, fetch_k)

        hits = []
        for score, idx in zip(scores[0], idxs[0]):
            if idx < 0:    # FAISS 用 -1 表示"没找够"
                continue
            item = dict(self.meta[idx])
            item["score"] = float(score)
            if bridge_filter and bridge_filter not in item.get("bridge_name", "") \
                    and bridge_filter not in item.get("doc_name", ""):
                continue
            hits.append(item)
            if len(hits) >= top_k:
                break
        return hits

    # ---------------- 存盘与读盘 ----------------
    def save(self):
        # 注意坑点：FAISS 的 C++ 底层用窄字符打开文件，Windows 下遇到
        # 中文路径会误报 "No such file or directory"。所以先写到系统临时目录
        # 的纯英文临时文件里，再用 Python 挪到最终位置（Python 认中文路径）。
        os.makedirs(KB_DIR, exist_ok=True)
        fd, tmp_path = tempfile.mkstemp(suffix=".faiss")
        os.close(fd)
        try:
            faiss.write_index(self.index, tmp_path)
            shutil.move(tmp_path, INDEX_FILE)
        finally:
            if os.path.exists(tmp_path):
                os.remove(tmp_path)
        with open(META_FILE, "w", encoding="utf-8") as f:
            json.dump(self.meta, f, ensure_ascii=False)

    def load(self) -> bool:
        if not (os.path.exists(INDEX_FILE) and os.path.exists(META_FILE)):
            return False
        # 同理：读盘也先复制到纯英文临时文件，再让 FAISS 读
        fd, tmp_path = tempfile.mkstemp(suffix=".faiss")
        os.close(fd)
        try:
            shutil.copyfile(INDEX_FILE, tmp_path)
            self.index = faiss.read_index(tmp_path)
        finally:
            if os.path.exists(tmp_path):
                os.remove(tmp_path)
        with open(META_FILE, "r", encoding="utf-8") as f:
            self.meta = json.load(f)
        self.dim = self.index.d
        return True


# ============================================================
# 文本分块工具：把报告正文切成适合入库的小块
# ============================================================
def chunk_report(report: dict, chunk_size: int, chunk_overlap: int) -> list:
    """
    把一份报告的文本块再切成固定大小的小块（带重叠，防止切断语义）。
    每块继承原文档的元数据。
    """
    from code.config import CHUNK_CONFIG
    size = chunk_size or CHUNK_CONFIG["chunk_size"]
    overlap = chunk_overlap or CHUNK_CONFIG["chunk_overlap"]

    chunks = []
    for block in report["blocks"]:
        if block["type"] == "table":
            # 表格块：把整张表转成文本入库（保证表格也能被搜到）
            table = report["tables"][block["table_index"]]
            text = _table_to_text(table)
            if len(text) > 10:
                chunks.append({
                    "text": text,
                    "doc_name": report["doc_name"],
                    "bridge_name": report.get("bridge_name", ""),
                    "section": block["section"],
                })
            continue

        text = block["text"]
        # 短段直接成块；长段按窗口滑动切块
        if len(text) <= size:
            chunks.append({
                "text": text,
                "doc_name": report["doc_name"],
                "bridge_name": report.get("bridge_name", ""),
                "section": block["section"],
            })
        else:
            start = 0
            while start < len(text):
                piece = text[start:start + size]
                chunks.append({
                    "text": piece,
                    "doc_name": report["doc_name"],
                    "bridge_name": report.get("bridge_name", ""),
                    "section": block["section"],
                })
                start += size - overlap   # 向前滑（带重叠）
    return chunks


def _table_to_text(table: dict) -> str:
    """把表格转成一段纯文本，表头和每行拼起来，方便语义检索。"""
    lines = [" | ".join(table["header"])]
    for row in table["rows"]:
        lines.append(" | ".join(row))
    return "\n".join(lines)
