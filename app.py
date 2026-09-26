import os
import random
import re
import secrets
import uuid
from datetime import date
from pathlib import Path
from zipfile import ZIP_STORED, ZipFile

from flask import Flask, abort, jsonify, make_response, redirect, render_template, request, send_from_directory, session, url_for
from werkzeug.exceptions import RequestEntityTooLarge

from handwrite import (
    DEFAULT_PAPER_TYPE,
    DEFAULT_PAPER_PRESETS,
    HandWriter,
    build_paper_presets,
    get_available_paper_types,
    load_config,
    normalize_config_paths,
    resolve_paper_layout,
)


from template_fields import fields_for_preset, field_input_name, values_from_form, uses_legacy_date

BASE_DIR = Path(__file__).resolve().parent
OUTPUT_DIR = BASE_DIR / "output"
PAPERS_DIR = BASE_DIR / "papers"
DEFAULT_FONT_ID = "aa-pianpian"
FONT_OPTIONS = (
    {"value": DEFAULT_FONT_ID, "label": "Aa偏偏你是我的期许"},
    {"value": "aa-mingmei", "label": "Aa祝你我明媚向春天"},
)
FONT_PATHS = {
    DEFAULT_FONT_ID: BASE_DIR / "fonts" / "Aa偏偏你是我的期许.ttf",
    "aa-mingmei": BASE_DIR / "fonts" / "Aa祝你我明媚向春天.ttf",
}
DEFAULT_FONT = FONT_PATHS[DEFAULT_FONT_ID]
WEB_CONFIG_PATH = BASE_DIR / "config.yaml"
SECRET_KEY_FILE = BASE_DIR / ".flask_secret_key"

SESSION_FORM_KEY = "last_form_data"
SESSION_ERROR_KEY = "last_error"
SESSION_RESULT_PREFIX_KEY = "last_result_prefix"
SESSION_PDF_FILENAME_KEY = "last_pdf_filename"

MAX_CONTENT_CHARS = 12000
MAX_GENERATED_PAGES = 20
MAX_GENERATION_REQUEST_BYTES = 1024 * 1024
SESSION_FIELD_LIMITS = {
    "meeting_date": 10,
    "venue": 128,
    "meeting_title": 256,
    "chairperson": 64,
    "recorder": 64,
    "attendees": 256,
    "paper_type": 64,
    "font_id": 64,
    "font_size": 4,
}


def _get_int_env(name, default, minimum=1):
    raw = os.environ.get(name)
    if raw is None:
        return default

    try:
        value = int(raw)
    except ValueError:
        return default

    return value if value >= minimum else default


MAX_CONTENT_CHARS = _get_int_env("MAX_CONTENT_CHARS", MAX_CONTENT_CHARS, minimum=100)
MAX_GENERATED_PAGES = _get_int_env("MAX_GENERATED_PAGES", MAX_GENERATED_PAGES, minimum=1)


def _get_static_version():
    """根据前端资源修改时间生成缓存版本号。"""
    asset_paths = (
        BASE_DIR / "static" / "css" / "index.css",
        BASE_DIR / "static" / "js" / "index.js",
    )
    mtimes = [path.stat().st_mtime_ns for path in asset_paths if path.exists()]
    return str(max(mtimes, default=0))


def _load_secret_key():
    env_key = os.environ.get("FLASK_SECRET_KEY", "").strip()
    if env_key:
        return env_key

    if SECRET_KEY_FILE.exists():
        existing = SECRET_KEY_FILE.read_text(encoding="utf-8").strip()
        if existing:
            return existing

    generated = secrets.token_urlsafe(48)
    try:
        SECRET_KEY_FILE.write_text(generated, encoding="utf-8")
        os.chmod(SECRET_KEY_FILE, 0o600)
    except OSError as exc:
        raise RuntimeError(
            "缺少 FLASK_SECRET_KEY，且无法自动写入本地密钥文件 .flask_secret_key。"
            "请设置环境变量 FLASK_SECRET_KEY。"
        ) from exc
    return generated


app = Flask(__name__)
app.config["SECRET_KEY"] = _load_secret_key()

# 管理员编辑器独立于公开生成流程；未配置密码时入口关闭。
from template_editor import editor as template_editor_blueprint
app.config["TEMPLATE_PROJECT_DIR"] = str(BASE_DIR)
app.register_blueprint(template_editor_blueprint)


