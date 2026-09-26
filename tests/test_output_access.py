"""公开文件路由只允许当前会话读取结果，不公开管理员模板草稿。"""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app import app, generate_images, FONT_PATHS, MAX_GENERATION_REQUEST_BYTES
from handwrite import HandWriter
from PIL import Image


class OutputAccessTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.output = root / "output"
        self.output.mkdir()
        self.papers = root / "papers"
        self.papers.mkdir()
        self.output_patch = patch("app.OUTPUT_DIR", self.output)
        self.paper_patch = patch("app.PAPERS_DIR", self.papers)
        self.output_patch.start()
        self.paper_patch.start()
        self.addCleanup(self.output_patch.stop)
        self.addCleanup(self.paper_patch.stop)
        self.client = app.test_client()
        self.other = app.test_client()
        self.prefix = "web_" + "a" * 32
        (self.output / f"{self.prefix}_page_1.jpg").write_bytes(b"image")
        (self.output / f"{self.prefix}.pdf").write_bytes(b"pdf")
        (self.output / "meeting_record_page_1.jpg").write_bytes(b"cli")

    def authorize(self):
        with self.client.session_transaction() as state:
            state["last_result_prefix"] = self.prefix
            state["last_pdf_filename"] = f"{self.prefix}.pdf"

    def test_output_restricted_to_current_session(self):
        image = f"/output/{self.prefix}_page_1.jpg"
        pdf = f"/output/{self.prefix}.pdf"
        self.assertEqual(self.client.get(image).status_code, 404)
        self.authorize()
        for path in (image, pdf):
            response = self.client.get(path)
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.headers["Cache-Control"], "private, no-store")
            self.assertIn("noindex", response.headers["X-Robots-Tag"])
            response.close()
            self.assertEqual(self.other.get(path).status_code, 404)
        for path in ("/output/meeting_record_page_1.jpg", "/output/web_" + "b" * 32 + "_page_1.jpg",
                     f"/output/{self.prefix}_page_0.jpg", f"/output/{self.prefix}_page_1.txt",
                     f"/output/{self.prefix}/editor.json"):
            with self.subTest(path=path):
                self.assertEqual(self.client.get(path).status_code, 404)
        self.client.get("/new")
        self.assertEqual(self.client.get(image).status_code, 404)

    def test_zip_requires_same_session_and_is_not_cached(self):
        self.assertEqual(self.client.get("/download/images.zip").status_code, 404)
        self.authorize()
        response = self.client.get("/download/images.zip")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["Cache-Control"], "private, no-store")
        response.close()
        self.assertEqual(self.other.get("/download/images.zip").status_code, 404)
        self.assertEqual(self.other.get(f"/output/{self.prefix}_images.zip").status_code, 404)

    def test_legacy_result_session_remains_readable(self):
        old_prefix = "web_1234567890"
        (self.output / f"{old_prefix}_page_1.jpg").write_bytes(b"old")
        with self.client.session_transaction() as state:
            state["last_result_prefix"] = old_prefix
        response = self.client.get(f"/output/{old_prefix}_page_1.jpg")
        self.assertEqual(response.status_code, 200)
        response.close()
        self.assertEqual(self.other.get(f"/output/{old_prefix}_page_1.jpg").status_code, 404)

    def test_paper_assets_reveal_only_images(self):
        folder = self.papers / "example" / "revisions" / "v1"
        folder.mkdir(parents=True)
        (folder / "front.png").write_bytes(b"image")
        (folder / "editor.json").write_text('{"draft":"private"}', encoding="utf-8")
        response = self.client.get("/paper-assets/example/revisions/v1/front.png")
        self.assertEqual(response.status_code, 200)
        response.close()
        self.assertEqual(self.client.get("/paper-assets/example/revisions/v1/editor.json").status_code, 404)
        self.assertEqual(self.other.get("/paper-assets/example/revisions/v1/editor.json").status_code, 404)

    def test_oversized_public_form_is_rejected_before_generation(self):
        with patch("app.generate_images") as render:
            response = self.client.post(
                "/generate", data=b"x" * (MAX_GENERATION_REQUEST_BYTES + 1),
                content_type="application/x-www-form-urlencoded",
                headers={"X-Requested-With": "XMLHttpRequest"},
            )
            self.assertEqual(response.status_code, 413)
            render.assert_not_called()

    def test_web_export_uses_project_output_directory(self):
        with patch("app.HandWriter") as writer:
            writer.return_value.save_pdf.return_value = None
            pages, _, prefix, pdf = generate_images({}, "测试", "default")
            self.assertEqual(pages, [])
            self.assertIsNone(pdf)
            self.assertRegex(prefix, r"^web_[0-9a-f]{32}$")
            writer.return_value.save_all.assert_called_once_with(prefix, "jpg", output_dir=self.output)
            writer.return_value.save_pdf.assert_called_once_with(prefix, output_dir=self.output)

    def test_web_export_uses_selected_font(self):
        with patch("app.HandWriter") as writer:
            writer.return_value.save_pdf.return_value = None
            generate_images({}, "测试", "default", font_id="aa-mingmei")
            self.assertEqual(writer.call_args.args[0], [str(FONT_PATHS["aa-mingmei"])])

    def test_invalid_font_is_rejected_before_generation(self):
        with patch("app.generate_images") as render:
            response = self.client.post(
                "/generate",
                data={"content": "正文", "paper_type": "default", "font_id": "../../upload.ttf"},
                headers={"X-Requested-With": "XMLHttpRequest"},
            )
        self.assertEqual(response.status_code, 422)
        self.assertIn("所选字体不可用", response.get_json()["message"])
        render.assert_not_called()

    def test_real_web_generation_and_session_download(self):
        response = self.client.post(
            "/generate",
            data={"content": "正文", "paper_type": "default", "font_id": "aa-mingmei"},
            headers={"X-Requested-With": "XMLHttpRequest"},
        )
        self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
        with self.client.session_transaction() as state:
            prefix = state["last_result_prefix"]
            self.assertEqual(state["last_form_data"]["font_id"], "aa-mingmei")
        self.assertRegex(prefix, r"^web_[0-9a-f]{32}$")
        image_url = f"/output/{prefix}_page_1.jpg"
        pdf_url = f"/output/{prefix}.pdf"
        self.assertTrue((self.output / f"{prefix}_page_1.jpg").is_file())
        self.assertTrue((self.output / f"{prefix}.pdf").is_file())
        for url in (image_url, pdf_url):
            result = self.client.get(url)
            self.assertEqual(result.status_code, 200)
            result.close()
            self.assertEqual(self.other.get(url).status_code, 404)

    def test_writer_output_directory_override(self):
        writer = HandWriter.__new__(HandWriter)
        writer.current_image = Image.new("RGB", (20, 20), "white")
        writer.pages = []
        writer.config_front = {}
        writer.save_all("demo", output_dir=self.output)
        self.assertTrue((self.output / "demo_page_1.jpg").is_file())
        pdf = writer.save_pdf("demo", output_dir=self.output)
        self.assertEqual(pdf, str(self.output / "demo.pdf"))
        self.assertTrue((self.output / "demo.pdf").is_file())


if __name__ == "__main__":
    unittest.main()
