from unittest import TestCase
from unittest.mock import patch
from xml.etree import ElementTree as ET

from PIL import Image, ImageDraw

from poppler_epub import (Bookmark, Row, compose_captioned_figures, compose_listings, has_fragmented_title, header_key,
                          render_page, repair_words)
from scan_layout import (captioned_picture_boxes, classify_regions, picture_beside_caption,
                         separated_screenshot, stacked_frames)
from scan_ocr import (ScanPage, english_candidates, fragmented_lines, is_scanned_bullet, restore_english,
                      restore_fragmented_terms, restore_notice_headings, restore_part_number,
                      word_confidence, word_text, words_in)


def line(*words):
    root = ET.Element("span", {"class": "ocr_line"})
    for text, box, confidence in words:
        ET.SubElement(root, "span", {
            "class": "ocrx_word",
            "title": f"bbox {box}; x_wconf {confidence}",
        }).text = text
    return root


class FragmentedTermsTest(TestCase):
    def test_rejoins_low_confidence_fragments_using_a_bookmark(self):
        primary = line(
            ("и", "760 991 778 1019", 92),
            ("Ме", "794 991 928 1019", 26),
            ("Е", "849 986 863 1025", 15),
            ("ти],", "868 991 928 1019", 15),
            ("но", "943 991 972 1019", 93),
        )
        english = line(("NetEmul,", "794 991 928 1019", 91))
        restore_fragmented_terms(list(fragmented_lines(primary)), english, {"netemul"})
        self.assertEqual(list(map(word_text, words_in(primary))), ["и", "NetEmul,", "но"])
        self.assertEqual(word_confidence(words_in(primary)[1]), 91)

    def test_checks_vocabulary_confidence_and_position(self):
        for box, score, vocabulary in [
            ("794 991 928 1019", 91, {"netest"}),
            ("794 991 928 1019", 65, {"netemul"}),
            ("794 1051 928 1079", 91, {"netemul"}),
        ]:
            with self.subTest(box=box, score=score, vocabulary=vocabulary):
                primary = line(
                    ("Ме", "794 991 928 1019", 26),
                    ("Е", "849 986 863 1025", 15),
                    ("ти],", "868 991 928 1019", 15),
                )
                english = line(("NetEmul,", box, score))
                restore_fragmented_terms(list(fragmented_lines(primary)), english, vocabulary)
                self.assertEqual(list(map(word_text, words_in(primary))), ["Ме", "Е", "ти],"])

    def test_short_button_label_uses_the_matching_english_word(self):
        primary = ET.Element("p", {"class": "ocr_par"})
        primary.append(line(("Sign", "960 640 1020 675", 92), ("Фр", "1030 640 1075 675", 88)))
        candidates = list(english_candidates(primary, set()))
        restore_english(candidates, line(("If", "1030 640 1075 675", 92)))
        self.assertEqual(list(map(word_text, words_in(primary))), ["Sign", "Фр"])
        restore_english(candidates, line(("Up", "1030 640 1075 675", 92)))
        self.assertEqual(list(map(word_text, words_in(primary))), ["Sign", "Up"])

    def test_rereads_a_confusable_russian_notice(self):
        primary = line(("BAXHO!", "50 30 180 56", 89))
        picture = Image.new("L", (240, 110), "white")
        command = ["tesseract", "stdin", "stdout", "-l", "rus+eng", "--psm", "3"]
        with patch("scan_ocr.run_ocr", return_value=line(("ВАЖНО!", "10 10 140 36", 96))) as ocr:
            restore_notice_headings(primary, picture, command)
        self.assertEqual(word_text(words_in(primary)[0]), "ВАЖНО!")
        self.assertEqual(ocr.call_args.args[0][-4:], ["-l", "rus", "--psm", "7"])


