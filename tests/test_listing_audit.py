from unittest import TestCase
from unittest.mock import patch
from xml.etree import ElementTree as ET

from PIL import Image

from poppler_epub import Row, compose_listings, stabilize_listing_number


class ListingAuditTests(TestCase):
    def test_caption_number_requires_an_independent_match(self):
        part = ET.Element("text")
        part.text = "Листинг 7.19. Изменения"
        row = Row(210, [part], {})
        label = "Листинг 7.49. Изменения"
        band = (50, 200, 400, 220)
        self.assertEqual(stabilize_listing_number(label, "7.19", [row], band), part.text)
        self.assertEqual(stabilize_listing_number(label, "7.21", [row], band), label)

    def test_shaded_assignment_is_text_when_read_successfully(self):
        page = ET.Element("page", {"width": "800", "height": "1000"})
        banner = (70, 200, 730, 222)
        asset = (70, 200, 730, 247)
        picture = Image.new("L", (800, 1000), 255)
        label = "Листинг 9.2. Файл settings.py"
        assignment = "LANGUAGE_CODE = 'ru-ru'"
        with patch("poppler_epub.listing_label", return_value=label), patch(
                "poppler_epub.read_shaded_assignments", return_value=[assignment]):
            _, blocks, regions = compose_listings(None, 1, page, picture, [], [banner, asset], [], None, [])
        self.assertIn(asset, regions)
        self.assertEqual(len(blocks), 2)
        self.assertIn("LANGUAGE_CODE", blocks[1][1])
