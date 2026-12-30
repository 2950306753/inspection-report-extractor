# -*- coding: utf-8 -*-
"""
老版 .doc 文件批量转 .docx 工具
================================
背景：数据集里有 400 多个文件是 2003 年以前的老 .doc 格式，
     python-docx 库读不了它，必须先转成 .docx。
原理：利用 Windows 上安装的 Word 软件本身（COM 自动化接口），
     相当于"用代码自动控制 Word 打开文件再另存为"。
注意：① 仅 Windows + 安装了 Office 的环境可用；
      ② 转换结果缓存在 cache/docx 目录，转过的不会重复转。
"""

import os
import sys
import time

# 兼容两种启动方式：
# ① 作为模块被 main.py 等 import（此时项目根目录已在 sys.path）
# ② 作为子进程脚本直接运行（python doc_converter.py src dst），
#    此时 sys.path[0] 是 code/utils/，必须手动补上项目根目录才能 import code.config
_PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if _PROJECT_ROOT not in sys.path:
    sys.path.insert(0, _PROJECT_ROOT)

from code.config import DOCX_CACHE_DIR

# Word COM 自动化需要的常量：16 = wdFormatXMLDocument（即 .docx 格式）
WD_FORMAT_DOCX = 16


def convert_doc_to_docx(doc_path: str, max_retry: int = 2) -> str:
    """
    把单个 .doc 文件转换成 .docx，返回转换后的文件路径。
    如果传入的本来就是 .docx，直接原样返回路径，不做任何处理。

    参数：
        doc_path  —— 原始文件路径
        max_retry —— 单个文件最多重试几次（Word 偶尔会抽风）
    """
    # 本来就是 .docx：直接返回
    if doc_path.lower().endswith(".docx"):
        return doc_path

    # 缓存中已有转换结果：直接用（按"相对路径+文件大小"做缓存名，防止同名文件冲突）
    cache_name = _make_cache_name(doc_path)
    cache_path = os.path.join(DOCX_CACHE_DIR, cache_name)
    if os.path.exists(cache_path) and os.path.getsize(cache_path) > 0:
        return cache_path

    # 动态引入 pywin32（只有真的需要转换时才加载，Linux/云端没装也不影响其他功能）
    import pythoncom
    import win32com.client

    last_err = None
    for attempt in range(1, max_retry + 1):
        word = None
        try:
            pythoncom.CoInitialize()  # 每个线程使用 COM 前必须初始化
            word = win32com.client.DispatchEx("Word.Application")
            word.Visible = False        # 后台运行，不弹出 Word 窗口
            word.DisplayAlerts = False  # 不弹任何确认框
            try:
                word.Options.ConfirmConversions = False  # 不弹"确认转换"框
            except Exception:
                pass

            doc = word.Documents.Open(
                os.path.abspath(doc_path),
                ReadOnly=True,
                ConfirmConversions=False,
                AddToRecentFiles=False,
                NoEncodingDialog=True,   # 编码识别不了也不弹框
                PasswordDocument="",     # 有密码的文件直接失败，不弹密码框
                WritePasswordDocument="",
            )
            doc.SaveAs2(os.path.abspath(cache_path), FileFormat=WD_FORMAT_DOCX)
            doc.Close(False)
            return cache_path
        except Exception as e:
            last_err = e
            print(f"[doc_converter] 转换失败(第{attempt}次)：{os.path.basename(doc_path)} -> {e}")
            time.sleep(1)
        finally:
            if word is not None:
                try:
                    word.Quit()
                except Exception:
                    pass
            pythoncom.CoUninitialize()

    raise RuntimeError(f"文件转换连续失败{max_retry}次：{doc_path}，最后错误：{last_err}")


def _kill_word():
    """强杀所有 WINWORD 进程（子进程崩死后可能残留 Word 僵尸进程）"""
    import subprocess
    try:
        subprocess.run(["taskkill", "/F", "/IM", "WINWORD.EXE"],
                       capture_output=True, timeout=10)
    except Exception:
        pass


def _load_failed_list() -> set:
    """读"转换失败黑名单"：之前卡死/失败的文件不再尝试，省得每次都白等 90 秒"""
    import json
    p = os.path.join(DOCX_CACHE_DIR, "_failed.json")
    if os.path.exists(p):
        try:
            with open(p, "r", encoding="utf-8") as f:
                return set(json.load(f))
        except Exception:
            pass
    return set()


def _save_failed_list(failed: set):
    import json
    p = os.path.join(DOCX_CACHE_DIR, "_failed.json")
    with open(p, "w", encoding="utf-8") as f:
        json.dump(sorted(failed), f, ensure_ascii=False, indent=1)


