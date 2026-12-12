from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
from urllib.parse import unquote, urlsplit
from xml.etree import ElementTree as ET
from zipfile import ZipFile

from PIL import Image

from epub_review import Draft, format_block, remove_text_block
from poppler_epub import Bookmark, package_book, xhtml


class ExistingEpubReviewTests(TestCase):
    def test_photo_captions_follow_mixed_order_and_round_trip(self):
        image = BytesIO()
        Image.new("RGB", (20, 30), "red").save(image, "PNG")
        section = "section.xhtml"
        body = '''<span id="page-1" epub:type="pagebreak"/>
            <p>Opening paragraph</p><figure id="one"><img src="diagram.png"/></figure>
            <p id="caption">Рис. 1.6 Сетевая Академия</p><p>Between the figures</p>
            <figure id="two"><img src="diagram.png"/></figure><p>Closing paragraph</p>'''
        data = package_book({section: xhtml("Chapter", body, "ru")}, [Bookmark("Chapter", 1)],
                            {1: section}, {"diagram.png": image.getvalue()}, "Book", "", "ru")
        with TemporaryDirectory() as directory:
            work = Path(directory)
            draft = Draft(work / "original.pdf", data, None, work, pdf_pages=1)
            page = draft.pages[1]
            added = [{"text": "Standalone caption", "format": "caption"},
                     {"text": "Рис. 1.7 Следующее окно", "format": "caption"}]
            order = [("text", 0), ("figure", 0), ("text", 1), ("text", 2),
                     ("text", 4), ("figure", 1), ("text", 5), ("text", 3)]
            draft.update(1, draft.originals(page), [None, None], added, ["p", "caption", "p", "p"],
                         block_order=order)
            preview = ET.fromstring(draft.reader_preview(1, 560)).find("body")
            self.assertEqual(preview.find("div/p/em").text, "Рис. 1.6 Сетевая Академия")
            self.assertEqual(preview.find("div/p").get("align"), "center")
            self.assertEqual(preview.find("p/em").text, "Standalone caption")
            result = draft.export()
            with ZipFile(BytesIO(result)) as book:
                body = ET.fromstring(book.read("EPUB/" + section)).find("{*}body")
            first = body.find("{*}figure[@id='one']/{*}figcaption[@id='caption']")
            self.assertEqual(first.text, "Рис. 1.6 Сетевая Академия")
            self.assertIn("text-align: center", first.get("style"))
            self.assertEqual(body.findtext("{*}figure[@id='two']/{*}figcaption"), added[1]["text"])
            self.assertEqual(body.findtext("{*}p[@class='photo-caption']"), added[0]["text"])

            reopened = Draft(work / "original.pdf", result, None, work, pdf_pages=1)
            page = reopened.pages[1]
            self.assertEqual(page.formats, ["p", "caption", "p", "caption", "caption", "p"])
            formats = [*page.formats]
            formats[1] = "p"
            reopened.update(1, reopened.originals(page), [None, None], [], formats)
            with ZipFile(BytesIO(reopened.export())) as book:
                body = ET.fromstring(book.read("EPUB/" + section)).find("{*}body")
            plain = body.find("{*}figure[@id='one']/{*}p[@id='caption']")
            self.assertIsNotNone(plain)
            self.assertIsNone(plain.get("style"))

    def test_mixed_order_places_available_and_added_figures_between_text_blocks(self):
        image = BytesIO()
        Image.new("RGB", (20, 30), "red").save(image, "PNG")
        png = image.getvalue()
        section = "section.xhtml"
        body = '''<span id="page-1" epub:type="pagebreak"/>
            <p id="first">First paragraph</p><p id="second">Second paragraph</p>
            <figure id="art"><img src="diagram.png"/><figcaption>Caption</figcaption></figure>
            <p id="third">Third paragraph</p>
            <span id="page-2" epub:type="pagebreak"/><p>Other page</p>'''
        data = package_book({section: xhtml("Chapter", body, "en")}, [Bookmark("Chapter", 1)],
                            {1: section, 2: section}, {"diagram.png": png}, "Book", "", "en")
        with TemporaryDirectory() as directory, patch("epub_review.snapshot", return_value=png):
            work = Path(directory)
            draft = Draft(work / "original.pdf", data, None, work, pdf_pages=2)
            initial = draft.describe(1)
            self.assertEqual(initial["blockOrder"], [
                ("text", 0), ("text", 1), ("figure", 0), ("text", 2), ("text", 3)
            ])
            order = [("text", 0), ("figure", 0), ("text", 2), ("text", 1),
                     ("figure", 1), ("text", 4), ("text", 3)]
            crops = [None, {"box": [.1, .2, .8, .9], "pdfPage": 1}]
            draft.update(1, initial["texts"], crops, [{"text": "Added heading", "format": "h2"}],
                         block_order=order)
            draft.describe(2)
            self.assertEqual(draft.describe(1)["blockOrder"], order)
            preview = ET.fromstring(draft.reader_preview(1, 560)).find("body")
            self.assertEqual([el.tag for el in preview], ["p", "div", "p", "div", "h2", "p"])
            self.assertEqual(preview.find("div/p/em").text, "Caption")

            with ZipFile(BytesIO(draft.export())) as book:
                body = ET.fromstring(book.read("EPUB/" + section)).find("{*}body")
                self.assertEqual([el.tag.rsplit("}", 1)[-1] for el in body],
                                 ["span", "p", "figure", "p", "figure", "h2", "p", "span", "p"])
                self.assertEqual(body.find("{*}figure[@id='art']/{*}figcaption").text, "Caption")
                self.assertEqual(body[3].get("id"), "second")
                self.assertEqual(body[5].text, "Added heading")
                self.assertEqual(body[6].get("id"), "third")
                self.assertEqual(body[-1].text, "Other page")

            with self.assertRaisesRegex(ValueError, "Некорректный порядок"):
                draft.update(1, initial["texts"], crops, [], block_order=order)

    def test_definitions_round_trip_as_one_framed_block(self):
        source = "section.xhtml"
        body = '''<span id="page-1" epub:type="pagebreak"/>
            <p id="entry">SSID (Service Set Identifier) — network name.</p>
            <div class="definition"><p>Old term — first paragraph.</p><p>Second paragraph.</p></div>'''
        content = package_book({source: xhtml("Chapter", body, "en")}, [Bookmark("Chapter", 1)],
                               {1: source}, {}, "Book", "", "en")
        with TemporaryDirectory() as directory:
            work = Path(directory)
            draft = Draft(work / "original.pdf", content, None, work, pdf_pages=1)
            page = draft.pages[1]
            self.assertEqual(page.formats, ["p", "definition"])
            self.assertEqual(draft.originals(page)[1], "Old term — first paragraph.\n\nSecond paragraph.")
            texts = [draft.originals(page)[0], "New term — first paragraph.\n\nSecond paragraph."]
            added = [{"text": "Protocol — first line.\n\nSecond paragraph.", "format": "definition"}]
            draft.update(1, texts, [], added, ["definition", "definition"])
            preview = ET.fromstring(draft.reader_preview(1, 560))
            self.assertEqual(len(preview.findall(".//table")), 3)
            self.assertIn("double", preview.find(".//table").get("style"))
            self.assertEqual([el.text for el in preview.findall(".//strong")], ["SSID", "New term", "Protocol"])
            result = draft.export()
            with ZipFile(BytesIO(result)) as book:
                rendered = ET.fromstring(book.read("EPUB/" + source))
            first = rendered.find(".//{*}div[@id='entry']")
            self.assertEqual(first.get("class"), "definition")
            self.assertIn("double", first.get("style"))
            self.assertEqual(first.find("{*}strong").tail, " (Service Set Identifier) — network name.")

            reopened = Draft(work / "original.pdf", result, None, work, pdf_pages=1)
            page = reopened.pages[1]
            self.assertEqual(page.formats, ["definition", "definition", "definition"])
            self.assertEqual(reopened.originals(page), [*texts, added[0]["text"]])
            reopened.update(1, reopened.originals(page), [], [], ["p", "definition", "definition"])
            with ZipFile(BytesIO(reopened.export())) as book:
                rendered = ET.fromstring(book.read("EPUB/" + source))
            paragraph = rendered.find(".//{*}p[@id='entry']")
            self.assertEqual(paragraph.text, "SSID (Service Set Identifier) — network name.")
            self.assertIsNone(paragraph.get("class"))
            self.assertIsNone(paragraph.get("style"))

    def test_preview_and_export_share_the_text_and_illustration_order(self):
        red, blue = BytesIO(), BytesIO()
        Image.new("RGB", (20, 30), "red").save(red, "PNG")
        Image.new("RGB", (20, 30), "blue").save(blue, "PNG")
        section = "section.xhtml"
        body = '''<span id="page-1" epub:type="pagebreak"/>
            <p id="entry">First <em>paragraph</em>.</p>
            <figure><img src="red.png" style="width: 50%" alt="Red"/><figcaption>Red caption</figcaption></figure>
            <h2 id="heading">Heading</h2>
            <figure><img src="blue.png" alt="Blue"/><figcaption>Blue caption</figcaption></figure>
            <span id="page-2" epub:type="pagebreak"/><p>Other page</p>'''
        data = package_book({section: xhtml("Chapter", body, "en")}, [Bookmark("Chapter", 1)],
                            {1: section, 2: section}, {"red.png": red.getvalue(), "blue.png": blue.getvalue()},
                            "Book", "", "en")
        with TemporaryDirectory() as directory:
            work = Path(directory)
            draft = Draft(work / "original.pdf", data, None, work, pdf_pages=2)
            page = draft.pages[1]
            added = [{"text": "first()\nsecond()", "format": "pre"}]
            draft.update(1, ["First edited paragraph.", "Red caption", "New heading", "Blue caption"],
                         [None, None], added, page.formats, [4, 2, 0, 1, 3], [1, 0])
            preview = ET.fromstring(draft.reader_preview(1, 560))
            self.assertNotIn("Other page", "".join(preview.itertext()))
            self.assertEqual(preview.findtext(".//pre/code"), "first()\nsecond()")
            images = preview.findall(".//img")
            self.assertEqual([Path(unquote(urlsplit(el.get("src")).path)).read_bytes() for el in images],
                             [blue.getvalue(), red.getvalue()])
            self.assertEqual(images[1].get("width"), "280")
            with ZipFile(BytesIO(draft.export())) as book:
                body = ET.fromstring(book.read("EPUB/" + section)).find("{*}body")
            self.assertEqual([el.tag.rsplit("}", 1)[-1] for el in body][:6],
                             ["span", "pre", "h2", "p", "figure", "figure"])
            self.assertEqual(body.findtext("{*}h2[@id='heading']"), "New heading")
            self.assertIsNotNone(body.find("{*}p[@id='entry']/{*}em"))
            self.assertEqual([el.findtext("{*}figcaption") for el in body.findall("{*}figure")],
                             ["Blue caption", "Red caption"])

    def test_nested_contents_targets_and_four_upcoming_illustrated_pages(self):
        image = BytesIO()
        Image.new("RGB", (20, 30), "red").save(image, "PNG")
        png = image.getvalue()
        section = "section.xhtml"
        body = "".join(
            f'<span id="page-{number}" epub:type="pagebreak"/><p>Page {number}</p>'
            + ('<p><img src="diagram.png"/></p>' if number != 2 else "")
            + ('<span id="topic"/><h2>Topic</h2>' if number == 4 else "")
            for number in range(1, 8)
        )
        contents = [Bookmark("Chapter", 1, children=[Bookmark("Topic", 4, "topic")])]
        data = package_book({section: xhtml("Chapter", body, "en")}, contents,
                            dict.fromkeys(range(1, 8), section), {"diagram.png": png}, "Book", "", "en")

        def snapshot(_source, _number, path, _options):
            path.write_bytes(png)
            return png

        with TemporaryDirectory() as directory, ThreadPoolExecutor(max_workers=1) as executor, \
                patch("epub_review.snapshot", side_effect=snapshot) as render:
            work = Path(directory)
            draft = Draft(work / "original.pdf", data, None, work, pdf_pages=7)
            page = draft.describe(1)
            self.assertEqual(page["contents"], [
                {"title": "Chapter", "depth": 0, "page": 1, "block": 0, "pageLabel": "1"},
                {"title": "Topic", "depth": 1, "page": 4, "block": 1, "pageLabel": "4"},
            ])
            sections = Draft(work / "original.pdf", data, None, work, pdf_pages=8)
            self.assertEqual(sections.mode, "sections")
            self.assertEqual([entry["pageLabel"] for entry in sections.contents], ["1", "4"])
            self.assertEqual([entry["page"] for entry in sections.contents], [1, 1])
            draft.prefetch_illustrations(1, executor)
            self.assertEqual(list(draft.pending_previews), [3, 4, 5, 6])
            self.assertTrue(all(future.result()[0].is_file() for future in draft.pending_previews.values()))
            self.assertEqual(draft.describe(4)["texts"][1], "Topic")
            draft.prefetch_illustrations(4, executor)
            self.assertEqual(list(draft.pending_previews), [5, 6, 7])
            self.assertFalse((work / "page-3.png").exists())
            draft.pending_previews[7].result()
            self.assertEqual([call.args[1] for call in render.call_args_list], [1, 3, 4, 5, 6, 7])

    def test_removing_text_preserves_anchors_illustrations_and_table_cells(self):
        body = ET.fromstring('''<body xmlns="http://www.w3.org/1999/xhtml">
            <h2 id="heading">Heading with <em id="inline">emphasis</em></h2>After heading
            <ul><li id="item">Delete this item</li><li>Keep this item</li></ul>
            <p>Remove this text <img src="diagram.png"/> and this text</p>
            <table><tr><td>Remove this text</td><td>Keep this cell</td></tr></table>
            </body>''')
        parents = {child: parent for parent in body.iter() for child in parent}
        for path in ("{*}h2", ".//{*}li", "{*}p", ".//{*}td"):
            remove_text_block(body.find(path), parents)

        self.assertIsNone(body.find("{*}h2"))
        self.assertEqual([el.get("id") for el in body.findall("{*}span")], ["heading", "inline", "item"])
        self.assertIn("After heading", "".join(body.itertext()))
        self.assertEqual([el.text for el in body.findall(".//{*}li")], ["Keep this item"])
        self.assertEqual(body.find(".//{*}img").get("src"), "diagram.png")
        self.assertEqual("".join(body.find("{*}p").itertext()), "")
        self.assertEqual([el.text for el in body.findall(".//{*}td")], [None, "Keep this cell"])

    def test_external_spine_keeps_links_shared_assets_and_original_layout(self):
        image = BytesIO()
        Image.new("RGB", (240, 320), "red").save(image, "PNG")
        png = image.getvalue()
        files = {
            "META-INF/container.xml": '<container><rootfiles><rootfile full-path="Book/content.opf"/></rootfiles></container>',
            "Book/content.opf": '''<package xmlns="http://www.idpf.org/2007/opf">
                <metadata><title>Book</title></metadata><manifest>
                <item id="c1" href="Text/first.xhtml" media-type="application/xhtml+xml"/>
                <item id="c2" href="Text/second.xhtml" media-type="application/xhtml+xml"/>
                <item id="old" href="Art/diagram.png" media-type="image/png"/>
                <item id="existing" href="manual-1-2.png" media-type="image/png"/>
                <item id="toc" href="toc.ncx" media-type="application/x-dtbncx+xml"/>
                </manifest><spine toc="toc"><itemref idref="c1"/><itemref idref="c2"/></spine></package>''',
            "Book/toc.ncx": '''<ncx xmlns="http://www.daisy.org/z3986/2005/ncx/"><navMap>
                <navPoint><navLabel><text>First chapter</text></navLabel><content src="Text/first.xhtml"/>
                <navPoint><navLabel><text>Entry</text></navLabel><content src="Text/first.xhtml#entry"/></navPoint>
                </navPoint><navPoint><navLabel><text>Second chapter</text></navLabel>
                <content src="Text/second.xhtml#anchor"/></navPoint></navMap><pageList>
                <pageTarget><navLabel><text>xii</text></navLabel><content src="Text/first.xhtml#start"/></pageTarget>
                </pageList></ncx>''',
            "Book/Text/first.xhtml": '''<html xmlns="http://www.w3.org/1999/xhtml">
                <head><title>First title</title></head><body><span id="start" /><h1>First chapter</h1>
                <div><span role="doc-pagebreak" aria-label="xiv"/><p id="entry">First&nbsp;<em>original</em> text.</p>
                <p><a href="second.xhtml#anchor">Next</a></p></div>
                <figure><img src="../Art/diagram.png" alt="Shared diagram"/>
                <figcaption>Keep this caption</figcaption></figure></body></html>''',
            "Book/Text/second.xhtml": '''<html xmlns="http://www.w3.org/1999/xhtml"><body>
                <h1 id="anchor">Second chapter</h1><p><img src="../Art/diagram.png"/></p></body></html>''',
            "Book/Art/diagram.png": png,
            "Book/manual-1-2.png": png,
        }
        source = BytesIO()
        with ZipFile(source, "w") as archive:
            archive.writestr("mimetype", "application/epub+zip")
            for name, payload in files.items():
                archive.writestr(name, payload)

        def snapshot(_source, _number, path, _options):
            path.write_bytes(png)
            return png

        with TemporaryDirectory() as directory, patch("epub_review.snapshot", side_effect=snapshot) as render:
            work = Path(directory)
            draft = Draft(work / "original.pdf", source.getvalue(), None, work, pdf_pages=3)
            page = draft.describe(1, 3)
            self.assertEqual(page["sections"], ["First chapter", "Second chapter"])
            self.assertEqual(page["contents"], [
                {"title": "First chapter", "depth": 0, "page": 1, "block": -1, "pageLabel": "xii"},
                {"title": "Entry", "depth": 1, "page": 1, "block": 1, "pageLabel": "xiv"},
                {"title": "Second chapter", "depth": 0, "page": 2, "block": 0, "pageLabel": ""},
            ])
            self.assertEqual(page["pdfPage"], 3)
            self.assertEqual(page["nextIllustrated"], 2)
            self.assertEqual(page["texts"][1], "First\N{NO-BREAK SPACE}original text.")
            self.assertEqual(page["formats"], ["h1", "p", "p", "caption"])
            self.assertTrue(Path(page["figures"][0]["thumbnail"]).exists())
            self.assertIsNone(page["figures"][0]["original"])
            with ThreadPoolExecutor(max_workers=1) as executor:
                draft.prefetch_previews([2], executor)
                other = draft.describe(2, 2)
            thumbnail = Path(page["figures"][0]["thumbnail"])
            self.assertTrue(thumbnail.exists())
            self.assertEqual(draft.describe(1, 3)["figures"][0]["thumbnail"], str(thumbnail))
            self.assertEqual([call.args[1] for call in render.call_args_list], [3, 2])
            with patch("epub_review.REVIEW_CACHE_PAGES", 2):
                draft.describe(1, 1)
            self.assertFalse(Path(other["preview"]).exists())
            self.assertEqual(draft.dimensions[2], (240, 320))
            self.assertEqual(draft.describe(1, 3)["preview"], page["preview"])
            area = [.1, .2, .8, .9]
            hocr = ET.fromstring('''<div><p class="ocr_par">
                <span class="ocr_line"><span class="ocrx_word">First</span></span>
                <span class="ocr_line"><span class="ocrx_word">paragraph</span></span>
                </p><p class="ocr_par"><span class="ocr_line"><span class="ocrx_word">Next</span></span></p></div>''')
            with patch("epub_review.find_engine", return_value=["tesseract", "--psm", "3"]) as engine, \
                    patch("epub_review.run_ocr", return_value=hocr) as ocr:
                self.assertEqual(draft.recognize_selection(1, area, "", work, None), "First paragraph\n\nNext")
                self.assertEqual(ocr.call_args.args, (["tesseract", "--psm", "6"], png))
                self.assertEqual(engine.call_args.args[1], "en")
                self.assertEqual(render.call_args.args[1], 3)
                for kind in ("ol", "ul", "pre"):
                    self.assertEqual(draft.recognize_selection(1, area, "", work, None, kind),
                                     "First\nparagraph\n\nNext")
            texts = page["texts"]
            texts[1] = "First\N{NO-BREAK SPACE}corrected text."
            draft.update(1, texts, [{"remove": True}], [])
            self.assertEqual(draft.describe(2, 1)["previousIllustrated"], 0)
            texts[1] += "\n    preserves < > &"
            texts[2] += "\nAdditional item"
            added = [{"text": "Added heading", "format": "h3"},
                     {"text": "Added first item\nAdded second item", "format": "ol"},
                     {"text": "if ready:\n    run()", "format": "pre"}]
            draft.update(1, texts, [{"remove": True}, {"box": area, "pdfPage": 3, "after": 1}],
                         added, ["h2", "pre", "ul", "caption"])
            self.assertEqual(draft.describe(2, 1)["previousIllustrated"], 1)
            self.assertTrue(Path(draft.describe(1, 2)["figures"][1]["cropThumbnail"]).exists())
            self.assertEqual(draft.describe(1)["pdfPage"], 2)
            self.assertEqual(draft.describe(1)["addedBlocks"], added)
            result = draft.export()
            self.assertEqual(render.call_args.args[1], 3)
            reopened = Draft(work / "original.pdf", result, None, work, pdf_pages=3)
            self.assertEqual(reopened.describe(1, 3)["figures"][0]["original"], tuple(area))

        with ZipFile(BytesIO(result)) as archive:
            section = ET.fromstring(archive.read("Book/Text/first.xhtml"))
            body = section.find("{*}body")
            block = body.find("{*}div")
            self.assertEqual(body.findtext("{*}h2"), "First chapter")
            self.assertEqual(body.findtext("{*}h3"), "Added heading")
            self.assertEqual([el.text for el in body.findall("{*}ol/{*}li")], ["Added first item", "Added second item"])
            self.assertEqual(body.findtext("{*}pre/{*}code"), "if ready:\n    run()")
            self.assertEqual([el.tag.rsplit("}", 1)[-1] for el in body][-3:], ["h3", "ol", "pre"])
            self.assertEqual([element.tag.rsplit("}", 1)[-1] for element in block], ["span", "pre", "figure", "ul"])
            code = block.find("{*}pre/{*}code")
            self.assertEqual(code.find("{*}em").text, "corrected")
            self.assertIn("\n    preserves < > &", "".join(code.itertext()))
            self.assertEqual(block.findtext("{*}ul/{*}li[2]"), "Additional item")
            self.assertEqual(block.find(".//{*}a").get("href"), "second.xhtml#anchor")
            self.assertEqual(block.find(".//{*}img").get("src"), "../manual-1-2-2.png")
            self.assertEqual(body.find("{*}figure/{*}figcaption").text, "Keep this caption")
            self.assertIsNone(body.find("{*}figure/{*}img"))
            self.assertEqual(archive.read("Book/Text/second.xhtml"), files["Book/Text/second.xhtml"].encode())
            self.assertEqual(archive.read("Book/Art/diagram.png"), png)
            self.assertEqual(archive.read("Book/manual-1-2-2.png"), png)
            package = ET.fromstring(archive.read("Book/content.opf"))
            self.assertEqual([ref.get("idref") for ref in package.findall("./{*}spine/{*}itemref")], ["c1", "c2"])
            self.assertIsNotNone(package.find(".//{*}item[@href='manual-1-2-2.png']"))

    def test_formatting_a_list_item_keeps_following_item_numbers(self):
        body = ET.fromstring('''<body xmlns="http://www.w3.org/1999/xhtml">
            <ol start="4" id="list"><li>First</li><li id="change" value="8">Heading</li><li>Third</li></ol>
            <p id="one">Item one</p><p id="two">Item two</p></body>''')
        format_block(body, body.find(".//{*}li[@id='change']"), "h2", set())
        self.assertEqual(body.find("{*}h2").get("id"), "change")
        self.assertEqual([el.get("start") for el in body.findall("{*}ol")], ["4", "9"])
        created = set()
        for identifier in ("one", "two"):
            format_block(body, body.find(f"{{*}}p[@id='{identifier}']"), "ul", created)
        self.assertEqual([el.text for el in body.findall("{*}ul/{*}li")], ["Item one", "Item two"])
