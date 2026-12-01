from unittest import TestCase
from xml.etree import ElementTree as ET

from epub_toc import XHTML, find_rows, rewrite_row


class PrintedContentsTest(TestCase):
    def test_leaders_with_ocr_punctuation_and_their_page_numbers(self):
        samples = (
            ("2.2.2. Списки", "................ :.49", "49"),
            ("5.6. Параметры запроса", "............. ,.137", "137"),
            ("Поле FloatField", ".............. : ... 238", "238"),
            ("Пример работы", "........... 308.", "308"),
            ("13.1. Подготовка сайта", "............. 5.83", "583"),
            ("Предисловие", "............. xiv", "xiv"),
        )
        tree = ET.Element(f"{{{XHTML}}}html")
        body = ET.SubElement(tree, f"{{{XHTML}}}body")
        ET.SubElement(body, f"{{{XHTML}}}h1").text = "Оглавление"
        for title, leader, _ in samples:
            ET.SubElement(body, f"{{{XHTML}}}p").text = f"{title} {leader}"
        ET.SubElement(body, f"{{{XHTML}}}h1").text = "Глава 1"
        ET.SubElement(body, f"{{{XHTML}}}p").text = "Строка вне оглавления ............ 12"

        rows, continuation = find_rows(tree, False, False)
        self.assertEqual([(row.title, row.page) for row in rows], [(title, page) for title, _, page in samples])
        self.assertFalse(continuation)
        rewrite_row(rows[0], "EPUB/contents.xhtml",
                    {"222списки": [("2.2.2. Списки", ("EPUB/chapter.xhtml", "lists"))]}, {}, {}, 1)
        self.assertEqual(rows[0].element.find(".//{*}a").get("href"), "chapter.xhtml#lists")
        self.assertEqual(rows[0].element.find("./{*}span[@class='toc-page']").text, "49")

    def test_dotted_numbers_without_a_leader_stay_in_text(self):
        tree = ET.fromstring(f'<html xmlns="{XHTML}"><body><h1>Оглавление</h1><p>2.2.2. Списки 49</p></body></html>')
        self.assertEqual(find_rows(tree, False, False), ([], False))
