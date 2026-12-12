from unittest import TestCase
from unittest.mock import patch
from xml.etree import ElementTree as ET

from PIL import Image, ImageDraw

from poppler_epub import Row, compose_captioned_figures
from scan_layout import captioned_picture_boxes, classify_regions


class CaptionedFigureAuditTests(TestCase):
    def test_vertical_screenshots_with_aligned_borders_stay_separate(self):
        image = Image.new("L", (800, 1000), 255)
        draw = ImageDraw.Draw(image)
        draw.rectangle((240, 150, 560, 390), outline=0, width=3)
        draw.rectangle((240, 460, 560, 700), outline=0, width=3)
        captions = [((260, 402, 535, 414), "Рис. 1. Первый экран"),
                    ((250, 713, 540, 728), "Рис. 2. Второй экран")]

        _, figures = classify_regions(image, captions, [])
        self.assertEqual(len(figures), 2)
        self.assertLess(figures[0][3], captions[0][0][1])
        self.assertGreater(figures[1][1], captions[0][0][3])
        self.assertLess(figures[1][3], captions[1][0][1])

    def test_pale_area_connects_parts_of_a_captioned_figure(self):
        image = Image.new("L", (800, 1000), 255)
        draw = ImageDraw.Draw(image)
        draw.rectangle((150, 124, 610, 284), fill=202)
        draw.rectangle((156, 285, 600, 410), fill=30)
        draw.rectangle((260, 422, 536, 438), fill=30)

        caption = (260, 420, 537, 439)
        self.assertEqual(captioned_picture_boxes(image, [caption]), [(147, 121, 614, 414)])
        prose = [(184, 142, 530, 164)]
        self.assertEqual(captioned_picture_boxes(image, [caption], prose), [(153, 282, 604, 414)])

    def test_caption_with_punctuation_prefix_removes_ghost_glyphs(self):
        page = ET.Element("page", {"width": "800", "height": "1000"})
        fonts = {"0": (11, "Regular")}
        rows = []
        for top, pieces in (
            (100, [("Обычный абзац", 40, 100, 550, 20)]),
            (360, [("L_JI", 156, 290, 28, 130)]),
            (421, [(".", 258, 420, 4, 18), ("Рис. 6.9. Начальная страница", 264, 420, 280, 20)]),
            (462, [("Следующий абзац", 40, 460, 550, 20)]),
        ):
            parts = []
            for label, x, y, width, height in pieces:
                el = ET.Element("text", {"left": str(x), "top": str(y), "width": str(width),
                                         "height": str(height), "font": "0"})
                el.text = label
                parts.append(el)
            rows.append(Row(top, parts, fonts))

        with patch("poppler_epub.captioned_picture_boxes", return_value=[(150, 270, 610, 400)]):
            kept, images, _ = compose_captioned_figures(
                None, 1, page, rows, None, {}, None, Image.new("L", (800, 1000), 255))
        self.assertEqual(len(images), 1)
        self.assertEqual([row.plain for row in kept], [
            "Обычный абзац", "Рис. 6.9. Начальная страница", "Следующий абзац",
        ])
