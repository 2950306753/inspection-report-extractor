"""拆开同条文本中的养护与巡查要求，完整保留后续限定条件。"""
import re


def split_maintenance_text(content: str) -> list[str]:
    if not (re.search(r'日常保养|保养和小修', content)
            and re.search(r'观测巡查|清洁保养', content)):
        return [content]
    match = re.search(r'[，；;,]\s*(?=加强[^。；;]{0,45}(?:观测|巡查|清洁保养))', content)
    if not match:
        return [content]
    head = content[:match.start()].strip()
    tail = content[match.end():].strip()
    if len(head) < 8 or not tail:
        return [content]
    return [head if head.endswith(('。', '！', '？')) else head + '。', tail]


def normalize_dimension_symbols(text: str) -> str:
    """尺寸乘号统一为×（标签口径92%）；仅作用于数字/m/²邻接的乘号，
    不触碰m2等有歧义的面积写法。幂等。"""
    t = re.sub(r"([\dm²])\s*\*\s*([\dm²])", r"\1×\2", text)
    t = re.sub(r"([\dm²])\s*[xX]\s*([\dm²])", r"\1×\2", t)
    return t
