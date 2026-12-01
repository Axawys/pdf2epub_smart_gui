from unittest import TestCase
from xml.etree import ElementTree as ET

from poppler_epub import Bookmark, Row, render_page, repair_words


def row(value, top, size, bold=False):
    part = ET.Element("text", {"left": "46", "top": str(top - size), "width": "350",
                               "height": str(size), "font": "0"})
    (ET.SubElement(part, "b") if bold else part).text = value
    return Row(top, [part], {"0": (size, "Regular")})


class ProseAuditTests(TestCase):
    def test_repairs_a_short_damaged_word_between_matching_neighbors(self):
        source = "Такая схема приемлема �з том случае."
        recognized = [(word, 96) for word in "Такая схема приемлема в том случае.".split()]
        self.assertEqual(repair_words(source, recognized), "Такая схема приемлема в том случае.")
        recognized[3] = ("в", 88)
        self.assertEqual(repair_words(source, recognized), source)
        recognized[3] = ("в", 96)
        recognized[4] = ("ином", 96)
        self.assertEqual(repair_words(source, recognized), source)

    def test_fuzzy_numbered_heading_keeps_its_anchor_and_folds_its_continuation(self):
        title = "7.6. Использование в формах POST-запросов для отправки данных на сервер"
        bookmark = Bookmark(title, 276, "chapter")
        rows = [
            row("7.6. Использование в формах РОSТ-3anpocos", 563, 18, bold=True),
            row("для отправки данных на сервер", 582, 18, bold=True),
            row("В форму можно ввести данные.", 604, 11),
        ]
        markup = render_page(276, rows, [], [bookmark], 488)
        self.assertIn(f'<h2 id="chapter">{title}</h2>', markup)
        self.assertIn("<p>В форму можно ввести данные.</p>", markup)
        self.assertEqual(markup.count("для отправки данных на сервер"), 1)

    def test_approximate_prose_match_cannot_take_a_heading_anchor(self):
        title = "7.6. Использование в формах POST-запросов для отправки данных на сервер"
        bookmark = Bookmark(title, 276, "chapter")
        rows = [row(title.replace("POST", "РОSТ"), 540, 11)]
        markup = render_page(276, rows, [], [bookmark], 488)
        self.assertEqual(bookmark.fragment, "")
        self.assertNotIn("<h2", markup)