class ScannedBulletTest(TestCase):
    def test_checks_a_solid_isolated_mark_in_the_scan(self):
        bounds = (14, 8, 765, 40)
        marker = (14, 17, 26, 29)
        following = ("Пункт", 93, (54, 8, 145, 35))
        picture = Image.new("L", (180, 48), "white")
        pen = ImageDraw.Draw(picture)
        pen.ellipse((14, 17, 25, 28), fill="black")
        for value in ("o", "e", "е", "®"):
            with self.subTest(value=value):
                self.assertTrue(is_scanned_bullet(picture, bounds, [(value, 89, marker), following]))
        self.assertFalse(is_scanned_bullet(picture, bounds, [("»", 90, marker), following]))
        attached = ("Пункт", 93, (28, 8, 119, 35))
        self.assertFalse(is_scanned_bullet(picture, bounds, [("o", 75, marker), attached]))
        pen.ellipse((14, 17, 25, 28), fill="white", outline="black", width=2)
        self.assertFalse(is_scanned_bullet(picture, bounds, [("o", 69, marker), following]))

    def test_renders_consecutive_bullets_as_a_list_and_keeps_arrow_text(self):
        page = ScanPage([(1, "bullet", "Первый"), (2, "bullet", "Второй"), (3, "text", "» Подпункт")], {}, None)
        markup = page.render(1, [Bookmark("Первый", 1, "first")], {})
        self.assertIn('<ul class="scan-list">\n<li id="first">Первый</li>\n<li>Второй</li>\n</ul>', markup)
        self.assertIn("<p>» Подпункт</p>", markup)


class FrontMatterTest(TestCase):
    def test_scanned_part_number_follows_the_bookmark(self):
        page = ScanPage([(1, "heading", "ЧАСТЬ L")], {}, None)
        bookmark = Bookmark("ЧАСТЬ I. КРАТКИЕ ТЕОРЕТИЧЕСКИЕ ОСНОВЫ", 17)
        self.assertIn("<h2>ЧАСТЬ I.</h2>", page.render(17, [bookmark], {}))
        self.assertEqual(restore_part_number("ЧАСТЬ L", [Bookmark("ЧАСТЬ L. Указатель", 17)]), "ЧАСТЬ L")
        self.assertEqual(restore_part_number("ЧАСТЬ L", []), "ЧАСТЬ L")

    def test_detects_large_letters_split_between_text_and_images(self):
        page = ET.Element("page", {"width": "488", "height": "638"})
        text = ET.SubElement(page, "text", {"top": "130", "height": "94", "font": "0"})
        text.text = "on,"
        rows = [Row(203, [text], {"0": (70, "Bold")})]
        background = (0, 0, 488, 638)
        fragments = [(64, 133, 227, 216), (235, 134, 289, 202)]
        self.assertTrue(has_fragmented_title(page, rows, [background, *fragments]))
        self.assertFalse(has_fragmented_title(page, rows, fragments))
        self.assertFalse(has_fragmented_title(page, rows, [background, (80, 460, 243, 543), (245, 460, 299, 528)]))


class ProseOCRTest(TestCase):
    def test_repairs_corrupted_words_and_preserves_intact_text(self):
        source = "Любое вiб-приложение на Python работает fежду системами."
        recognized = [(word, 92) for word in "Любое веб-приложение на Рython работает между системами.".split()]
        self.assertEqual(repair_words(source, recognized), "Любое веб-приложение на Python работает между системами.")
        self.assertEqual(repair_words("СУБ�.", [("СУБД.", 93)]), "СУБД.")
        self.assertEqual(repair_words("СУБ�.", [("СУБД.", 35)]), "СУБ�.")
        self.assertEqual(repair_words("НТМL", [("НТМГ", 95)]), "НТМL")
        self.assertEqual(repair_words("НТМL", [("HTML", 95)]), "HTML")

    def test_keeps_wrapped_prose_and_reassembles_a_numbered_heading(self):
        rows = []
        for value, top, width in (
            ("Пример в PDF. Та\u00ad", 50, 400),
            ("ким образом, данные получены из", 62, 400),
            ("СУБД.", 80, 40),
            ("2.1.3. Фреймворки Django и Bootstrap", 110, 340),
            ("для разработки веб-приложений", 126, 320),
            ("Любое веб-приложение состоит из частей.", 153, 380),
        ):
            part = ET.Element("text", {"left": "46", "top": str(top - 10), "width": str(width),
                                       "height": "14", "font": "0"})
            part.text = value
            rows.append(Row(top, [part], {"0": (11, "Regular")}))
        title = "2.1.3. Фреймворки Django и Bootstrap для разработки веб-приложений"
        markup = render_page(44, rows, [], [Bookmark(title, 44, "chapter")], 488)
        self.assertIn("Та&#173;ким образом, данные получены из СУБД.</p>", markup)
        self.assertIn(f'<h2 id="chapter">{title}</h2>', markup)
        self.assertIn("<p>Любое веб-приложение состоит из частей.</p>", markup)


