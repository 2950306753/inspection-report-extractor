"""封面字段的保守格式清理；不猜测桩号或补造日期。"""
import re
from datetime import date


_DIGITS = {c: i for i, c in enumerate('〇一二三四五六七八九')}
_DIGITS.update({'零': 0, '○': 0, '正': 1})


def chinese_number(value: str) -> int:
    value = re.sub(r'\s+', '', value)
    if value in _DIGITS:
        return _DIGITS[value]
    match = re.fullmatch(r'([一二三]?)十([一二三四五六七八九]?)', value)
    if match:
        return _DIGITS.get(match[1], 1) * 10 + _DIGITS.get(match[2], 0)
    return 0


def chinese_cover_date(text: str) -> str:
    pattern = (r'([二〇○零一三四五六七八九]\s*[〇○零一二三四五六七八九]\s*'
               r'[〇○零一二三四五六七八九]\s*[〇○零一二三四五六七八九])\s*年\s*'
               r'([正一二三四五六七八九十\s]{1,8})月'
               r'(?:\s*([一二三四五六七八九十\s]{1,8})日)?')
    for match in re.finditer(pattern, text):
        year = int(''.join(str(_DIGITS[c]) for c in re.sub(r'\s+', '', match[1])))
        month = chinese_number(match[2])
        day = chinese_number(match[3]) if match[3] else 1
        try:
            date(year, month, day)
        except ValueError:
            continue
        if 2000 <= year <= 2099:
            suffix = f'{day}日' if match[3] else ''
            return f'{year}年{month}月{suffix}'
    return ''


def clean_title_artifacts(name: str) -> str:
    name = re.sub(r'^20\d{2}年度?[^（）()\n]{0,24}检测项目[（(][^）)\n]{1,10}[）)]', '', name)
    name = re.sub(r'(?<![A-Za-z])([a-z])(?=线)', lambda m: m[1].upper(), name)
    # 仅消除“泛名+桩号+同一泛名”的重复，不调整原本的桩号位置。
    name = re.sub(r'^(人行天桥|车行天桥|小桥|中桥|大桥)([Kk]\d+\+\d+(?:\.\d+)?)\1$',
                  r'\1\2', name)
    return name.strip()
