"""网页字号按模板约束，拒绝无效输入后才进入图片渲染。"""
import random
import tempfile
import unittest
from html.parser import HTMLParser
from pathlib import Path
from unittest.mock import patch

from PIL import Image, ImageChops

from app import app, _web_font_size_limits, generate_images
from handwrite import HandWriter, resolve_paper_layout


class Inputs(HTMLParser):
    def __init__(self, html):
        super().__init__()
        self.inputs = []
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        if tag == "input":
            self.inputs.append(dict(attrs))

    def find(self, name):
        return next(item for item in self.inputs if item.get("name") == name)


class NoJitterRandom(random.Random):
    def randint(self, lower, upper):
        return 0 if lower <= 0 <= upper else lower

    def uniform(self, _lower, _upper):
        return 0


class WebFontSizeTests(unittest.TestCase):
    def setUp(self):
        self.client = app.test_client()
        self.headers = {"X-Requested-With": "XMLHttpRequest"}

    def test_page_defaults_and_template_specific_limits(self):
        inputs = Inputs(self.client.get("/").text)
        size = inputs.find("font_size")
        self.assertEqual((size["type"], size["value"], size["min"], size["max"], size["step"]),
                         ("number", "50", "40", "57", "1"))
        self.assertIn("required", size)
        options = {item["value"]: item for item in inputs.inputs if item.get("name") == "paper_type"}
        self.assertEqual((options["single_sided_18lines"]["data-font-size-default"],
                          options["single_sided_18lines"]["data-font-size-min"],
                          options["single_sided_18lines"]["data-font-size-max"]), ("110", "88", "126"))
        self.assertEqual((options["kaochatanhujilu"]["data-font-size-default"],
                          options["kaochatanhujilu"]["data-font-size-min"],
                          options["kaochatanhujilu"]["data-font-size-max"]), ("95", "76", "108"))

    def test_invalid_values_rejected_before_render_and_accepted_values_passed(self):
        with patch("app.generate_images") as render:
            for value in ("", "39", "58", "1e2", "50.5", "-1", "５０", "9" * 5000):
                with self.subTest(value=value[:12]):
                    response = self.client.post("/generate", data={"content": "正文", "paper_type": "default",
                                   "font_size": value}, headers=self.headers)
                    self.assertEqual(response.status_code, 422)
                    self.assertIn("字号必须是 40 至 57", response.json["message"])
            render.assert_not_called()
            render.return_value = ([], "default", "web_1234567890", None)
            for value, expected in ((None, 50), ("40", 40), ("57", 57)):
                with self.subTest(value=value):
                    fields = {"content": "正文", "paper_type": "default"}
                    if value is not None:
                        fields["font_size"] = value
                    response = self.client.post("/generate", data=fields, headers=self.headers)
                    self.assertEqual(response.status_code, 200)
                    self.assertEqual(render.call_args.kwargs["font_size"], expected)
            with self.client.session_transaction() as state:
                self.assertEqual(state["last_form_data"]["font_size"], "57")
            self.assertEqual(Inputs(self.client.get("/").text).find("font_size")["value"], "57")

    def test_grid_limit_validated_per_template(self):
        with patch("app.generate_images") as render:
            response = self.client.post("/generate", data={"content": "正文", "paper_type": "kaochatanhujilu",
                                         "font_size": "109"}, headers=self.headers)
            self.assertEqual(response.status_code, 422)
            self.assertIn("76 至 108", response.json["message"])
            render.assert_not_called()
            render.return_value = ([], "kaochatanhujilu", "web_1234567890", None)
            response = self.client.post("/generate", data={"content": "正文", "paper_type": "kaochatanhujilu",
                                         "meta:kaochatanhujilu:chairperson": "党委", "font_size": "108"}, headers=self.headers)
            self.assertEqual(response.status_code, 200)
            self.assertEqual(render.call_args.kwargs["font_size"], 108)

    def test_direct_generation_preserves_side_difference_and_config(self):
        config = {"paper_type": "custom", "paper_presets": {"custom": {
            "front": {"bg_file": "papers/default/front.jpg", "font_size": 30, "line_spacing": 45},
            "back": {"bg_file": "papers/default/back.jpg", "font_size": 40, "line_spacing": 65},
        }}}
        limits = _web_font_size_limits(config["paper_presets"]["custom"]["front"],
                                       config["paper_presets"]["custom"]["back"])
        self.assertEqual(limits, {"default": 30, "min": 24, "max": 34})
        with tempfile.TemporaryDirectory() as tmp, patch("app._load_web_config", return_value=config), \
                patch("app.OUTPUT_DIR", Path(tmp)), patch("app.HandWriter") as writer:
            writer.return_value.save_pdf.return_value = None
            generate_images({}, "正文", "custom", font_size=34)
            self.assertEqual(writer.call_args.args[1]["font_size"], 34)
            self.assertEqual(writer.call_args.args[2]["font_size"], 44)
            self.assertEqual(writer.call_args.args[1]["legacy_reference_font_size"], 30)
            self.assertEqual(writer.call_args.args[2]["legacy_reference_font_size"], 40)
            self.assertEqual(config["paper_presets"]["custom"]["front"]["font_size"], 30)
            self.assertEqual(config["paper_presets"]["custom"]["back"]["font_size"], 40)
            with self.assertRaisesRegex(ValueError, "字号必须是 24 至 34"):
                generate_images({}, "正文", "custom", font_size=35)
            self.assertEqual(writer.call_count, 1)

    def test_legacy_body_and_metadata_share_original_bottom_line(self):
        with tempfile.TemporaryDirectory() as tmp:
            bg = Path(tmp) / "white.png"
            Image.new("RGB", (500, 700), "white").save(bg)
            meta_text = {"year": "2", "month": "9", "day": "6", "venue": "国", "attendees": "国\n国"}
            base_layout = {"bg_file": str(bg), "start_y": 140, "line_spacing": 71,
                           "font_size": 50, "left_margin": 20, "right_margin": 20,
                           "bottom_margin": 20, "meta_position": {
                               key: {"x": 20, "y": 10, "width": 200, "height": 180} for key in meta_text}}
            blank = Image.new("RGB", (500, 700), "white")
            for font in ("Aa偏偏你是我的期许.ttf", "Aa祝你我明媚向春天.ttf"):
                font_path = str(Path(__file__).resolve().parents[1] / "fonts" / font)
                body_bottoms = []
                meta_bottoms = {key: [] for key in meta_text}
                for size in (40, 50, 57):
                    with self.subTest(font=font, size=size):
                        layout = dict(base_layout, font_size=size)
                        if size != 50:
                            layout["legacy_reference_font_size"] = 50
                        writer = HandWriter([font_path], layout, layout, rng=NoJitterRandom(42))
                        self.assertEqual(writer.legacy_baseline_shift,
                                         HandWriter._legacy_body_bottom(50) - HandWriter._legacy_body_bottom(size))
                        writer.write_text("国")
                        bounds = ImageChops.difference(writer.current_image, blank).getbbox()
                        body_bottoms.append(bounds[3])
                        writer._load_new_page()
                        self.assertEqual(writer.legacy_baseline_shift,
                                         HandWriter._legacy_body_bottom(50) - HandWriter._legacy_body_bottom(size))
                        writer.write_text("国")
                        back_bounds = ImageChops.difference(writer.current_image, blank).getbbox()
                        self.assertLessEqual(abs(back_bounds[3] - bounds[3]), 1)
                        for key, text in meta_text.items():
                            metadata = HandWriter([font_path], layout, layout, rng=NoJitterRandom(42))
                            metadata.write_meta({key: text})
                            meta_bounds = ImageChops.difference(metadata.current_image, blank).getbbox()
                            meta_bottoms[key].append(meta_bounds[3])
                self.assertLessEqual(max(body_bottoms) - min(body_bottoms), 2)
                for key, bottoms in meta_bottoms.items():
                    with self.subTest(font=font, field=key):
                        self.assertLessEqual(max(bottoms) - min(bottoms), 3)

    def test_legacy_dates_keep_original_ink_center_when_smaller(self):
        with tempfile.TemporaryDirectory() as tmp:
            bg = Path(tmp) / "white.png"
            blank = Image.new("RGB", (500, 700), "white")
            blank.save(bg)
            for font in ("Aa偏偏你是我的期许.ttf", "Aa祝你我明媚向春天.ttf"):
                font_path = str(Path(__file__).resolve().parents[1] / "fonts" / font)
                for key, text, box_width in (("year", "2026", 140), ("month", "9", 80), ("day", "26", 80)):
                    centers, bottoms = [], []
                    for size in (50, 40):
                        with self.subTest(font=font, field=key, size=size):
                            layout = {"bg_file": str(bg), "start_y": 140, "line_spacing": 71,
                                      "font_size": size, "left_margin": 20, "right_margin": 20,
                                      "bottom_margin": 20, "meta_position": {
                                          key: {"x": 20, "y": 10, "width": box_width, "height": 100}}}
                            if size == 40:
                                layout["legacy_reference_font_size"] = 50
                            writer = HandWriter([font_path], layout, layout, rng=NoJitterRandom(42))
                            writer.write_meta({key: text})
                            bounds = ImageChops.difference(writer.current_image, blank).getbbox()
                            centers.append((bounds[0] + bounds[2]) / 2)
                            bottoms.append(bounds[3])
                    with self.subTest(font=font, field=key):
                        self.assertLessEqual(abs(centers[0] - centers[1]), 3)
                        self.assertLessEqual(abs(bottoms[0] - bottoms[1]), 3)

                layout["meta_position"] = {"month": {"x": 20, "y": 10, "width": 55, "height": 100}}
                small = HandWriter([font_path], layout, layout, rng=NoJitterRandom(42))
                # 宽度不足时最多移到字段右边缘，不改变原有自动换行规则。
                self.assertLessEqual(small._legacy_date_horizontal_shift("9", 55), 5)
                self.assertEqual(small._legacy_date_horizontal_shift("9\n9", 55), 0)

    def test_grid_size_uses_existing_bottom_alignment(self):
        with tempfile.TemporaryDirectory() as tmp, patch("app.OUTPUT_DIR", Path(tmp)), \
                patch("app.HandWriter") as writer:
            writer.return_value.save_pdf.return_value = None
            generate_images({}, "正文", "kaochatanhujilu", font_size=76)
            front, back = writer.call_args.args[1:3]
            self.assertEqual((front["font_size"], back["font_size"]), (76, 76))
            self.assertNotIn("legacy_reference_font_size", front)
            self.assertNotIn("legacy_reference_font_size", back)

    def test_real_render_with_adjusted_size(self):
        with tempfile.TemporaryDirectory() as tmp, patch("app.OUTPUT_DIR", Path(tmp)):
            files, _, prefix, pdf = generate_images({}, "简短正文", "default", font_size=57)
            self.assertEqual(files, [f"{prefix}_page_1.jpg"])
            self.assertTrue((Path(tmp) / files[0]).is_file())
            self.assertEqual(pdf, f"{prefix}.pdf")

    def test_selected_template_changes_limits(self):
        config = {"paper_type": "single_sided_18lines"}
        with patch("app._load_web_config", return_value=config):
            self.assertEqual(Inputs(self.client.get("/").text).find("font_size")["value"], "110")
            _, front, back, _ = resolve_paper_layout(config)
        self.assertEqual(_web_font_size_limits(front, back)["max"], 126)

    def test_cap_for_large_template_and_config_error_fallback(self):
        layout = {"font_size": 150, "line_spacing": 200}
        self.assertEqual(_web_font_size_limits(layout, layout)["max"], 160)
        layout = {"font_size": 200, "line_spacing": 250}
        self.assertEqual(_web_font_size_limits(layout, layout)["max"], 200)
        with patch("app._load_web_config", side_effect=RuntimeError("配置损坏")), \
                patch.object(app.logger, "exception"):
            response = self.client.get("/")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(Inputs(response.text).find("font_size")["value"], "50")


if __name__ == "__main__":
    unittest.main()