class ListingTest(TestCase):
    def test_fragmented_banner_uses_the_second_render_and_removes_its_text_fragments(self):
        picture = Image.new("L", (800, 1000), "white")
        page = ET.Element("page", {"width": "800", "height": "1000"})
        banner = (70, 200, 730, 222)
        rows = []
        for value, top, height in (
            ("Пример приведён в листин\u00ad", 165, 12),
            ("ге 3.11, страница border_2.html.", 177, 12),
            ("�11. � Ьonter_2.htm1", 205, 12),
            ("[л�н�", 195, 36),
            ('<meta name="viewport" content="initial-scale=l">', 230, 12),
            ("<title>border 2</title>", 244, 12),
        ):
            part = ET.Element("text", {"left": "70", "top": str(top), "width": "240",
                                       "height": str(height), "font": "0"})
            part.text = value
            rows.append(Row(top + height * 0.78, [part], {"0": (10, "Regular")}))
        wrong = "Листинг 3.14. Страница border_2.htmi"
        correct = "Листинг 3.11. Страница border_2.html"
        ocr = [[((0, 0, 20, 10), word) for word in label.split()] for label in (wrong, correct)]
        with patch("poppler_epub.page_picture", return_value=picture), patch(
                "poppler_epub.listing_ocr", side_effect=[[line] for line in ocr]):
            retained, blocks, regions = compose_listings(None, 1, page, picture, rows, [banner], [], None, [])
        self.assertEqual(regions, [banner])
        html = render_page(1, retained, blocks, [], 800)
        self.assertIn(f'<p class="listing-title"><em>{correct}</em></p>', html)
        self.assertIn("initial-scale=1", html)
        self.assertIn("&lt;title&gt;border_2&lt;/title&gt;", html)
        self.assertNotIn("�", html)

    def test_code_near_the_top_is_not_filtered_as_a_running_header(self):
        page = ET.Element("page", {"height": "638"})
        part = ET.Element("text")
        row = Row(97.7, [part], {})
        part.text = "urlpatterns = ["
        self.assertIsNone(header_key(row, page))
        part.text = "Представления и маршрутизация"
        self.assertIsNotNone(header_key(row, page))

    def test_listing_banner_becomes_italic_text_followed_by_preformatted_code(self):
        picture = Image.new("L", (800, 1000), "white")
        pen = ImageDraw.Draw(picture)
        banner = (70, 200, 730, 222)
        pen.rectangle(banner, fill=175)
        page = ET.Element("page", {"width": "800", "height": "1000"})
        rows = []
        for value, x, y in (("if ready:", 70, 236), ("run()", 94, 250), ("Описание примера", 70, 273)):
            part = ET.Element("text", {"left": str(x), "top": str(y - 8), "width": "120",
                                       "height": "10", "font": "0"})
            part.text = value
            rows.append(Row(y, [part], {"0": (10, "Regular")}))
        label = "Листинг 5.2. Код файла example.py"
        with patch("poppler_epub.listing_ocr", return_value=[[((0, 0, 20, 10), word) for word in label.split()]]):
            retained, blocks, regions = compose_listings(None, 1, page, picture, rows, [banner], [], None, [])
        self.assertEqual(regions, [banner])
        html = render_page(1, retained, blocks, [], 800)
        self.assertIn(f'<p class="listing-title"><em>{label}</em></p>', html)
        self.assertIn("<pre><code>if ready:\n    run()</code></pre>", html)
        self.assertIn("<p>Описание примера</p>", html)

    def test_unrelated_image_strip_remains_an_image(self):
        picture = Image.new("L", (800, 1000), "white")
        page = ET.Element("page", {"width": "800", "height": "1000"})
        with patch("poppler_epub.listing_ocr", return_value=[[((0, 0, 20, 10), "Меню")]]):
            result = compose_listings(None, 1, page, picture, [], [(70, 200, 730, 222)], [], None, [])
        self.assertEqual(result, ([], [], []))