def _build_meta_from_form(form):
    meeting_date = form.get("meeting_date", "").strip()
    if meeting_date:
        try:
            parsed_date = date.fromisoformat(meeting_date)
        except ValueError as exc:
            raise ValueError("会议日期格式不正确，请重新选择日期。") from exc
        year = str(parsed_date.year)
        month = str(parsed_date.month)
        day = str(parsed_date.day)
    else:
        # 兼容旧客户端提交的拆分日期字段。
        year = form.get("year", "").strip()
        month = form.get("month", "").strip()
        day = form.get("day", "").strip()

    return {
        "year": year,
        "month": month,
        "day": day,
        "venue": form.get("venue", "").strip(),
        "meeting_title": form.get("meeting_title", "").strip(),
        "chairperson": form.get("chairperson", "").strip(),
        "recorder": form.get("recorder", "").strip(),
        "attendees": form.get("attendees", "").strip(),
    }


def _copy_layout_with_absolute_bg(layout):
    copied = dict(layout)
    copied["bg_file"] = str((BASE_DIR / layout["bg_file"]).resolve())
    return copied


def _normalize_font_id(font_id):
    if font_id is None or (isinstance(font_id, str) and not font_id.strip()):
        return DEFAULT_FONT_ID
    if not isinstance(font_id, str) or font_id.strip() not in FONT_PATHS:
        raise ValueError("所选字体不可用，请重新选择。")
    return font_id.strip()


def _load_web_config():
    if WEB_CONFIG_PATH.exists():
        loaded = load_config(str(WEB_CONFIG_PATH))
        return normalize_config_paths(loaded, str(WEB_CONFIG_PATH))
    return {}


