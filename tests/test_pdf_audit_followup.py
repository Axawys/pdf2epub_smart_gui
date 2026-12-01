from unittest import TestCase
from xml.etree import ElementTree as ET

from PIL import Image, ImageDraw

from epub_toc import matching_numbered_heading
from poppler_epub import Bookmark, Row, line_with_underscores, repair_outline_identifiers, repair_words, text
from scan_layout import CAPTION, captioned_picture_boxes


class AuditFollowupTests(TestCase):
    def test_rereads_damaged_text_in_the_right_script(self):
        element = ET.Element("text")
        element.text = "Шаблоны представляют собой НТМL-стр�ицы. Дело в том"
        recognized = [(word, 22) for word in "Шаблоны представляют собой НТМГ--страницы. Дело в том".split()]
        self.assertIn("HTML-страницы.", repair_words(text(element), recognized))
        self.assertEqual(repair_words("h�ader, num, var1", [("header,", 94), ("num,", 94), ("var1", 94)]),
                         "header, num, var1")

    def test_repairs_bookmark_and_matches_printed_title_on_its_own_page(self):
        target = ("section-0212.xhtml", "b-field")
        entry = Bookmark("7.3.14. Поле GenericlPAddressField для ввода IP-адреса", 1, target[1])
        part = ET.Element("text")
        part.text = "forms.GenericIPAddressField. forms.GenericIPAddressField"
        repair_outline_identifiers([(entry, 0)], [[Row(1, [part], {})]])
        self.assertIn("GenericIPAddressField", entry.label)
        printed = "7.3.14. Поле GenericJPAddressField для ввода IP-адреса"
        entries = {"field": [(entry.label, target)]}
        self.assertEqual(matching_numbered_heading(printed, "239", entries, {target: 239}), [(entry.label, target)])
        self.assertEqual(matching_numbered_heading(printed, "240", entries, {target: 239}), [])

    def test_all_aligned_panels_are_kept_with_their_shared_caption(self):
        self.assertIsNotNone(CAPTION.match("Рис_ 9.44. Содержимое таблиц"))
        picture = Image.new("L", (800, 1000), 255)
        draw = ImageDraw.Draw(picture)
        draw.rectangle((150, 200, 604, 345), fill=25)
        draw.rectangle((150, 378, 604, 523), fill=25)
        caption = (200, 549, 570, 567)
        [region] = captioned_picture_boxes(picture, [caption], grouped={caption})
        self.assertLessEqual(region[1], 200)
        self.assertGreaterEqual(region[3], 523)

    def test_recovers_a_visible_underscore_in_an_ocr_path(self):
        image = Image.new("L", (140, 50), 180)
        words = [((4, 10, 106, 73), "'/public"), ((143, 10, 220, 72), "html/'")]
        self.assertEqual(line_with_underscores(image, words), "'/public html/'")
        ImageDraw.Draw(image).line((54, 35, 69, 35), fill=30, width=2)
        self.assertEqual(line_with_underscores(image, words), "'/public_html/'")