class ScannedFigureTest(TestCase):
    def test_dark_screenshot_with_no_clear_frame_stays_next_to_its_caption(self):
        picture = Image.new("L", (800, 1000), "white")
        pen = ImageDraw.Draw(picture)
        pen.rounded_rectangle((160, 300, 444, 560), radius=70, fill=45)
        caption = (465, 390, 720, 410)
        self.assertEqual(picture_beside_caption(picture, caption, 250, ()), (160, 300, 445, 561))
        self.assertIsNone(picture_beside_caption(picture, caption, 320, ()))

    def test_captioned_picture_supports_pale_frames_and_side_captions(self):
        picture = Image.new("L", (800, 1000), "white")
        pen = ImageDraw.Draw(picture)
        pen.rectangle((150, 88, 490, 310), outline=200, width=3)
        pen.rectangle((115, 413, 490, 680), outline="black", width=3)
        pen.rectangle((155, 495, 453, 528), fill="black")
        pen.rectangle((509, 537, 724, 549), fill="black")
        boxes = captioned_picture_boxes(picture, [(185, 322, 480, 341), (509, 535, 726, 552)])
        self.assertEqual(len(boxes), 2)
        self.assertLessEqual(boxes[0][1], 88)
        self.assertGreater(boxes[0][3], 310)
        self.assertLess(boxes[1][2], 509)
        self.assertLessEqual(boxes[1][1], 413)
        self.assertGreater(boxes[1][3], 680)

    def test_captioned_picture_preserves_its_outline_and_adjacent_prose(self):
        picture = Image.new("RGB", (800, 1000), "white")
        pen = ImageDraw.Draw(picture)
        pen.rectangle((150, 200, 520, 525), outline="black", width=2)
        pen.rectangle((150, 200, 520, 369), fill="black")
        pen.rectangle((170, 463, 506, 473), fill="black")
        pen.rectangle((60, 170, 530, 179), fill="black")
        pen.rectangle((190, 545, 499, 555), fill="black")
        caption = (190, 541, 500, 559)
        boxes = captioned_picture_boxes(picture, [caption])
        self.assertEqual(len(boxes), 1)
        left, top, right, bottom = boxes[0]
        self.assertLessEqual(left, 150)
        self.assertLessEqual(top, 200)
        self.assertGreater(right, 520)
        self.assertGreater(bottom, 525)
        self.assertGreater(top, 179)
        self.assertLess(bottom, 541)

        page = ET.Element("page", {"width": "800", "height": "1000"})
        rows = []
        for label, x, y, width in (
            ("Абзац перед рисунком", 60, 167, 465),
            ("Текст внутри снимка", 178, 462, 190),
            ("Абзац сбоку", 555, 462, 169),
            ("Рис. 1.1. Сайт", 190, 541, 310),
        ):
            element = ET.Element("text", {"left": str(x), "top": str(y), "width": str(width),
                                         "height": "18", "font": "0"})
            element.text = label
            rows.append(Row(y + 14, [element], {"0": (11, "Regular")}))
        with patch("poppler_images.NativeImages.render_picture", return_value=picture):
            from poppler_images import NativeImages

            native = NativeImages(None, Image, None)
            retained, images, _ = compose_captioned_figures(None, 18, page, rows, None, {}, native)
        self.assertEqual(len(images), 1)
        self.assertEqual([row.plain for row in retained], ["Абзац перед рисунком", "Абзац сбоку", "Рис. 1.1. Сайт"])

    def test_screenshot_parts_are_joined_across_whitespace(self):
        image = Image.new("L", (800, 900), "white")
        pen = ImageDraw.Draw(image)
        pen.rectangle((78, 100, 724, 112), fill="black")
        pen.rectangle((78, 206, 724, 336), fill="black")
        footer = (78, 206, 725, 337)
        caption = (190, 350, 613, 370)
        lines = [((100, 120, 690, 143), "= Academy е в. Ф= @")]
        self.assertEqual(separated_screenshot(image, caption, lines, [footer]), (78, 97, 725, 337))
        lines.append(((115, 156, 711, 177), "Длинная строка печатного текста перед снимком"))
        self.assertIsNone(separated_screenshot(image, caption, lines, [footer]))

    def test_overlapping_form_fields_do_not_count_as_stacked_boxes(self):
        boxes = [(684, 569, 854, 598), (684, 591, 854, 620), (684, 617, 853, 646), (684, 640, 853, 671)]
        self.assertIsNone(stacked_frames(boxes, 1380, 1850, 100, 763))

    def test_boxed_labels_and_connectors_stay_in_the_same_figure(self):
        image = Image.new("L", (800, 900), "white")
        pen = ImageDraw.Draw(image)
        lines = [((90, 138, 706, 160), "Абзац перед первой схемой")]
        for start, left, label in ((195, 240, "Рис. 3.4. Первая схема"), (545, 430, "Рис. 3.5. Вторая схема")):
            for top in range(start, start + 5 * 40, 40):
                pen.rectangle((left, top, left + 118, top + 26), outline="black", width=4)
                pen.rectangle((370, top + 7, 404, top + 13), fill="black")
                lines.append(((245, top + 8, 552, top + 17), "Три подписи внутри схемы"))
            lines.append(((218, start + 215, 579, start + 238), label))
        lines.append(((100, 469, 705, 492), "Абзац между двумя схемами"))
        photos = [(370, 202, 405, 370)]

        definitions, figures = classify_regions(image, lines, photos)
        self.assertEqual(definitions, [])
        self.assertEqual(len(figures), 2)
        for (left, top, right, bottom), bounds in zip(figures, [(240, 195, 405, 382), (370, 545, 549, 732)]):
            self.assertLessEqual(left, bounds[0])
            self.assertLessEqual(top, bounds[1])
            self.assertGreaterEqual(right, bounds[2])
            self.assertGreaterEqual(bottom, bounds[3])
            self.assertLess(bottom, bounds[1] + 215)

    def test_caption_recovers_the_whole_drawing(self):
        image = Image.new("L", (640, 900), "white")
        pen = ImageDraw.Draw(image)
        pen.ellipse((205, 230, 435, 460), outline="black", width=4)
        lines = [
            ((85, 180, 555, 205), "Предыдущая строка основного текста"),
            ((315, 448, 327, 461), "р"),
            ((214, 479, 428, 501), "Рис. 2.3. Топология Кольцо"),
        ]
        for photos in ([], [(200, 230, 440, 350)]):
            with self.subTest(photos=photos):
                definitions, figures = classify_regions(image, lines, photos)
                self.assertEqual(definitions, [])
                self.assertEqual(len(figures), 1)
                left, top, right, bottom = figures[0]
                self.assertLessEqual(left, 205)
                self.assertLessEqual(top, 230)
                self.assertGreater(right, 435)
                self.assertGreater(bottom, 460)
                self.assertLess(bottom, 479)

    def test_caption_does_not_crop_the_preceding_prose(self):
        image = Image.new("L", (640, 900), "white")
        pen = ImageDraw.Draw(image)
        pen.rectangle((80, 330, 555, 464), fill="black")
        lines = [
            ((80, 330, 555, 464), "Последняя строка основного текста"),
            ((214, 479, 428, 501), "Рис. 3.2. Подпись"),
        ]
        self.assertEqual(classify_regions(image, lines, []), ([], []))

    def test_caption_keeps_a_short_text_continuation_beside_the_drawing(self):
        image = Image.new("L", (640, 900), "white")
        pen = ImageDraw.Draw(image)
        pen.rectangle((78, 201, 145, 210), fill="black")
        pen.ellipse((250, 202, 470, 435), outline="black", width=4)
        lines = [
            ((79, 170, 551, 195), "Строка текста рядом со схемой"),
            ((78, 201, 146, 211), "сервера."),
            ((203, 454, 478, 478), "Рис. 17.4. Настройки сервера"),
        ]
        photo = (250, 202, 471, 436)
        self.assertEqual(classify_regions(image, lines, [photo]), ([], [photo]))

    def test_caption_does_not_make_another_fragment_of_a_drawing(self):
        image = Image.new("L", (640, 900), "white")
        pen = ImageDraw.Draw(image)
        pen.ellipse((210, 220, 430, 448), outline="black", width=4)
        lines = [
            ((212, 318, 427, 341), "Сетевой и физический уровень"),
            ((203, 461, 478, 478), "Рис. 3.2. Схема"),
        ]
        self.assertEqual(classify_regions(image, lines, []), ([], []))
