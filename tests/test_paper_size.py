import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image, PdfParser

from handwrite import HandWriter, resolve_paper_layout
from paper_size import normalize_paper_size
from template_editor import parse_template
from test_template_editor import sample


class PaperSizeTests(unittest.TestCase):
    def test_default_and_invalid_size(self):
        self.assertEqual(normalize_paper_size(), dict(width_mm=210, height_mm=297))
        for raw in ([], {}, {'width_mm': 210}, {'width_mm': True, 'height_mm': 297},
                    {'width_mm': float('nan'), 'height_mm': 297},
                    {'width_mm': 0, 'height_mm': 297}, {'width_mm': 210, 'height_mm': 1001}):
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                normalize_paper_size(raw)

    def test_editor_save_roundtrip_and_layout_propagation(self):
        data = sample()
        _, old, _ = parse_template(data)
        self.assertEqual(old['paper_size'], dict(width_mm=210, height_mm=297))
        data['paper_size'] = dict(width_mm=297, height_mm=210)
        _, preset, _ = parse_template(data)
        with patch('handwrite.build_paper_presets', return_value={'test_paper': preset}):
            _, front, back, _ = resolve_paper_layout({'paper_type': 'test_paper'})
        self.assertEqual(front['paper_size'], data['paper_size'])
        self.assertEqual(back['paper_size'], data['paper_size'])
        self.assertNotIn('paper_size', preset['front'])

    def test_pdf_media_boxes_for_different_pixel_sizes(self):
        # 各页像素大小及宽高比不同，物理页尺寸仍须完全一致。
        for size in (None, dict(width_mm=297, height_mm=210), dict(width_mm=148, height_mm=210),
                     dict(width_mm=215.9, height_mm=279.4)):
            with self.subTest(size=size), tempfile.TemporaryDirectory() as tmp:
                writer = HandWriter.__new__(HandWriter)
                writer.current_image = None
                writer.config_front = {} if size is None else {'paper_size': size}
                writer.pages = [Image.new('RGB', dims, 'white') for dims in ((595, 842), (420, 600), (600, 400))]
                path = writer.save_pdf(str(Path(tmp) / 'test'))
                # PDF 增量追加会保留历史对象，按最终页树读取，不统计原始字节中的旧 MediaBox。
                parser = PdfParser.PdfParser(filename=path)
                boxes = [parser.read_indirect(ref)[b'MediaBox'][2:] for ref in parser.pages]
                parser.close()
                self.assertEqual(len(boxes), 3)
                expected = normalize_paper_size(size)
                for width, height in boxes:
                    self.assertAlmostEqual(float(width) * 25.4 / 72, expected['width_mm'], places=4)
                    self.assertAlmostEqual(float(height) * 25.4 / 72, expected['height_mm'], places=4)

    def test_mismatched_ratio_preserves_image_and_adds_white_space(self):
        writer = HandWriter.__new__(HandWriter)
        writer.current_image = None
        writer.config_front = {'paper_size': dict(width_mm=210, height_mm=297)}
        writer.pages = [Image.new('RGB', (200, 200), 'black')]
        images = []
        with patch.object(Image.Image, 'save', autospec=True, side_effect=lambda image, *a, **kw: images.append(image.copy())):
            writer.save_pdf('unused')
        self.assertEqual(images[0].size, (200, 283))
        self.assertEqual(images[0].getpixel((0, 0)), (255, 255, 255))
        self.assertEqual(images[0].getpixel((100, 141)), (0, 0, 0))
        self.assertEqual(writer.pages[0].size, (200, 200))


if __name__ == '__main__':
    unittest.main()
