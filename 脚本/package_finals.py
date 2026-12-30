# -*- coding: utf-8 -*-
"""白名单组包：根层仅 code/、design/、result/，产出 作品存档/jN.tar.gz。

步骤：--staging-only 只组织暂存目录并打印清单；不加该参数时在暂存验证后归档。
不写入任何密钥；不含缓存 JSON、状态文件、日志、备份、字节码、渲染中间物。
运行：py -3.13 -B 脚本/package_finals.py [--staging-only]
"""
from __future__ import annotations

import argparse
import re
import shutil
import sys
import tarfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.dont_write_bytecode = True
STAGING = ROOT / "数据" / "package_staging"
ARCHIVE_DIR = ROOT / "作品存档"
DESIGN_DOC = "AI智能体设计方案_决赛版.docx"
RUN_DOC = "决赛运行说明.md"
EXCLUDE_CODE = re.compile(r"(__pycache__|\.pyc$|\.bak|\.tmp$|~\$)")
SECRET_RE = re.compile(r"sk-[A-Za-z0-9][A-Za-z0-9._\-]{18,}")


def clean_dir(path: Path) -> None:
    if path.exists():
        shutil.rmtree(path)
    path.mkdir(parents=True)


def copy_code(staging: Path) -> list:
    dest = staging / "code"
    copied = []
    for item in (ROOT / "code").rglob("*"):
        rel = item.relative_to(ROOT / "code")
        if item.is_dir() or EXCLUDE_CODE.search(item.name) or EXCLUDE_CODE.search(str(rel)):
            continue
        target = dest / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(item, target)
        copied.append(("code/" + rel.as_posix()))
    for extra, name in ((ROOT / "配置" / "requirements.txt", "requirements_full.txt"),
                        (ROOT / "文档" / RUN_DOC, RUN_DOC)):
        if extra.is_file():
            shutil.copy2(extra, dest / name)
            copied.append(f"code/{name}")
    return copied


def collect_results(staging: Path, reports_dir: Path) -> list:
    result_dir = staging / "result"
    result_dir.mkdir()
    stems = {p.stem for p in reports_dir.iterdir()
             if p.suffix.lower() in (".doc", ".docx") and not p.name.startswith("~$")}
    copied = []
    for docx in (ROOT / "result").glob("*.docx"):
        if docx.stem not in stems:
            raise SystemExit(f"result 中存在非本轮报告的 DOCX，先清理：{docx.name}")
        shutil.copy2(docx, result_dir / docx.name)
        copied.append(f"result/{docx.name}")
    if {Path(n).stem for n in copied} != stems:
        raise SystemExit("result DOCX 集合与测试集 stem 不一致，拒绝打包")
    return copied


def write_design(staging: Path) -> str:
    design = staging / "design"
    design.mkdir()
    source = ROOT / "design" / DESIGN_DOC
    if not source.is_file():
        raise SystemExit(f"缺少设计书：{source}")
    shutil.copy2(source, design / DESIGN_DOC)
    return f"design/{DESIGN_DOC}"


def scan_secrets(staging: Path) -> None:
    hits = []
    for item in staging.rglob("*"):
        if item.is_file() and item.suffix.lower() in (".py", ".md", ".txt", ".json", ".xml"):
            text = item.read_text(encoding="utf-8", errors="ignore")
            if SECRET_RE.search(text):
                hits.append(str(item.relative_to(staging)))
    if hits:
        raise SystemExit(f"疑似密钥命中，拒绝打包：{hits}")


def next_archive() -> Path:
    indexes = [int(m.group(1)) for p in ARCHIVE_DIR.glob("j*.tar.gz")
               if (m := re.fullmatch(r"j(\d+)\.tar\.gz", p.name))]
    number = (max(indexes) + 1) if indexes else 1
    target = ARCHIVE_DIR / f"j{number}.tar.gz"
    if target.exists():
        raise SystemExit(f"归档已存在，禁止覆盖：{target}")
    return target


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--staging-only", action="store_true", help="只组织并检查暂存目录，不归档")
    parser.add_argument("--reports-dir", type=Path,
                        default=ROOT / "测试集" / "赛题一第1阶段测试集")
    args = parser.parse_args()

    clean_dir(STAGING)
    code_files = copy_code(STAGING)
    result_files = collect_results(STAGING, args.reports_dir)
    design_file = write_design(STAGING)
    scan_secrets(STAGING)

    roots = sorted(p.name for p in STAGING.iterdir())
    if roots != ["code", "design", "result"]:
        raise SystemExit(f"暂存根层异常：{roots}")
    print(f"暂存完成：{STAGING}")
    print(f"code 文件 {len(code_files)} 个；design {design_file}；result DOCX {len(result_files)} 份")
    if args.staging_only:
        print("staging-only：未归档。")
        return 0

    target = next_archive()
    ARCHIVE_DIR.mkdir(exist_ok=True)
    with tarfile.open(target, "w:gz") as tar:
        for member in ("code", "design", "result"):
            tar.add(STAGING / member, arcname=member)
    with tarfile.open(target, "r:gz") as tar:
        names = tar.getnames()
    top = sorted({n.split("/")[0] for n in names})
    assert top == ["code", "design", "result"], top
    assert not any(n.endswith((".pyc", ".json")) and n.startswith("result/") for n in names)
    docx_in_pkg = [n for n in names if n.startswith("result/") and n.endswith(".docx")]
    assert len(docx_in_pkg) == len(result_files)
    print(f"归档完成：{target}（{target.stat().st_size} 字节，成员 {len(names)} 项，根层 {top}）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