def _web_font_size_limits(front, back):
    """网页字号在模板默认值附近微调，并遵守每面的行距或格线高度。"""
    layouts = (front, back)
    default = front["font_size"]
    min_delta = max(max(8, (layout["font_size"] * 80 + 99) // 100) - layout["font_size"]
                    for layout in layouts)

    def max_for_layout(layout):
        size = layout["font_size"]
        grid = layout.get("body_grid")
        if grid:
            gap = grid["bottom_gap"] if grid["alignment"] == "bottom" else 0
            row_limit = grid["region"]["height"] // grid["rows"] - gap - 2
        else:
            row_limit = int(layout["line_spacing"]) - 2
        # 字形大小有 ±2px 随机变化；大字号模板保留原值但不允许继续放大。
        return min(size * 115 // 100, row_limit, max(160, size))

    max_delta = max(0, min(max_for_layout(layout) - layout["font_size"] for layout in layouts))
    return {"default": default, "min": default + min_delta, "max": default + max_delta}


def _normalize_web_font_size(value, front, back):
    limits = _web_font_size_limits(front, back)
    if value is None:  # 兼容没有字号字段的旧客户端
        return limits["default"]
    if type(value) is int:
        value = str(value)
    if not isinstance(value, str) or re.fullmatch(r"[0-9]{1,4}", value) is None:
        raise ValueError(f"字号必须是 {limits['min']} 至 {limits['max']} 之间的整数像素。")
    size = int(value)
    if not limits["min"] <= size <= limits["max"]:
        raise ValueError(f"字号必须是 {limits['min']} 至 {limits['max']} 之间的整数像素。")
    return size


def _get_paper_options(config):
    presets = build_paper_presets(config)
    paper_types = get_available_paper_types(presets)

    configured_default = config.get("paper_type", DEFAULT_PAPER_TYPE)
    if isinstance(configured_default, str):
        configured_default = configured_default.strip()
    else:
        configured_default = DEFAULT_PAPER_TYPE

    if configured_default not in presets:
        configured_default = DEFAULT_PAPER_TYPE

    return paper_types, configured_default, presets


def _paper_display_name(paper_type, preset):
    display_name = preset.get("display_name") if isinstance(preset, dict) else None
    if isinstance(display_name, str) and display_name.strip():
        return display_name.strip()
    return paper_type.replace("_", " ").replace("-", " ")


def _build_paper_select_options(paper_types, presets, preview_items):
    options = []
    for paper_type in paper_types:
        previews = preview_items.get(paper_type, [])
        side_count = len(previews)
        if side_count == 0:
            summary = "暂无预览"
        elif side_count == 1:
            summary = "单面模板"
        else:
            summary = f"{side_count} 面模板"

        preset = presets[paper_type]
        options.append({
            "value": paper_type,
            "label": _paper_display_name(paper_type, preset),
            "font_size": _web_font_size_limits(preset["front"], preset["back"]),
            "preview_url": previews[0]["url"] if previews else "",
            "summary": summary,
        })
    return options


def _resolve_paper_asset_url(path_value):
    """将纸张资源路径解析为可访问 URL；失败返回空字符串"""
    if not isinstance(path_value, str) or not path_value.strip():
        return ""

    paper_root = PAPERS_DIR.resolve()
    candidate = Path(path_value)
    if not candidate.is_absolute():
        candidate = (BASE_DIR / candidate).resolve()
    else:
        candidate = candidate.resolve()

    if not candidate.exists() or not candidate.is_file():
        return ""

    try:
        rel_path = candidate.relative_to(paper_root).as_posix()
    except ValueError:
        return ""

    return url_for("serve_paper_asset", filename=rel_path)


def _build_paper_preview_items(presets):
    """构建纸张预览映射：paper_type -> [{label, url}, ...]"""
    preview_items = {}

    for paper_type, preset in presets.items():
        items = []
        front_url = _resolve_paper_asset_url(preset.get("front", {}).get("bg_file"))
        back_url = _resolve_paper_asset_url(preset.get("back", {}).get("bg_file"))

        if front_url:
            front_label = "单面" if back_url == front_url else "正面"
            items.append({"label": front_label, "url": front_url})
        if back_url and back_url != front_url:
            items.append({"label": "背面", "url": back_url})

        # 兼容旧配置：如果 front/back 都无效，再尝试单独 preview_file
        if not items:
            preview_url = _resolve_paper_asset_url(preset.get("preview_file"))
            if preview_url:
                items.append({"label": "预览", "url": preview_url})

        if items:
            preview_items[paper_type] = items

    return preview_items


def _render_index(images=None, form_data=None, error=None, pdf_url=None, zip_url=None):
    form_data = dict(form_data or {})
    has_saved_form = bool(form_data)
    paper_types = [DEFAULT_PAPER_TYPE]
    default_paper_type = DEFAULT_PAPER_TYPE
    presets = DEFAULT_PAPER_PRESETS
    paper_preview_map = {}
    default_paper_previews = []
    config_error = None

    try:
        config = _load_web_config()
        paper_types, default_paper_type, presets = _get_paper_options(config)
        paper_preview_map = _build_paper_preview_items(presets)
        default_paper_previews = paper_preview_map.get(default_paper_type, [])
    except Exception:
        app.logger.exception("加载 Web 配置失败")
        config_error = "配置加载失败，请检查服务器日志。"

    if not has_saved_form:
        form_data["meeting_date"] = date.today().isoformat()
    elif (
        not form_data.get("meeting_date")
        and any(form_data.get(field) for field in ("year", "month", "day"))
    ):
        try:
            legacy_date = date(
                int(form_data.get("year", "")),
                int(form_data.get("month", "")),
                int(form_data.get("day", "")),
            )
            form_data["meeting_date"] = legacy_date.isoformat()
        except (TypeError, ValueError):
            pass

    if not form_data.get("paper_type"):
        form_data["paper_type"] = default_paper_type

    try:
        form_data["font_id"] = _normalize_font_id(form_data.get("font_id"))
    except ValueError:
        form_data["font_id"] = DEFAULT_FONT_ID

    if config_error:
        error = f"{error}（另：{config_error}）" if error else config_error

    paper_options = _build_paper_select_options(paper_types, presets, paper_preview_map)
    paper_display_names = {item["value"]: item["label"] for item in paper_options}
    selected_font_size = next((item["font_size"] for item in paper_options
                               if item["value"] == form_data["paper_type"]),
                              _web_font_size_limits(presets[default_paper_type]["front"],
                                                    presets[default_paper_type]["back"]))

    return render_template(
        "index.html",
        images=images,
        error=error,
        form_data=form_data,
        paper_types=paper_types,
        paper_options=paper_options,
        template_fields={key: fields_for_preset(value) for key, value in presets.items()},
        field_input_name=field_input_name,
        legacy_date_templates={key for key, value in presets.items() if uses_legacy_date(value)},
        paper_display_names=paper_display_names,
        default_paper_type=default_paper_type,
        paper_preview_map=paper_preview_map,
        default_paper_previews=default_paper_previews,
        font_options=FONT_OPTIONS,
        default_font_id=DEFAULT_FONT_ID,
        selected_font_size=selected_font_size,
        pdf_url=pdf_url,
        zip_url=zip_url,
        max_content_chars=MAX_CONTENT_CHARS,
        static_version=_get_static_version(),
        clear_draft=request.args.get("reset") == "1",
    )


def _generated_page_sort_key(path):
    try:
        return 0, int(path.stem.rsplit("_page_", 1)[1])
    except (IndexError, ValueError):
        return 1, path.name


def _valid_result_prefix(output_prefix):
    # 兼容当前会话中的旧结果 ID；新结果使用完整 UUID。
    return isinstance(output_prefix, str) and re.fullmatch(
        r"web_(?:[0-9a-f]{10}|[0-9a-f]{32})", output_prefix
    ) is not None


def _session_result_prefix():
    prefix = session.get(SESSION_RESULT_PREFIX_KEY)
    return prefix if _valid_result_prefix(prefix) else None


def _image_paths_by_prefix(output_prefix, output_format="jpg"):
    if not _valid_result_prefix(output_prefix):
        return []
    image_format = "png" if output_format.lower() == "png" else "jpg"
    generated = sorted(
        OUTPUT_DIR.glob(f"{output_prefix}_page_*.{image_format}"),
        key=_generated_page_sort_key,
    )
    if not generated:
        alt = "png" if image_format == "jpg" else "jpg"
        generated = sorted(
            OUTPUT_DIR.glob(f"{output_prefix}_page_*.{alt}"),
            key=_generated_page_sort_key,
        )
    return generated


def _image_urls_by_prefix(output_prefix, output_format="jpg"):
    return [
        url_for("serve_output", filename=path.name)
        for path in _image_paths_by_prefix(output_prefix, output_format)
    ]


def _save_page_state(form_data=None, error=None, result_prefix=None, pdf_filename=None):
    session[SESSION_FORM_KEY] = _sanitize_form_data_for_session(form_data)
    session[SESSION_ERROR_KEY] = error
    session[SESSION_RESULT_PREFIX_KEY] = result_prefix
    session[SESSION_PDF_FILENAME_KEY] = pdf_filename


def _clear_page_state():
    session.pop(SESSION_FORM_KEY, None)
    session.pop(SESSION_ERROR_KEY, None)
    session.pop(SESSION_RESULT_PREFIX_KEY, None)
    session.pop(SESSION_PDF_FILENAME_KEY, None)


def _generation_response(ok, message=None, status=None):
    redirect_url = url_for("index")
    if request.headers.get("X-Requested-With") == "XMLHttpRequest":
        status = status if status is not None else (200 if ok else 422)
        return jsonify({
            "ok": ok,
            "message": message or "",
            "redirect_url": redirect_url,
        }), status
    return redirect(redirect_url)


def _sanitize_form_data_for_session(form_data):
    sanitized = {}
    if not isinstance(form_data, dict):
        return sanitized

    for field, limit in SESSION_FIELD_LIMITS.items():
        value = form_data.get(field, "")
        if not isinstance(value, str):
            continue
        value = value.strip()
        if not value:
            continue
        sanitized[field] = value[:limit]

    return sanitized


def generate_images(meta, content, paper_type=None, font_id=None, font_size=None):
    selected_font_id = _normalize_font_id(font_id)
    font_path = FONT_PATHS[selected_font_id]
    if not font_path.is_file():
        raise RuntimeError(f"字体文件不存在: {font_path}")
    fonts = [str(font_path)]

    config = _load_web_config()
    used_paper_type, config_front, config_back, _ = resolve_paper_layout(
        config,
        paper_type_override=paper_type,
    )
    selected_size = _normalize_web_font_size(font_size, config_front, config_back)
    delta = selected_size - config_front["font_size"]
    for layout in (config_front, config_back):
        original_size = layout["font_size"]
        layout["font_size"] += delta
        if delta and layout.get("coordinate_mode") != "visual":
            # 原起笔模板的正文与元数据均沿用原字号的共同下缘参考线。
            layout["legacy_reference_font_size"] = original_size

    output_prefix = f"web_{uuid.uuid4().hex}"

    # Web 端统一生成 JPG 页面；导出格式在结果区按用途提供。
    image_format = "jpg"

    writer = HandWriter(
        fonts,
        _copy_layout_with_absolute_bg(config_front),
        _copy_layout_with_absolute_bg(config_back),
        debug_box=False,
        max_pages=MAX_GENERATED_PAGES,
        rng=random.Random(),
    )
    writer.write_meta(meta)
    if content:
        writer.write_text(content.strip())
    writer.save_all(output_prefix, image_format, output_dir=OUTPUT_DIR)

    # PDF 生成：始终生成，供用户下载
    pdf_filename = None
    try:
        pdf_path = writer.save_pdf(output_prefix, output_dir=OUTPUT_DIR)
        if pdf_path:
            pdf_filename = os.path.basename(pdf_path)
    except Exception:
        app.logger.warning("PDF 生成失败，不影响图片展示", exc_info=True)

    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    generated = sorted(
        OUTPUT_DIR.glob(f"{output_prefix}_page_*.{image_format}"),
        key=_generated_page_sort_key,
    )
    return [p.name for p in generated], used_paper_type, output_prefix, pdf_filename


@app.route("/", methods=["GET"])
def index():
    form_data = session.get(SESSION_FORM_KEY, {})
    error = session.get(SESSION_ERROR_KEY)
    result_prefix = _session_result_prefix()
    pdf_filename = session.get(SESSION_PDF_FILENAME_KEY)
    images = _image_urls_by_prefix(result_prefix)
    pdf_url = (url_for("serve_output", filename=pdf_filename)
               if images and pdf_filename == f"{result_prefix}.pdf" else None)
    zip_url = url_for("download_images_zip") if images else None

    response = make_response(_render_index(
        images=images or None,
        form_data=form_data,
        error=error,
        pdf_url=pdf_url,
        zip_url=zip_url,
    ))
    response.headers["Cache-Control"] = "private, no-store"
    return response


PUBLIC_PAGES = {
    "guide": "使用教程",
    "about": "关于本站",
    "privacy": "隐私政策",
    "terms": "服务条款",
}


@app.route("/info/<page>", methods=["GET"])
def public_page(page):
    if page not in PUBLIC_PAGES:
        abort(404)
    return render_template(
        "public_page.html",
        page=page,
        page_title=PUBLIC_PAGES[page],
        static_version=_get_static_version(),
        max_content_chars=MAX_CONTENT_CHARS,
        max_generated_pages=MAX_GENERATED_PAGES,
    )


@app.route("/new", methods=["GET"])
def new_generation():
    _clear_page_state()
    return redirect(url_for("index", reset="1"))


@app.route("/generate", methods=["POST"])
def generate():
    # 公开表单可能带自定义字段；在解析正文前拒绝异常大的请求体。
    request.max_content_length = MAX_GENERATION_REQUEST_BYTES
    try:
        form_data = {k: v for k, v in request.form.items()}
    except RequestEntityTooLarge:
        message = "提交内容过大，请缩短正文或填写信息后重试。"
        _save_page_state(error=message, result_prefix=None)
        return _generation_response(False, message, status=413)
    content = request.form.get("content", "").strip()
    paper_type = request.form.get("paper_type", "").strip() or None
    if paper_type:
        form_data["paper_type"] = paper_type

    try:
        font_id = _normalize_font_id(request.form.get("font_id"))
    except ValueError as exc:
        message = str(exc)
        _save_page_state(form_data=form_data, error=message, result_prefix=None)
        return _generation_response(False, message)
    form_data["font_id"] = font_id

    if not content:
        message = "会议正文不能为空。"
        _save_page_state(form_data=form_data, error=message, result_prefix=None)
        return _generation_response(False, message)
    if len(content) > MAX_CONTENT_CHARS:
        message = f"会议正文过长（最多 {MAX_CONTENT_CHARS} 字符）。请缩短后重试。"
        _save_page_state(
            form_data=form_data,
            error=message,
            result_prefix=None,
        )
        return _generation_response(False, message)

    try:
        config = _load_web_config()
        selected, front, back, presets = resolve_paper_layout(config, paper_type_override=paper_type)
        font_size = _normalize_web_font_size(request.form.get("font_size"), front, back)
        # 仅接收当前模板声明的字段；兼容旧客户端的固定字段和日期。
        keys = {field['id'] for field in fields_for_preset(presets[selected])}
        legacy_form = {key: request.form[key] for key in keys if key in request.form}
        if {'year', 'month', 'day'} <= keys and 'meeting_date' in request.form:
            legacy_form['meeting_date'] = request.form['meeting_date']
        legacy = _build_meta_from_form(legacy_form)
        meta = values_from_form(request.form, selected, presets[selected], legacy)
    except ValueError as exc:
        message = str(exc)
        _save_page_state(form_data=form_data, error=message, result_prefix=None)
        return _generation_response(False, message)

    try:
        _, used_paper_type, output_prefix, pdf_filename = generate_images(
            meta,
            content,
            paper_type=paper_type,
            font_id=font_id,
            font_size=font_size,
        )
        form_data["paper_type"] = used_paper_type
    except ValueError as exc:
        message = f"生成失败: {exc}"
        _save_page_state(form_data=form_data, error=message, result_prefix=None)
        return _generation_response(False, message)
    except Exception:
        app.logger.exception("生成手写图片失败")
        message = "生成失败：服务端异常，请稍后重试。"
        _save_page_state(form_data=form_data, error=message, result_prefix=None)
        return _generation_response(False, message)

    _save_page_state(form_data=form_data, error=None, result_prefix=output_prefix, pdf_filename=pdf_filename)
    return _generation_response(True)


@app.route("/download/images.zip", methods=["GET"])
def download_images_zip():
    output_prefix = _session_result_prefix()
    if not output_prefix:
        abort(404)

    image_paths = _image_paths_by_prefix(output_prefix)
    if not image_paths:
        abort(404)

    zip_filename = f"{output_prefix}_images.zip"
    zip_path = OUTPUT_DIR / zip_filename
    latest_image_mtime = max(path.stat().st_mtime_ns for path in image_paths)
    if not zip_path.exists() or zip_path.stat().st_mtime_ns < latest_image_mtime:
        temp_path = OUTPUT_DIR / f".{zip_filename}.{uuid.uuid4().hex}.tmp"
        try:
            with ZipFile(temp_path, "w", compression=ZIP_STORED) as archive:
                for index, image_path in enumerate(image_paths, 1):
                    archive.write(image_path, arcname=f"handwrite_page_{index}.{image_path.suffix.lstrip('.')}")
            os.replace(temp_path, zip_path)
        finally:
            if temp_path.exists():
                temp_path.unlink()

    return _private_output_response(send_from_directory(
        str(OUTPUT_DIR),
        zip_filename,
        as_attachment=True,
        download_name="handwrite_images.zip",
    ))


def _private_output_response(response):
    response.headers["Cache-Control"] = "private, no-store"
    response.headers["X-Robots-Tag"] = "noindex, nofollow, noarchive"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response


@app.route("/output/<path:filename>", methods=["GET"])
def serve_output(filename):
    prefix = _session_result_prefix()
    if not prefix or re.fullmatch(
        re.escape(prefix) + r"(?:_page_[1-9][0-9]*\.(?:jpg|png)|\.pdf|_images\.zip)", filename
    ) is None:
        abort(404)
    return _private_output_response(send_from_directory(str(OUTPUT_DIR), filename))


@app.route("/paper-assets/<path:filename>", methods=["GET"])
def serve_paper_asset(filename):
    if Path(filename).suffix.lower() not in {".jpg", ".jpeg", ".png"}:
        abort(404)
    paper_root = PAPERS_DIR.resolve()
    target = (paper_root / filename).resolve()

    try:
        relative_name = target.relative_to(paper_root)
    except ValueError:
        abort(404)

    if not target.exists() or not target.is_file():
        abort(404)

    return send_from_directory(str(paper_root), relative_name.as_posix())


if __name__ == "__main__":
    app.run(
        host=os.environ.get("FLASK_HOST", "127.0.0.1"),
        port=int(os.environ.get("FLASK_PORT", "5000")),
        debug=False,
    )