def batch_convert(file_list: list, timeout: int = 90) -> dict:
    """
    批量转换，返回 {原始路径: docx路径}。

    架构（血泪教训换来的）：每个文件起一个【独立子进程】转换，主进程当看门狗。
    为什么不能用共用的 Word COM 长进程？因为某些老 .doc 会把 Word 搞崩，
    Word 一死，COM 调用就无限阻塞——卡死整批。子进程模式下：
      - 子进程卡住 → 主进程 90 秒超时强杀 → 跳过该文件继续下一个
      - 单个文件最多浪费 90 秒，绝不整批卡死
    卡死/失败的文件记入黑名单 _failed.json，下次重跑直接跳过。
    """
    import subprocess

    result = {}
    todo = []
    failed = _load_failed_list()

    for path in file_list:
        if path.lower().endswith(".docx"):
            result[path] = path
            continue
        cache_path = os.path.join(DOCX_CACHE_DIR, _make_cache_name(path))
        if os.path.exists(cache_path) and os.path.getsize(cache_path) > 0:
            result[path] = cache_path        # 已有缓存
        elif path in failed:
            pass                              # 黑名单文件，跳过
        else:
            todo.append((path, cache_path))

    if not todo:
        return result

    print(f"[doc_converter] 需要转换 {len(todo)} 个 .doc 文件"
          f"（4 路子进程并行看门狗，单文件超时 {timeout} 秒）…")

    # 并行看门狗：4 个子进程同时转（每个独立 Word 实例，互不影响）。
    # 卡死的文件只占住自己那路 90 秒，其他 3 路照常干活。
    from concurrent.futures import ThreadPoolExecutor, as_completed
    import threading
    _lock = threading.Lock()
    _done = [0]

    def _convert_one(src, dst):
        proc = subprocess.Popen(
            [sys.executable, os.path.abspath(__file__), src, dst],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        try:
            proc.wait(timeout=timeout)
            if proc.returncode == 0 and os.path.exists(dst) and os.path.getsize(dst) > 0:
                return src, dst, None
            return src, None, f"子进程返回码 {proc.returncode}"
        except subprocess.TimeoutExpired:
            try:
                proc.kill()
            except Exception:
                pass
            return src, None, f"超时 {timeout} 秒"

    with ThreadPoolExecutor(max_workers=4) as pool:
        futures = {pool.submit(_convert_one, s, d): (s, d) for s, d in todo}
        for fut in as_completed(futures):
            src, dst, err = fut.result()
            with _lock:
                _done[0] += 1
                n = _done[0]
            if dst:
                result[src] = dst
                print(f"[doc_converter] ({n}/{len(todo)}) OK {os.path.basename(src)}", flush=True)
            else:
                failed.add(src)
                print(f"[doc_converter] ({n}/{len(todo)}) 跳过 {os.path.basename(src)}：{err}", flush=True)
                # 注意：超时残留的 Word 僵尸这里不能杀——_kill_word 是全局 taskkill，
                # 会误伤其他 3 路正在干活的 Word。僵尸 Word 空闲无文档无害，
                # 统一在全部转完后清理一次即可。
            if n % 10 == 0:
                _save_failed_list(failed)

    _kill_word()  # 全部转完，统一清理残留的 Word 僵尸
    _save_failed_list(failed)
    ok = len(result) - sum(1 for p in file_list if p.lower().endswith(".docx"))
    print(f"[doc_converter] 转换完成：成功 {ok}，失败/黑名单 {len(failed)}")
    return result


if __name__ == "__main__":
    # 子进程入口：python doc_converter.py <src.doc> <dst.docx>
    # 独立进程跑单文件转换，卡死由父进程看门狗强杀。
    # 注意：直接跑本文件时 sys.path[0] 是 code/utils/，找不到项目根目录的 config，
    # 所以要手动把项目根目录加进模块搜索路径。
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
    src, dst = sys.argv[1], sys.argv[2]
    try:
        import pythoncom
        import win32com.client
        pythoncom.CoInitialize()
        word = win32com.client.DispatchEx("Word.Application")
        word.Visible = False
        word.DisplayAlerts = False
        try:
            word.Options.ConfirmConversions = False
        except Exception:
            pass
        doc = word.Documents.Open(
            os.path.abspath(src),
            ReadOnly=True,
            ConfirmConversions=False,
            AddToRecentFiles=False,
            NoEncodingDialog=True,
            PasswordDocument="",
            WritePasswordDocument="",
        )
        doc.SaveAs2(os.path.abspath(dst), FileFormat=WD_FORMAT_DOCX)
        doc.Close(False)
        word.Quit()
        pythoncom.CoUninitialize()
        sys.exit(0)
    except Exception:
        sys.exit(1)


def _make_cache_name(doc_path: str) -> str:
    """
    根据原文件路径生成唯一的缓存文件名。
    直接用原文件名会冲突（不同年份文件夹里有同名文件），
    所以把完整路径做个"指纹"加在名字后面。
    """
    import hashlib
    base = os.path.splitext(os.path.basename(doc_path))[0]
    # 取路径的 md5 前 8 位当指纹，保证不同路径的同名词不会撞车
    fingerprint = hashlib.md5(os.path.abspath(doc_path).encode("utf-8")).hexdigest()[:8]
    # 文件名里可能有 Windows 不允许的字符，简单替换掉
    safe_base = "".join(c if c not in '\\/:*?"<>|' else "_" for c in base)
    return f"{safe_base}_{fingerprint}.docx"
