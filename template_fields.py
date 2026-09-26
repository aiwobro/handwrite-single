"""模板字段定义及服务端校验；旧模板从坐标推导字段。"""
import re
from datetime import date

COMMON_FIELDS = {
    "year": "年", "month": "月", "day": "日", "venue": "会议地点",
    "meeting_title": "会议名称", "chairperson": "主持人", "recorder": "记录人", "attendees": "出席人",
}
RESERVED = {"body", "content", "paper_type", "__proto__", "constructor", "prototype"}


def validate_fields(raw):
    if not isinstance(raw, list) or len(raw) > 40:
        raise ValueError("字段定义必须为列表，最多40个字段。")
    result, seen = [], set()
    for field in raw:
        if not isinstance(field, dict):
            raise ValueError("字段定义无效。")
        key = field.get("id")
        if (not isinstance(key, str) or not re.fullmatch(r"[a-z][a-z0-9_]{0,47}", key)
                or key in RESERVED or key in seen):
            raise ValueError("字段 ID 无效或重复。")
        label = field.get("label")
        kind = field.get("type", "text")
        required = field.get("required", False)
        limit = field.get("max_length", 256)
        hint = field.get("placeholder", "")
        if not isinstance(label, str) or not 1 <= len(label.strip()) <= 80:
            raise ValueError("字段名称须为1至80字符。")
        if kind not in ("text", "textarea") or type(required) is not bool:
            raise ValueError("字段类型或必填设置无效。")
        if type(limit) is not int or not 1 <= limit <= 2000:
            raise ValueError("字段长度限制须为1至2000。")
        if not isinstance(hint, str) or len(hint) > 200:
            raise ValueError("字段提示最多200字符。")
        result.append(dict(id=key, label=label.strip(), type=kind, required=required,
                           max_length=limit, placeholder=hint))
        seen.add(key)
    return result


def fields_for_preset(preset):
    positions = preset.get("front", {}).get("meta_position", {})
    if "fields" in preset:
        fields = validate_fields(preset["fields"])
        if set(positions) != {field["id"] for field in fields}:
            raise ValueError("字段定义与首页填写区域不一致。")
        return fields
    return validate_fields([dict(id=key, label=COMMON_FIELDS.get(key, key))
                            for key in positions if key != "placeholder"])


def uses_legacy_date(preset):
    """兼容函数名：新旧模板的完整年月日字段均使用统一日期输入。"""
    return {'year', 'month', 'day'} <= {field['id'] for field in fields_for_preset(preset)}


def field_input_name(paper_type, key):
    return f"meta:{paper_type}:{key}"


def values_from_form(form, paper_type, preset, legacy=None):
    result = {}
    legacy = dict(legacy or {})
    scoped_date = field_input_name(paper_type, 'meeting_date')
    grouped_date = scoped_date in form and uses_legacy_date(preset)
    if grouped_date:
        raw = form[scoped_date].strip()
        try:
            parsed = date.fromisoformat(raw) if raw else None
        except ValueError as exc:
            raise ValueError('日期格式不正确，请重新选择。') from exc
        legacy.update({key: str(getattr(parsed, key)) if parsed else '' for key in ('year', 'month', 'day')})
    for field in fields_for_preset(preset):
        key = field["id"]
        value = (legacy[key] if grouped_date and key in ('year', 'month', 'day')
                 else form.get(field_input_name(paper_type, key), legacy.get(key, "")))
        if not isinstance(value, str):
            raise ValueError(f"{field['label']}内容无效。")
        value = value.strip()
        if field["required"] and not value:
            raise ValueError(f"请填写{field['label']}。")
        if len(value) > field["max_length"]:
            raise ValueError(f"{field['label']}最多{field['max_length']}字符。")
        if field["type"] == "text" and ("\n" in value or "\r" in value):
            raise ValueError(f"{field['label']}不支持多行内容。")
        result[key] = value
    return result
