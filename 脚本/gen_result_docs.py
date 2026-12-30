# -*- coding: utf-8 -*-
"""兼容旧命令；实际导出逻辑位于提交包内 code.output.finals_generator。"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from code.output.finals_generator import (  # noqa: E402,F401
    BRIEF_FIELDS, FIELD_DESCRIPTIONS, gen_one_doc, main,
)


if __name__ == "__main__":
    sys.exit(main())
