"""纸张物理尺寸（毫米），与背景图片像素尺寸独立。"""
import math


def normalize_paper_size(raw=None):
    if raw is None:
        return {'width_mm': 210.0, 'height_mm': 297.0}
    if not isinstance(raw, dict) or set(raw) != {'width_mm', 'height_mm'}:
        raise ValueError('纸张尺寸须包含 width_mm 和 height_mm。')
    result = {}
    for key in ('width_mm', 'height_mm'):
        value = raw[key]
        if type(value) not in (int, float) or not math.isfinite(value) or not 50 <= value <= 1000:
            raise ValueError('纸张宽高须为50至1000毫米的有限数值。')
        result[key] = float(value)
    return result
