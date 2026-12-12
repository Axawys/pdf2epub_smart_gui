"""Convert text PDFs to reflowable EPUB with Poppler and the Python standard library."""

import ast
from collections import Counter, defaultdict, deque
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from dataclasses import dataclass, field
from datetime import datetime, timezone
from difflib import SequenceMatcher
from html import escape
from io import BytesIO
from pathlib import Path
import re
import shutil
import subprocess
import sys
from statistics import median
from tempfile import TemporaryDirectory, TemporaryFile
from uuid import uuid4
from xml.etree import ElementTree as ET
from zipfile import ZIP_DEFLATED, ZIP_STORED, ZipFile

from epub_toc import CONTENTS, LEADER, STYLE as CONTENTS_STYLE, normalized, page_label
from poppler_images import NativeImages, compact_images
from scan_layout import (CAPTION, LISTING, PDF_CROP_ATTRIBUTE, area, captioned_picture_boxes, contains,
                         listing_bands, normalized_box, overlap, stored_crop)
from scan_ocr import (CYRILLIC, SECTION_TITLE, bbox, find_engine, listing_ocr, lookalike_key, recognize_crop,
                      recover_pages, word_confidence, words_in)


DEFINITION_STYLE = "border: .24em double currentColor; margin: .85em 0; padding: .6em .8em; break-inside: avoid"


CSS = """
body {margin: 4% 5%; line-height: 1.36;}
h1, h2, h3 {line-height: 1.2; break-after: avoid;}
p {margin: .6em 0;}
pre {font-size: .88em; white-space: pre-wrap; overflow-wrap: break-word;}
.listing-title {break-after: avoid;}
code {font-family: monospace;}
figure {margin: .85em 0; text-align: center; break-inside: avoid;}
img {max-width: 100%; height: auto;}
""" + f".definition {{{DEFINITION_STYLE};}}" + """
.definition p:first-child {margin-top: 0;}
.definition p:last-child {margin-bottom: 0;}
.cover img, .title-page img {max-height: 94vh;}
.centered-text {text-align: center; margin: 1.2em auto;}
.line {overflow-wrap: break-word;}
.scan-list {list-style-type: disc; padding-inline-start: 1.5em; margin: .6em 0;}
.scan-list li {margin: .35em 0;}
""" + CONTENTS_STYLE


CODE_LINE = re.compile(
    r"^(?:from\s+|import\s+|(?:def|class|return|if|else|elif|for|while|with|try|except)\b"
    r"|[\w.]+\s*(?:=|\(|:)|[\]\[{}()#@]|</?[a-zA-Z]|\{%|\{\{)"
)
HTML_LINE = re.compile(r"^(?:<![^\s<>]+\s+html\s*>|</?[\w-]+(?:\s[^<>]*)?/?>)", re.IGNORECASE)
HTML_TAG = re.compile(r"<(/?)([\w-]+)([^<>]*)>")
HTML_ALIASES = {"hl": "h1", "hЗ": "h3", "htrnl": "html", "р": "p"}
LISTING_REFERENCE = re.compile(r"\b(?:листинг(?:е|а|у|ом)?|listing)\s+(\d+(?:\s*[.,]\s*\d+)*)", re.IGNORECASE)
UNCLEAR_HTML_EXTENSION = re.compile(r"\.htm[i1|]\b", re.IGNORECASE)
LISTING_NUMBER = re.compile(r"\d+(?:\s*[.,]\s*\d+)+")
LISTING_DEBRIS = re.compile(r"[\W\d]{1,6}|[jIl]")
SPLIT_PYTHON_ASSIGNMENT = re.compile(r"^[A-Z_]{2,}\s+[A-Z][\w ]*\s*=")
LATIN = re.compile(r"[A-Za-z]")
PROSE_COMPONENT = re.compile(r"[A-Za-zА-Яа-яЁё�]+(?:[';][A-Za-zА-Яа-яЁё�]+)*")
SPLIT_CAPTION_ZERO = re.compile(r"(\d+(?:[.,]\d+)+)\s+[ОO]\.(?=\s|<|$)")
UPPER_WORD = re.compile(r"\b[A-ZА-ЯЁ]{3,8}\b")
TECH_ABBREVIATIONS = frozenset({"HTML", "CSS", "HTTP", "HTTPS", "SQL", "URL", "URI", "XML", "UTF", "ASCII"})
LATIN_IDENTIFIER = re.compile(r"\b[A-Za-z][A-Za-z0-9]{7,}\b")
AMBIGUOUS_IDENTIFIER = str.maketrans("Il1", "\0\0\0")


def coordinate(element, name):
    return float(element.attrib[name])


def damaged_word(word):
    for component in PROSE_COMPONENT.findall(word):
        if "�" in component and re.search(r"[A-Za-zА-Яа-яЁё]", component):
            return True
        if len(CYRILLIC.findall(component)) < 2:
            continue
        if "'" in component or ";" in component or 0 < len(LATIN.findall(component)) <= 2:
            return True
    return False


def repair_compound(before, after):
    """Keep the known abbreviation and reread the damaged Russian half."""
    original = re.fullmatch(r"([A-Z]+)-([а-яё�]{3,})([^\w�]*)", before)
    observed = re.fullmatch(r"([A-ZА-ЯЁ]+)[-‐‑]+([а-яё]{3,})([^\w�]*)", after)
    if not original or not observed or original[1] not in TECH_ABBREVIATIONS or "�" not in original[2]:
        return ""
    if (SequenceMatcher(None, lookalike_key(original[1]), lookalike_key(observed[1])).ratio() < 0.70
            or SequenceMatcher(None, lookalike_key(original[2]), lookalike_key(observed[2])).ratio() < 0.82):
        return ""
    return original[1] + "-" + observed[2] + original[3]


def repair_words(original, recognized):
    """Replace corrupted words confirmed by aligned, confident OCR."""
    if not recognized:
        return original
    tokens = list(re.finditer(r"\S+", original))
    raw = [match[0] for match in tokens]
    corrected = [value for value, _ in recognized]

    original_keys = list(map(lookalike_key, raw))
    recognized_keys = list(map(lookalike_key, corrected))
    alignment = SequenceMatcher(None, original_keys, recognized_keys, autojunk=False)
    if len(raw) != 1 and sum(match.size for match in alignment.get_matching_blocks()) < len(raw) * 0.60:
        return original
    replacements = []
    for operation, first, stop, other, end in alignment.get_opcodes():
        if operation not in ("equal", "replace") or stop - first != end - other:
            continue
        for i, j in zip(range(first, stop), range(other, end)):
            before, after = raw[i], corrected[j]
            if len(raw) >= 5 and recognized[j][1] >= 20 and (compound := repair_compound(before, after)):
                replacements.append((tokens[i].start(), tokens[i].end(), compound))
                continue
            old_key, new_key = original_keys[i], recognized_keys[j]
            mixed_acronym = before.isupper() and CYRILLIC.search(before) and LATIN.search(before)
            short_word = (stop - first == 1 and re.fullmatch(r"�[а-яё]|[а-яё]�", before)
                          and re.fullmatch(r"[а-яё]", after) and recognized[j][1] >= 94
                          and 0 < i < len(raw) - 1 and 0 < j < len(corrected) - 1
                          and original_keys[i - 1] == recognized_keys[j - 1]
                          and original_keys[i + 1] == recognized_keys[j + 1])
            if (recognized[j][1] >= 68 and damaged_word(before) and not damaged_word(after) and "�" not in after
                    and (not mixed_acronym or (after.isascii() and after.isupper() and old_key == new_key))
                    and (short_word or SequenceMatcher(None, old_key, new_key).ratio() >= 0.56)):
                if before.endswith("\u00ad") and after.endswith("-"):
                    after = after[:-1] + "\u00ad"
                replacements.append((tokens[i].start(), tokens[i].end(), after))
    for start, stop, value in reversed(replacements):
        original = original[:start] + value + original[stop:]
    return original


def text(element):
    value = "".join(element.itertext()).replace("\uf072", "▪").replace("\u00a0", " ")

    def abbreviation(match):
        word = match[0]
        if LATIN.search(word) and CYRILLIC.search(word):
            candidate = lookalike_key(word).upper()
            if candidate in TECH_ABBREVIATIONS:
                return candidate
        return word

    return UPPER_WORD.sub(abbreviation, value)


@dataclass
class Row:
    top: float
    parts: list
    fonts: dict

    @property
    def left(self):
        return coordinate(self.parts[0], "left")

    @property
    def right(self):
        return max(coordinate(el, "left") + coordinate(el, "width") for el in self.parts)

    @property
    def plain(self):
        return " ".join(text(el).strip() for el in self.parts)

    def font(self, element):
        return self.fonts[element.get("font")]

    @property
    def size(self):
        return max(self.font(el)[0] for el in self.parts)

    @property
    def monospace(self):
        count = sum(len(text(el)) for el in self.parts if self.is_code(el))
        return count >= max(1, len(self.plain) / 2)

    def is_code(self, element):
        return any(name in self.font(element)[1] for name in ("Courier", "Mono", "Consolas"))

    def gap(self, first, second):
        return coordinate(second, "left") - coordinate(first, "left") - coordinate(first, "width")

    @property
    def spaced(self):
        return any(self.gap(first, second) > 17 for first, second in zip(self.parts, self.parts[1:]))

    def markup(self):
        result = []
        previous = None
        for el in self.parts:
            raw = text(el)
            value = escape(raw.strip())
            family = self.font(el)[1]
            if self.is_code(el):
                value = f"<code>{value}</code>"
            else:
                if "Bold" in family or el.find("b") is not None:
                    value = f"<strong>{value}</strong>"
                if "Italic" in family or el.find("i") is not None:
                    value = f"<em>{value}</em>"
            if previous is not None:
                gap = self.gap(previous, el)
                if gap > 17:
                    result.append("&#8195;")
                elif gap > 1.3 or text(previous)[-1:].isspace() or raw[:1].isspace():
                    result.append(" ")
            result.append(value)
            previous = el
        markup = "".join(result)
        if CAPTION.match(self.plain):
            markup = SPLIT_CAPTION_ZERO.sub(r"\g<1>0.", markup, count=1)
            markup = re.sub(r"\b(рис(?:унок)?|fig(?:ure)?)_(?=\s|<|\d)", r"\1.", markup, count=1,
                            flags=re.IGNORECASE)
            markup = re.sub(r"\b(главная\s+)станица(?=\s+сайта\b)", r"\1страница", markup,
                            flags=re.IGNORECASE)
        return markup

    def code(self, left):
        width = max(1, self.size * 0.6)
        line = " " * max(0, round((self.left - left) / width))
        previous = None
        for el in self.parts:
            value = text(el)
            if previous is not None:
                gap = self.gap(previous, el)
                minimum = int(gap > 1.8 or text(previous)[-1:].isspace() or value[:1].isspace())
                line += " " * max(minimum, round(gap / width))
            line += value.strip()
            previous = el
        return line


def rows_from_page(page, fonts):
    positioned = []
    seen = set()
    for el in page.findall("text"):
        value = text(el).strip()
        top = coordinate(el, "top") + coordinate(el, "height") * 0.78
        key = (round(top, 1), el.get("left"), value)
        if value and key not in seen:
            positioned.append((top, el))
            seen.add(key)
    grouped = []
    for top, el in sorted(positioned, key=lambda item: item[0]):
        if not grouped or top - grouped[-1].top > 2.6:
            grouped.append(Row(top, [], fonts))
        grouped[-1].parts.append(el)
    for row in grouped:
        row.parts.sort(key=lambda el: coordinate(el, "left"))
    return grouped


def header_key(row, page):
    height = coordinate(page, "height")
    if (row.top < height * 0.16 or row.top > height * 0.88) and not CODE_LINE.match(row.plain):
        label = re.sub(r"^\d+\s*|\s*\d+$", "", row.plain)
        return round(row.top / 4), normalized(label)
    return None


@dataclass
class Bookmark:
    label: str
    page: int
    fragment: str = ""
    children: list = field(default_factory=list)


def clean_bookmark_label(label):
    return re.sub(r"\s*(?:[.․·…]\s*){4,}[<>]*\s*$", "", label).strip()


def read_outline(element, last_page, prefix="b"):
    bookmarks = []
    if element is None:
        return bookmarks
    for child in element:
        if child.tag == "item":
            target = child.get("page", "")
            page = int(target) if target.isdecimal() else 0
            label = clean_bookmark_label(text(child))
            if 1 <= page <= last_page and label:
                bookmarks.append(Bookmark(label, page, f"{prefix}-{len(bookmarks) + 1}"))
        elif child.tag == "outline" and bookmarks:
            bookmarks[-1].children.extend(read_outline(child, last_page, bookmarks[-1].fragment))
    return bookmarks


def bookmark_entries(bookmarks, level=0):
    for entry in bookmarks:
        yield entry, level
        yield from bookmark_entries(entry.children, level + 1)


def repair_outline_identifiers(entries, pages):
    for entry, _ in entries:
        identifiers = LATIN_IDENTIFIER.findall(entry.label)
        if not identifiers:
            continue
        known = Counter(word for row in pages[entry.page - 1] for word in LATIN_IDENTIFIER.findall(row.plain))
        for word in identifiers:
            if known[word] or not (LATIN.search(word) and sum(char.isupper() for char in word) >= 3):
                continue
            key = word.translate(AMBIGUOUS_IDENTIFIER)
            matches = [candidate for candidate in known if candidate.translate(AMBIGUOUS_IDENTIFIER) == key]
            if len(matches) == 1 and known[matches[0]] >= 2:
                entry.label = re.sub(fr"\b{re.escape(word)}\b", matches[0], entry.label)


def contents_key(label):
    if match := re.match(r"^(глава|часть|chapter|part)\s+([0-9ivxlcdm]+)\b", label, re.IGNORECASE):
        name, number = match.groups()
        return name.casefold(), number.casefold().replace("i", "1")
    if match := re.match(r"^(\d+(?:\s*[.:,]\s*\d+)+)\s*[.:,]?(?:\s|$)", label):
        return tuple(re.findall(r"\d+", match[1]))
    label = re.split(r"[.․·…]{3,}", label, maxsplit=1)[0]
    return (normalized(re.sub(r"\s+\d{1,4}\s*$", "", label)),)


def scanned_contents(scanned, bookmarks):
    if len(bookmarks) < 8:
        return None
    for start, page in sorted(scanned.items()):
        if not page.has_leaders:
            continue
        labels = [value for _, kind, value in page.blocks if kind in {"heading", "text"}][:3]
        heading = next((label for label in labels if normalized(label) in CONTENTS), None)
        if heading is None:
            continue
        end = min((entry.page for entry, _ in bookmarks if entry.page > start), default=start)
        if end <= start or not all(n in scanned and scanned[n].has_leaders for n in range(start, end)):
            continue
        targets = defaultdict(set)
        for entry, _ in bookmarks:
            if entry.page >= end:
                targets[contents_key(entry.label)].add(entry.page)
        votes = Counter()
        for number in range(start, end):
            for label, printed_page in scanned[number].contents_rows:
                matches = targets[contents_key(label)]
                if len(matches) == 1:
                    target = next(iter(matches))
                    if 0 < printed_page and abs(target - printed_page) <= 64:
                        votes[target - printed_page] += 1
        offset = None
        if votes:
            value, count = votes.most_common(1)[0]
            if count >= 3 and count >= votes.total() * 0.75:
                offset = value
        return start, end, heading, offset
    return None


def render_printed_contents(heading, entries, location, offset):
    parts = [f"<h1>{escape(heading)}</h1>"]
    first_level = min((level for _, level in entries), default=0)
    for entry, level in entries:
        fragment = entry.fragment or f"page-{entry.page}"
        href = f"{location[entry.page]}#{fragment}"
        display = f'<span class="toc-page">{entry.page - offset}</span>' if offset is not None else ''
        level = min(2, level - first_level)
        parts.append(f'<p class="toc-entry toc-level-{level}"><span class="toc-title">'
                     f'<a href="{href}">{escape(entry.label)}</a></span> {display}</p>')
    return "\n".join(parts)


def element_box(el):
    left, top = coordinate(el, "left"), coordinate(el, "top")
    return left, top, left + coordinate(el, "width"), top + coordinate(el, "height")


def repair_prose_rows(rows, page, picture, engine):
    from PIL import Image

    width, height = coordinate(page, "width"), coordinate(page, "height")
    gray = picture.convert("L")
    sx, sy = gray.width / width, gray.height / height
    strips = defaultdict(list)
    for i, row in enumerate(rows):
        if row.monospace or CODE_LINE.match(row.plain) or CAPTION.match(row.plain) or LISTING.match(row.plain):
            continue
        for el in row.parts:
            value = text(el)
            inline_code = row.is_code(el)
            if (inline_code and "�" not in value) or not any(damaged_word(word) for word in value.split()):
                continue
            left, top, right, bottom = element_box(el)
            if bottom - top > height * 0.08:
                continue
            short = len(value.split()) == 1
            margin = 6 if short else 2
            context_top = top - 1 if short else top
            context_left, context_right = left, right
            if short and i and 0 < row.top - rows[i - 1].top <= 27:
                previous = rows[i - 1]
                context_top = min(element_box(part)[1] for part in previous.parts) - 1
                context_left, context_right = min(left, previous.left), max(right, previous.right)
            x0, y0 = max(0, round((context_left - margin) * sx)), max(0, round(context_top * sy))
            x1 = min(gray.width, round((context_right + margin) * sx))
            y1 = min(gray.height, round((bottom + int(short)) * sy))
            if x1 - x0 < 5 or y1 - y0 < 5:
                continue
            crop = gray.crop((x0, y0, x1, y1))
            magnification = 2 if gray.width < 1200 else 1
            crop = crop.resize((crop.width * magnification, crop.height * magnification))
            target = (((left - 2) * sx - x0) * magnification, (top * sy - y0) * magnification,
                      ((right + 2) * sx - x0) * magnification, (bottom * sy - y0) * magnification)
            strips["eng" if inline_code else None].append((el, crop, target))

    changed = {}
    batches = ((language, strips[first:first + 24]) for language, strips in strips.items()
               for first in range(0, len(strips), 24))
    for language, batch in batches:
        canvas = Image.new("L", (max(crop.width for _, crop, _ in batch) + 32,
                                 sum(crop.height + 24 for _, crop, _ in batch) + 24), 255)
        regions = []
        y = 24
        for el, crop, (left, top, right, bottom) in batch:
            canvas.paste(crop, (16, y))
            regions.append((el, (left + 16, top + y, right + 16, bottom + y)))
            y += crop.height + 24
        result = recognize_crop(canvas, engine, 6, language) if language else recognize_crop(canvas, engine, 6)
        if result is None:
            continue
        recognized = defaultdict(list)
        for word in words_in(result):
            if not (box := bbox(word)):
                continue
            x, y = (box[0] + box[2]) / 2, (box[1] + box[3]) / 2
            for el, (left, top, right, bottom) in regions:
                if left <= x <= right and top <= y <= bottom:
                    recognized[el].append(("".join(word.itertext()).strip(), word_confidence(word)))
                    break
        for el, words in recognized.items():
            original = text(el)
            repaired = repair_words(original, words)
            if repaired == original:
                continue
            copy = deepcopy(el)
            leaf = copy
            while len(leaf) == 1 and not (leaf.text or leaf[0].tail):
                leaf = leaf[0]
            if not len(leaf):
                leaf.text = repaired
                changed[el] = copy
    return [Row(row.top, [changed.get(el, el) for el in row.parts], row.fonts) for row in rows] if changed else rows


def image_groups(page, excluded):
    groups = []
    page_area = coordinate(page, "width") * coordinate(page, "height")
    for el in sorted(page.findall("image"), key=lambda el: coordinate(el, "top")):
        if excluded:
            box = element_box(el)
            if area(box) > page_area * 0.80 or any(contains(region, box) for region in excluded):
                continue
        if groups:
            previous = groups[-1][-1]
            adjacent = abs(coordinate(previous, "top") + coordinate(previous, "height") - coordinate(el, "top")) < 1
            equal_width = abs(coordinate(previous, "width") - coordinate(el, "width")) < 1
            same_left = abs(coordinate(previous, "left") - coordinate(el, "left")) < 1
            if adjacent and equal_width and same_left:
                groups[-1].append(el)
                continue
        groups.append([el])
    return groups


def snapshot(source, page, output, options):
    subprocess.run(["pdftoppm", "-f", str(page), "-l", str(page), "-singlefile",
                    *options, str(source), str(output.with_suffix(""))], check=True)
    return output.read_bytes()


def page_picture(source, index, work, native):
    picture = native.render_picture(index) if native else None
    if picture is not None:
        return picture
    try:
        from PIL import Image

        data = snapshot(source, index, work / "figures.png", ["-cropbox", "-r", "144", "-png"])
    except (ImportError, OSError, subprocess.CalledProcessError):
        return None
    with Image.open(BytesIO(data)) as original:
        return original.convert("RGB")


def has_cover(source, pages, rows, native):
    if len(pages) < 2:
        return False
    images = native.files.get(1) if native else pages[0].findall("image")
    if not images:
        return False
    if not rows[0]:
        return True
    # Full-page scans can include a hidden OCR transcription of the cover lettering.
    if not native or sum(len(row.plain) for row in rows[0]) >= 160 or not native.has_full_page_image(1):
        return False
    try:
        visible = subprocess.run(["pdftohtml", "-q", "-xml", "-i", "-f", "1", "-l", "1", "-stdout", str(source)],
                                 capture_output=True, check=True)
        page = ET.fromstring(visible.stdout).find("page")
    except (OSError, subprocess.CalledProcessError, ET.ParseError):
        return False
    return page is not None and not any(text(item).strip() for item in page.findall("text"))


def has_fragmented_title(page, rows, image_boxes):
    """Detect sparse front matter with title letters split across text and images."""
    width, height = coordinate(page, "width"), coordinate(page, "height")
    if len(image_boxes) < 3 or sum(len(row.plain) for row in rows) > 180:
        return False
    large_text = [(top, top + coordinate(item, "height"))
                  for row in rows for item in row.parts if row.font(item)[0] >= height * 0.065
                  and height * 0.12 <= (top := coordinate(item, "top")) <= height * 0.70]
    if not large_text or not any(overlap((0, 0, width, height), box) >= width * height * 0.80 for box in image_boxes):
        return False

    fragments = 0
    for left, top, right, bottom in image_boxes:
        if not (width * 0.07 <= right - left <= width * 0.45
                and height * 0.05 <= bottom - top <= height * 0.25):
            continue
        if any(min(bottom, text_bottom) - max(top, text_top) >= (bottom - top) * 0.5
               for text_top, text_bottom in large_text):
            fragments += 1
    return fragments >= 2


def page_images(source, index, page, work, assets, excluded=(), crops=None):
    result = []
    page_width = coordinate(page, "width")
    for number, group in enumerate(image_groups(page, excluded), 1):
        first = group[0]
        width = coordinate(first, "width")
        top = coordinate(first, "top")
        asset = f"image-{index}-{number}.png"
        if len(group) == 1:
            path = (work / first.get("src")).resolve()
            if not path.is_relative_to(work):
                raise ValueError("Изображение находится за пределами временного каталога Poppler")
            asset = str(Path(asset).with_suffix(path.suffix.lower()))
            assets[asset] = path.read_bytes()
        else:
            height = coordinate(group[-1], "top") + coordinate(group[-1], "height") - top
            args = ["-png", "-r", "144", "-x", str(max(0, round(coordinate(first, "left") * 2))),
                    "-y", str(max(0, round(top * 2))), "-W", str(max(1, round(width * 2))),
                    "-H", str(max(1, round(height * 2)))]
            assets[asset] = snapshot(source, index, work / asset, args)
        if crops is not None:
            left, y0, right, y1 = element_box(first)
            if len(group) > 1:
                y1 = element_box(group[-1])[3]
            crops[asset] = (index, normalized_box((left, y0, right, y1), page_width, coordinate(page, "height")), False)
        percent = min(100, max(10, round(width / page_width * 130)))
        result.append((top, f'<figure><img src="{asset}" alt="" style="width: {percent}%"/></figure>'))
    return result


def compose_captioned_figures(source, index, page, rows, work, assets, native, picture=None, crops=None):
    captions = []
    caption_noise = set()
    for row in rows:
        if CAPTION.match(row.plain):
            captions.append(row)
            continue
        for offset, (previous, part) in enumerate(zip(row.parts, row.parts[1:]), 1):
            prefix = row.parts[:offset]
            punctuation = not any(re.search(r"\w", text(el)) for el in prefix)
            if (punctuation or row.gap(previous, part) >= 12) and CAPTION.match(text(part).strip()):
                captions.append(Row(row.top, row.parts[offset:], row.fonts))
                if punctuation:
                    caption_noise.update(prefix)
                break
    if not captions:
        return rows, [], []

    if picture is None:
        picture = page_picture(source, index, work, native)
    if picture is None:
        return rows, [], []
    width, height = coordinate(page, "width"), coordinate(page, "height")
    sx, sy = picture.width / width, picture.height / height

    def row_bounds(row):
        boxes = [element_box(el) for el in row.parts]
        return (round(row.left * sx), round(min(box[1] for box in boxes) * sy),
                round(row.right * sx), round(max(box[3] for box in boxes) * sy))

    bounds = [row_bounds(row) for row in captions]
    grouped = set()
    for row, bound in zip(captions, bounds):
        if not re.search(r"\([аa]\b", row.plain, re.IGNORECASE):
            continue
        nearby = " ".join(r.plain for r in rows if row.top < r.top <= row.top + row.size * 1.65)
        if re.search(r"\([бb]\b", row.plain + " " + nearby, re.IGNORECASE):
            grouped.add(bound)
    prose = [row_bounds(row) for row in rows
             if row.right - row.left >= width * 0.60 and len(row.plain.split()) >= 7]
    regions = []
    images = []
    for number, box in enumerate(captioned_picture_boxes(picture, bounds, prose, grouped), 1):
        left, top, right, bottom = box
        regions.append((left / sx, top / sy, right / sx, bottom / sy))
        name = f"figure-{index}-{number}.jpg"
        data = BytesIO()
        picture.crop(box).save(data, "JPEG", quality=88, optimize=True)
        assets[name] = data.getvalue()
        if crops is not None:
            crops[name] = (index, normalized_box(box, *picture.size), True)
        percent = min(100, max(10, round((right - left) / picture.width * 130)))
        images.append((top / sy, f'<figure><img src="{name}" alt="" style="width: {percent}%"/></figure>'))

    if not regions:
        return rows, images, regions
    retained = []
    caption_starts = {row.parts[0] for row in captions}
    for row in rows:
        parts = [el for el in row.parts
                 if el in caption_starts or (el not in caption_noise and not any(
                     figure_text_overlaps(region, element_box(el), text(el)) for region in regions))]
        if parts:
            retained.append(Row(row.top, parts, row.fonts))
    return retained, images, regions


def figure_text_overlaps(region, box, label):
    if contains(region, box):
        return True
    if sum(char.isalnum() for char in label) > 4:
        return False
    # Drawing strokes may appear as sparse text with a box taller than the drawing itself.
    left, top, right, bottom = region
    x0, y0, x1, y1 = box
    if not (x0 < x1 and y0 < y1):
        return False
    inside_width = min(right + 2, x1) - max(left - 2, x0)
    inside_height = min(bottom + 2, y1) - max(top - 2, y0)
    return inside_width >= (x1 - x0) * 0.80 and inside_height >= (y1 - y0) * 0.50


def is_listing_strip(box, width, height):
    span, depth = box[2] - box[0], box[3] - box[1]
    return span >= width * 0.22 and height * 0.009 <= depth <= height * 0.055 and span >= depth * 6


def clean_html_line(line, filename=""):
    line = re.sub(r"^([ ]*)<!(?:DOCTYPE|ООСТУРЕ|DOСTYPЕ)\s+(?:html|htrnl)>", r"\1<!DOCTYPE html>", line)
    if filename and (expected := re.fullmatch(r"(\w+)_(\d+)\.html?", filename, re.IGNORECASE)):
        title = re.fullmatch(r"(\s*<title>)(\w+)[_ ]+([\dlI]+)(</title>\s*)", line)
        if title and title[2] == expected[1] and title[3].translate(str.maketrans("lI", "11")) == expected[2]:
            line = f"{title[1]}{expected[1]}_{expected[2]}{title[4]}"

    def repair_tag(match):
        closing, name, attributes = match.groups()
        name = HTML_ALIASES.get(name, name)
        attributes = re.sub(r"(?<=\s)сlаss(?=\s*=)", "class", attributes)
        if name == "meta" and re.search(r'\bname\s*=\s*"viewport"', attributes):
            attributes = re.sub(r"\binitial-scale\s*=\s*[lI](?=[\s,\"])", "initial-scale=1", attributes)
        if name == "link":
            attributes = re.sub(r'(\brel\s*=\s*"stylesheet)\."', r'\1"', attributes)
        return f"<{closing}{name}{attributes}>"

    return HTML_TAG.sub(repair_tag, line)


def listing_label(gray, box, sx, sy, engine):
    left, top, right, bottom = box
    wrapped = (bottom - top) * sy > gray.height * 0.038
    inset = (bottom - top) * (0.055 if wrapped else 0.12)
    bounds = (max(0, round((left - 0.5) * sx)), max(0, round((top + inset) * sy)),
              min(round(gray.width * 0.865), round(right * sx)),
              min(gray.height, round((bottom - inset) * sy)))
    if bounds[2] - bounds[0] < 5 or bounds[3] - bounds[1] < 5:
        return ""
    lines = listing_ocr(gray.crop(bounds), engine, 6 if wrapped else 7)
    if not lines or len(lines) > (2 if wrapped else 1):
        return ""
    head = " ".join(word for _, word in lines[0])
    head = re.sub(r"^\W*(?:\S\s+)?(?=(?:Листинг|Listing)\s)", "", head, flags=re.IGNORECASE)
    if not LISTING.match(head):
        return ""
    head = head.strip(" |‚'\"_{}[]—-")
    if len(lines) == 1:
        return head
    return head + " " + " ".join(word for _, word in lines[1])


def listing_label_score(label, reference):
    if not (match := LISTING.match(label)):
        return (0, 0, 0)
    number_agrees = reference and re.findall(r"\d+", match[0]) == re.findall(r"\d+", reference)
    return (1, bool(number_agrees), not UNCLEAR_HTML_EXTENSION.search(label))


def stabilize_listing_number(label, reference, rows, box):
    match = LISTING.match(label)
    if not match or not (number := LISTING_NUMBER.search(match[0])):
        return label
    observed = re.findall(r"\d+", number[0])
    cited = re.findall(r"\d+", reference)
    if cited and cited != observed:
        for row in rows:
            if not (box[1] <= row.top <= box[3] + 1):
                continue
            banner = LISTING_NUMBER.search(row.plain[:32])
            if banner and re.findall(r"\d+", banner[0]) == cited:
                observed = cited
                break
    return label[:number.start()] + ".".join(observed) + label[number.end():]


def normalized_assignment(line):
    line = line.translate(str.maketrans("‘’“”", "''\"\""))
    if assignment := re.match(r"^([A-Z][A-Z_\d ]+)=(.*)$", line):
        name = "_".join(assignment[1].split())
        line = f"{name} = {assignment[2].strip()}"
    if re.match(r"^[A-Z_\d]+ = [\w.]+\(", line) and line.endswith("}") and "{" not in line:
        line = line[:-1] + ")"
    return line


def is_setting_assignment(node):
    return (isinstance(node, ast.Assign) and len(node.targets) == 1
            and isinstance(node.targets[0], ast.Name) and node.targets[0].id.isupper())


def line_with_underscores(gray, words):
    """Keep an underscore only when a horizontal stroke joins the OCR words."""
    assembled = [words[0][1]]
    for (before, left_word), (after, right_word) in zip(words, words[1:]):
        # Single-line OCR doubles the input size.
        start, stop = before[2] // 2, after[0] // 2
        bottom = max(before[3], after[3]) // 2
        separator = " "
        if (4 <= stop - start <= 38 and re.search(r"[\w/]$", left_word)
                and re.match(r"\w", right_word)):
            strip = gray.crop((start, max(0, bottom - 4), stop, min(gray.height, bottom + 3)))
            pixels = strip.tobytes()
            if any(sum(value < 118 for value in pixels[first:first + strip.width]) >= strip.width * 0.78
                   for first in range(0, len(pixels), strip.width)):
                separator = "_"
        assembled.extend((separator, right_word))
    return "".join(assembled)


def reread_setting_lines(gray, engine):
    """Separate rows of shaded code before testing their Python syntax."""
    dark = gray.point([255 if shade < 85 else 0 for shade in range(256)])
    data = dark.tobytes()
    bands = []
    for y in range(gray.height):
        if data.count(255, y * gray.width, (y + 1) * gray.width) < 12:
            continue
        if bands and y - bands[-1][1] <= 6:
            bands[-1][1] = y
        else:
            bands.append([y, y])
    bands = [(top, bottom) for top, bottom in bands if bottom - top >= 9]
    if not 2 <= len(bands) <= 8:
        return []
    recovered = []
    for top, bottom in bands:
        crop = gray.crop((0, max(0, top - 4), gray.width, min(gray.height, bottom + 6)))
        for threshold in (90, 100, 130, 0):
            image = crop.point([0 if shade < threshold else 255 for shade in range(256)]) if threshold else crop
            words = listing_ocr(image, engine, 7, "eng")
            if len(words) != 1:
                continue
            line = normalized_assignment(line_with_underscores(crop, words[0]))
            try:
                parsed = ast.parse(line)
            except (SyntaxError, ValueError, RecursionError):
                continue
            if len(parsed.body) == 1 and is_setting_assignment(parsed.body[0]):
                recovered.append(line)
                break
        else:
            return []
    return recovered


def read_shaded_assignments(source, index, work, engine, bounds):
    from PIL import Image, ImageOps

    scale = 330 / 72
    left, top, right, bottom = bounds
    args = ["-cropbox", "-r", "330", "-png", "-x", str(round(left * scale)), "-y", str(round(top * scale)),
            "-W", str(round((right - left) * scale)), "-H", str(round((bottom - top) * scale))]
    try:
        data = snapshot(source, index, work / "highlighted-code.png", args)
    except (OSError, subprocess.CalledProcessError):
        return []
    with Image.open(BytesIO(data)) as picture:
        gray = picture.convert("L")
    for level in (130, 100):
        binary = gray.point([0 if shade < level else 255 for shade in range(256)])
        if not (ink := ImageOps.invert(binary).getbbox()):
            continue
        x0, y0, x1, y1 = ink
        crop = binary.crop((max(0, x0 - 8), max(0, y0 - 8), min(binary.width, x1 + 8), min(binary.height, y1 + 8)))
        for mode in ((6, 7) if bottom - top < 25 else (6,)):
            words = listing_ocr(crop, engine, mode, "eng")
            lines = []
            for row in words:
                lines.append(normalized_assignment(" ".join(word for _, word in row)))
            try:
                parsed = ast.parse("\n".join(lines))
            except (SyntaxError, ValueError, RecursionError):
                continue
            if parsed.body and all(is_setting_assignment(node) for node in parsed.body):
                return lines
    return reread_setting_lines(gray, engine)


def python_syntax(code):
    try:
        ast.parse(code)
    except (ValueError, SyntaxError, RecursionError):
        return False
    return True


def reread_python(source, index, work, engine, bounds, original):
    from PIL import Image

    scale = 3.75
    left, top, right, bottom = bounds
    args = ["-cropbox", "-r", "270", "-png", "-x", str(round(left * scale)), "-y", str(round(top * scale)),
            "-W", str(round((right - left) * scale)), "-H", str(round((bottom - top) * scale))]
    try:
        data = snapshot(source, index, work / "listing.png", args)
    except (OSError, subprocess.CalledProcessError):
        return original
    with Image.open(BytesIO(data)) as picture:
        lines = listing_ocr(picture, engine, 6, "eng")
    if not len(original) <= len(lines) <= len(original) + 4:
        return original
    x = min(line[0][0][0] for line in lines)
    widths = [(right - left) / len(value) for line in lines for (left, _, right, _), value in line if len(value) >= 3]
    if not widths:
        return original
    step = max(1, median(widths))
    result = []
    for line in lines:
        indent = round((line[0][0][0] - x) / step)
        value = " ".join(word for _, word in line).translate(str.maketrans("‘’“”", "''\"\""))
        result.append(" " * indent + value)
    return result if python_syntax("\n".join(result)) else original


def compose_listings(source, index, page, picture, rows, image_boxes, figures, work, engine, assets=None, crops=None):
    width, height = coordinate(page, "width"), coordinate(page, "height")
    sx, sy = picture.width / width, picture.height / height
    gray = picture.convert("L")
    boxes = []
    if any(area(box) >= width * height * 0.8 for box in image_boxes):
        boxes = [(left / sx, top / sy, right / sx, bottom / sy)
                 for left, top, right, bottom in listing_bands(gray)]
    boxes.extend(box for box in image_boxes if is_listing_strip(box, width, height))
    titles = []
    regions = []
    alternate = None
    for box in boxes:
        if any(contains(region, box) for region in figures) or any(
                overlap(region, box) >= min(area(region), area(box)) * 0.60 for region in regions):
            continue
        _, top, _, bottom = box
        nearby = " ".join(row.plain for row in rows if top - height * 0.073 <= row.top < top)
        references = LISTING_REFERENCE.findall(re.sub(r"[\u00ad-]\s+", "", nearby))
        reference = references[-1] if references else ""
        label = listing_label(gray, box, sx, sy, engine)
        score = listing_label_score(label, reference)
        if (reference and not score[1]) or (label and not score[2]):
            if alternate is None:
                rendered = page_picture(source, index, work, None)
                alternate = rendered.convert("L") if rendered is not None else gray
            ax, ay = alternate.width / width, alternate.height / height
            bands = [(left / ax, start / ay, right / ax, stop / ay)
                     for left, start, right, stop in listing_bands(alternate)]
            band = max(bands, key=lambda candidate: overlap(box, candidate), default=box)
            aligned = band if overlap(box, band) >= area(box) * 0.65 else box
            other = listing_label(alternate, aligned, ax, ay, engine)
            if listing_label_score(other, reference) > score:
                label = other
        if not label:
            continue
        titles.append((box, stabilize_listing_number(label, reference, rows, box)))
        regions.append(box)

    # Poppler can expose damaged glyphs from the same shaded banner as separate text elements.
    if regions:
        filtered = []
        for row in rows:
            parts = []
            for el in row.parts:
                el_box = element_box(el)
                debris = LISTING_DEBRIS.fullmatch(text(el).strip())
                if not any(overlap(region, el_box) > area(el_box) * 0.45 or (
                        debris and region[1] <= row.top <= region[3] + 3
                        and region[0] - 4 <= el_box[0] <= region[2] + 8) for region in regions):
                    parts.append(el)
            if parts:
                filtered.append(Row(row.top, parts, row.fonts))
        rows = filtered
    blocks = []
    consumed = set()
    tall_bands = None
    for (left_edge, top, _, bottom), label in sorted(titles, key=lambda item: item[0][1]):
        blocks.append((top, f'<p class="listing-title"><em>{escape(label)}</em></p>'))
        python = re.search(r"\.py\b", label, re.IGNORECASE)
        highlighted = []
        code_top = bottom
        if python:
            shaded = [box for box in image_boxes if (
                abs(box[0] - left_edge) <= width * 0.045 and box[2] - box[0] >= width * 0.14
                and top - 4 <= box[1] <= bottom + height * 0.025
                and 6 <= box[3] - max(bottom, box[1]) <= height * 0.09
                and not any(contains(region, box) for region in figures))]
            for box in sorted(shaded, key=lambda item: item[1])[:2]:
                bounds = (max(0, box[0] - 3), max(bottom + 1, box[1] - 2),
                          min(width, box[2] + 18), min(height, box[3] + 1))
                highlighted = read_shaded_assignments(source, index, work, engine, bounds)
                if highlighted:
                    regions.append(box)
                    code_top = box[3]
                    consumed.update(i for i, row in enumerate(rows) if bottom < row.top <= code_top
                                    and all(overlap(box, element_box(el)) > area(element_box(el)) * 0.45
                                            for el in row.parts))
                    break
            if not highlighted and assets is not None:
                if tall_bands is None:
                    tall_bands = [(l / sx, t / sy, r / sx, b / sy) for l, t, r, b in
                                  listing_bands(gray, minimum_depth=0.07, maximum_depth=0.21)]
                # Some PDFs store a narrower block of highlighted comments as one raster.
                damaged_blocks = [(l, bottom + 1, r, b) for l, t, r, b in image_boxes
                                  if abs(l - left_edge) <= width * 0.04 and r - l >= width * 0.45
                                  and 0 <= t - bottom <= height * 0.045 and height * 0.07 <= b - t <= height * 0.22
                                  and any(t <= row.top <= b and row.monospace and row.plain.count("�") >= 2
                                          for row in rows)]
                for band in [*tall_bands, *damaged_blocks]:
                    l, t, r, b = band
                    if not (0 <= t - bottom <= height * 0.025 and any(
                            row.monospace and t < row.top < b for row in rows)
                            and not any(contains(region, band) for region in figures)):
                        continue
                    crop = tuple(round(v * (sx if i % 2 == 0 else sy)) for i, v in enumerate(band))
                    image = BytesIO()
                    picture.crop(crop).save(image, "JPEG", quality=91, optimize=True)
                    name = f"code-{index}-{len(blocks)}.jpg"
                    assets[name] = image.getvalue()
                    if crops is not None:
                        crops[name] = (index, normalized_box(crop, *picture.size), True)
                    blocks.append((t, f'<figure class="code-image"><img src="{name}" alt="{escape(label)}"/></figure>'))
                    regions.append((l, top, r, b))
                    consumed.update(i for i, row in enumerate(rows) if t <= row.top <= b and row.monospace)
                    code_top = b
                    break
        code = []
        following = [(i, row) for i, row in enumerate(rows) if row.top > code_top and i not in consumed]
        previous = code_top
        for i, row in following:
            gap = max(row.size * 1.65, 22 if python else 16) if code else max(row.size * 2.2, 22)
            if row.top - previous > gap or not (
                    row.monospace or CODE_LINE.match(row.plain)
                    or (python and code and SPLIT_PYTHON_ASSIGNMENT.match(row.plain))):
                break
            code.append((i, row))
            previous = row.top
        if not (code or highlighted):
            continue
        left = min((row.left for _, row in code), default=left_edge)
        lines = highlighted + [row.code(left) for _, row in code]
        if filename := re.search(r"[\w.-]+\.html?\b", label, re.IGNORECASE):
            lines = [clean_html_line(line, filename[0]) for line in lines]
        if python and code and not highlighted and not python_syntax("\n".join(lines)):
            after = following[len(code)][1] if len(following) > len(code) else None
            limit = (min(element_box(el)[1] for el in after.parts) - 2 if after else
                     min(height, previous + code[-1][1].size * 1.7))
            right = min(width, max(row.right for _, row in code) + width * 0.22)
            if limit > bottom and right > left:
                lines = reread_python(source, index, work, engine, (max(0, left - 5), bottom, right, limit), lines)
        consumed.update(i for i, _ in code)
        data = escape("\n".join(lines))
        start = bottom if highlighted else code[0][1].top
        blocks.append((start, f"<pre><code>{data}</code></pre>"))
    return [row for i, row in enumerate(rows) if i not in consumed], blocks, regions


def fuzzy_heading_end(label, rows, index, excluded):
    """Match a numbered title despite OCR errors using the outline and font weight."""
    heading = rows[index]
    target = lookalike_key(label)
    if len(target) < 14:
        return None
    title = ""
    best = None
    score = 0.91
    for next_index in range(index, min(index + 4, len(rows))):
        row = rows[next_index]
        if next_index in excluded or row.monospace or not all(
                el.find(".//b") is not None or "bold" in row.font(el)[1].casefold() for el in row.parts):
            break
        if next_index > index and (row.top - rows[next_index - 1].top > heading.size * 1.65
                                   or row.size < heading.size * 0.9 or abs(row.left - heading.left) > heading.size):
            break
        title += lookalike_key(row.plain)
        ratio = SequenceMatcher(None, target, title, autojunk=False).ratio()
        if ratio > score:
            best, score = next_index, ratio
        if len(title) >= len(target):
            break
    return best


def map_headings(bookmarks, rows):
    found = {}
    continued = set()
    for entry in bookmarks:
        label = normalized(entry.label)
        numbered = re.match(r"^\d+(?:\.\d+)+", entry.label)
        fallback = None
        for index, row in enumerate(rows):
            if index in found or index in continued:
                continue
            title = normalized(row.plain)
            prefix = numbered and row.plain.startswith(numbered[0] + ".")
            end = fuzzy_heading_end(entry.label, rows, index, found.keys() | continued) if prefix else None
            if title != label and not (prefix and label.startswith(title) and len(title) >= 8):
                if end is not None and fallback is None:
                    fallback = index, end
                continue
            for next_index in range(index + 1, min(index + 4, len(rows))):
                if title == label:
                    break
                if next_index in found or next_index in continued:
                    break
                following, previous = rows[next_index], rows[next_index - 1]
                if following.top - previous.top > max(following.size, previous.size) * 1.65:
                    break
                combined = title + normalized(following.plain)
                if not label.startswith(combined):
                    break
                title = combined
                if title == label:
                    continued.update(range(index + 1, next_index + 1))
            if title != label and end is not None:
                continued.update(range(index + 1, end + 1))
                found[index] = entry, escape(entry.label)
                break
            found[index] = entry, (escape(entry.label) if title == label and title != normalized(row.plain)
                                   else row.markup())
            break
        else:
            if fallback is None:
                entry.fragment = ""
            else:
                index, end = fallback
                continued.update(range(index + 1, end + 1))
                found[index] = entry, escape(entry.label)
    return found, continued


def render_page(index, rows, images, bookmarks, page_width, *, ocr=None):
    if ocr:
        rows = repair_prose_rows(rows, *ocr)
    marker = f'<span id="page-{index}" epub:type="pagebreak" role="doc-pagebreak" aria-label="{index}"/>'
    blocks = [marker]
    headings, continued = map_headings(bookmarks, rows)
    is_contents = sum(bool(LEADER.search(row.plain)) for row in rows) >= 3
    ordered = sorted([(row.top, row, headings.get(i)) for i, row in enumerate(rows) if i not in continued] +
                     [(top, image, None) for top, image in images], key=lambda item: item[0])
    mode = None
    buffer = []

    def flush():
        if not buffer:
            return
        if mode == "code":
            left = min(row.left for row in buffer)
            lines = [row.code(left) for row in buffer]
            body = escape("\n".join(clean_html_line(line) if HTML_LINE.match(line.lstrip()) else line for line in lines))
            blocks.append(f"<pre><code>{body}</code></pre>")
        else:
            body = buffer[0].markup()
            for prev, row in zip(buffer, buffer[1:]):
                if (prev.right > page_width * 0.78 and re.search(r"[^\W\d_]{2,}[-\u00ad]$", prev.plain)
                        and re.match(r"^[а-яё]{2,}", row.plain)):
                    hyphen = "-" if re.search(r"\b[A-Z]{2,}[-\u00ad]$", prev.plain) else "&#173;"
                    body = re.sub(r"[-\u00ad](?=(?:</(?:em|strong|code)>)*$)", hyphen, body) + row.markup()
                else:
                    body += " " + row.markup()
            blocks.append(f"<p>{body}</p>")
        buffer.clear()

    for _, item, heading in ordered:
        if isinstance(item, str):
            flush()
            blocks.append(item)
            continue
        if LISTING.match(item.plain):
            flush()
            fragment = f' id="{heading[0].fragment}"' if heading else ""
            blocks.append(f'<p class="listing-title"{fragment}><em>{escape(item.plain)}</em></p>')
            continue
        if heading is not None or normalized(item.plain) in CONTENTS:
            flush()
            fragment = f' id="{heading[0].fragment}"' if heading else ""
            blocks.append(f"<h2{fragment}>{heading[1] if heading else item.markup()}</h2>")
            continue
        code = item.monospace or HTML_LINE.match(item.plain)
        if is_contents or (item.spaced and not code) or item.plain.startswith(("▪", "•")):
            flush()
            blocks.append(f'<p class="line">{item.markup()}</p>')
            continue
        kind = "code" if code else "prose"
        if buffer:
            previous = buffer[-1]
            tail = (kind == mode == "prose" and re.fullmatch(r"[А-ЯЁ]{2,10}[.!?]", item.plain)
                    and abs(item.left - previous.left) < 3 and previous.right > page_width * 0.80
                    and previous.plain[-1:] not in ".!?")
            if (kind != mode or item.top - previous.top > max(item.size, previous.size) * (1.85 if tail else 1.38)
                    or (kind == "prose" and item.left - previous.left > 7 and previous.right < page_width * 0.76)):
                flush()
        mode = kind
        buffer.append(item)
    flush()
    return "\n".join(blocks)


def detect_language(rows):
    sample = " ".join(row.plain for page in rows[:25] for row in page)
    if len(re.findall(r"[А-Яа-яЁё]", sample)) > len(re.findall(r"[A-Za-z]", sample)):
        return "ru"
    return "und"


def strongest_offset(votes, pages):
    common = votes.most_common(2)
    if common and common[0][1] >= max(6, pages // 5):
        if len(common) == 1 or common[0][1] >= 2 * common[1][1]:
            return common[0][0]
    return None


def infer_printed_offset(pages):
    votes = Counter()
    for index, page in enumerate(pages, 1):
        height = coordinate(page, "height")
        candidates = set()
        for element in page.findall("text"):
            top = coordinate(element, "top") / height
            if 0.16 <= top <= 0.89:
                continue
            raw = text(element).strip()
            if not re.fullmatch(r"[0-9ОоOo\s]{1,8}", raw):
                continue
            label = page_label(raw)
            if label.isdecimal() and 0 < int(label) and abs(index - int(label)) <= 64:
                candidates.add(index - int(label))
        votes.update(candidates)
    return strongest_offset(votes, len(pages))


def xhtml(title, body, lang):
    return f'''<?xml version="1.0" encoding="UTF-8"?>
<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops" xml:lang="{escape(lang)}" lang="{escape(lang)}">
<head><meta charset="utf-8"/><title>{escape(title)}</title><link rel="stylesheet" href="book.css" type="text/css"/></head>
<body>{body}</body></html>'''


def package_book(sections, bookmarks, location, assets, title, author, lang, printed_offset=None):
    toc_name = "Оглавление" if lang == "ru" else "Contents"
    pages_name = "Страницы PDF" if lang == "ru" else "PDF pages"

    def links(entries):
        items = []
        for entry in entries:
            target = f"{location[entry.page]}#{entry.fragment or f'page-{entry.page}'}"
            child_list = links(entry.children) if entry.children else ""
            items.append(f'<li><a href="{target}">{escape(entry.label)}</a>{child_list}</li>')
        return "<ol>" + "".join(items) + "</ol>"

    page_list = "".join(f'<li><a href="{file}#page-{page}">{page}</a></li>' for page, file in location.items())
    page_offset_attr = f' data-printed-page-offset="{printed_offset}"' if printed_offset is not None else ""
    nav = xhtml(toc_name, f'<nav epub:type="toc"><h1>{toc_name}</h1>{links(bookmarks)}</nav>'
                f'<nav epub:type="page-list" hidden="hidden"{page_offset_attr}><h2>{pages_name}</h2><ol>{page_list}</ol></nav>', lang)
    manifest = ['<item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>',
                '<item id="css" href="book.css" media-type="text/css"/>']
    spine = []
    for index, file in enumerate(sections):
        manifest.append(f'<item id="s{index}" href="{file}" media-type="application/xhtml+xml"/>')
        spine.append(f'<itemref idref="s{index}"/>')
    image_types = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg"}
    for index, file in enumerate(assets):
        media = image_types[Path(file).suffix]
        properties = ' properties="cover-image"' if file == "cover.jpg" else ""
        manifest.append(f'<item id="i{index}" href="{file}" media-type="{media}"{properties}/>')
    creator = f"<dc:creator>{escape(author)}</dc:creator>" if author else ""
    modified = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    opf = f'''<?xml version="1.0" encoding="UTF-8"?>
<package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="id" xml:lang="{escape(lang)}">
<metadata xmlns:dc="http://purl.org/dc/elements/1.1/"><dc:identifier id="id">urn:uuid:{uuid4()}</dc:identifier>
<dc:title>{escape(title)}</dc:title>{creator}<dc:language>{escape(lang)}</dc:language>
<meta property="dcterms:modified">{modified}</meta></metadata>
<manifest>{''.join(manifest)}</manifest><spine>{''.join(spine)}</spine></package>'''
    container = '''<?xml version="1.0" encoding="UTF-8"?>
<container xmlns="urn:oasis:names:tc:opendocument:xmlns:container" version="1.0">
<rootfiles><rootfile full-path="EPUB/book.opf" media-type="application/oebps-package+xml"/></rootfiles></container>'''
    output = BytesIO()
    with ZipFile(output, "w", compression=ZIP_DEFLATED) as book:
        book.writestr("mimetype", "application/epub+zip", compress_type=ZIP_STORED)
        book.writestr("META-INF/container.xml", container)
        for name, data in {"book.opf": opf, "nav.xhtml": nav, "book.css": CSS, **sections, **assets}.items():
            book.writestr(f"EPUB/{name}", data)
    return output.getvalue()


def extract_xml(source, destination, native, report, page_count):
    args = ["pdftohtml", "-xml", "-fontfullname", "-noroundcoord", "-nomerge", "-zoom", "1",
            *(["-i", "-hidden"] if native else []), str(source), str(destination)]
    if not report:
        subprocess.run([args[0], "-q", *args[1:]], check=True)
        return
    report("extract", 0, page_count)
    buffer = shutil.which("stdbuf")
    if buffer:
        args = [buffer, "-oL", *args]
    with TemporaryFile() as diagnostics:
        with subprocess.Popen(args, stdout=subprocess.PIPE, stderr=diagnostics, text=True, encoding="utf-8",
                              errors="replace") as process:
            for line in process.stdout:
                match = re.fullmatch(r"Page-(\d+)", line.strip())
                if match:
                    report("extract", int(match.group(1)), page_count)
            if process.wait():
                diagnostics.seek(max(0, diagnostics.tell() - 2048))
                sys.stderr.write(diagnostics.read().decode("utf-8", errors="replace"))
                raise subprocess.CalledProcessError(process.returncode, args)


def scan_crops(result, page, number, work, native, crops):
    if not result.crops:
        return
    if native:
        box = max(native.image_boxes(number), key=area, default=None)
    else:
        box = next((element_box(el) for el in page.findall("image")
                    if (work / el.get("src")).resolve() == result.source_image), None)
    width, height = coordinate(page, "width"), coordinate(page, "height")
    left, top, right, bottom = normalized_box(box, width, height) if box else (0, 0, 1, 1)
    for name, (x0, y0, x1, y1) in result.crops.items():
        crops[name] = (number, (left + x0 * (right - left), top + y0 * (bottom - top),
                                left + x1 * (right - left), top + y1 * (bottom - top)), False)


def convert(source, title, author, language, report=None, page_count=0, books=None, review=None):
    crops = {}
    with TemporaryDirectory(prefix="pdf-to-epub-") as directory, ThreadPoolExecutor(max_workers=2) as text_workers:
        work = Path(directory).resolve()
        extracted = work / "book.xml"
        native = NativeImages.open(source, work)
        extract_xml(source, extracted, native, report, page_count)
        root = ET.parse(extracted).getroot()
        pages = root.findall("page")
        fonts = {el.get("id"): (int(el.get("size")), el.get("family")) for el in root.iter("fontspec")}
        all_rows = [rows_from_page(page, fonts) for page in pages]
        if native:
            if report:
                report("images")
            native.extract(source)
        if not any(all_rows) and not (native and native.files) and not any(page.findall("image") for page in pages):
            raise ValueError("Poppler не смог извлечь текст или изображения из PDF.")
        lang = language or detect_language(all_rows)
        if lang == "und" and re.search(r"[А-Яа-яЁё]", title):
            lang = "ru"
        headers = Counter(header_key(row, page) for page, rows in zip(pages, all_rows) for row in rows)
        headers.pop(None, None)
        clean_rows = [[row for row in rows if headers[header_key(row, page)] < 3]
                      for page, rows in zip(pages, all_rows)]
        cover = has_cover(source, pages, all_rows, native)
        title_pages = set()
        if cover:
            for number, (page, rows) in enumerate(zip(pages[1:4], all_rows[1:4]), 2):
                if native:
                    image_boxes = native.image_boxes(number)
                else:
                    image_boxes = []
                    for image in page.findall("image"):
                        left, top = coordinate(image, "left"), coordinate(image, "top")
                        image_boxes.append((left, top, left + coordinate(image, "width"),
                                            top + coordinate(image, "height")))
                if has_fragmented_title(page, rows, image_boxes):
                    title_pages.add(number)
        candidates = []
        for index, (page, rows) in enumerate(zip(pages, clean_rows), 1):
            if (index == 1 and cover) or index in title_pages or sum(len(row.plain) for row in rows) >= 240:
                continue
            width, height = coordinate(page, "width"), coordinate(page, "height")
            if native:
                paths = native.files.get(index, [])
            else:
                paths = [(work / el.get("src")).resolve() for el in page.findall("image")
                         if coordinate(el, "width") * coordinate(el, "height") > width * height * 0.6]
                paths = [path for path in paths if path.is_relative_to(work)]
            if paths:
                candidates.append((index, paths, width / height))
        outline = read_outline(root.find("outline"), len(pages))
        entries = list(bookmark_entries(outline))
        repair_outline_identifiers(entries, clean_rows)
        vocabulary = {
            lookalike_key(word) for entry, _ in entries for word in re.findall(r"\b[A-Za-z]{3,}\b", entry.label)
        }
        contents_limit = min(len(pages) + 1, 50) if entries else 0
        scanned = recover_pages(candidates, books, lang, len(pages) - int(cover), work, vocabulary, contents_limit, report)
        listing_work = work / "listing-ocr"
        listing_work.mkdir()
        listing_engine = find_engine(books, lang, listing_work)
        contents = scanned_contents(scanned, entries)
        offset = infer_printed_offset(pages)
        if offset is None and scanned:
            votes = Counter(index - result.printed_page for index, result in scanned.items() if result.printed_page is not None)
            offset = strongest_offset(votes, len(pages))
        if contents and contents[3] is not None:
            offset = contents[3]
        assigned = defaultdict(list)

        def assign(entries):
            for entry in entries:
                assigned[entry.page].append(entry)
                assign(entry.children)

        assign(outline)
        cuts = {entry.page: entry.label for entry in reversed(outline)}
        cuts.setdefault(1, title)
        if not outline:
            for index, rows in enumerate(all_rows, 1):
                labels = ([block[2] for block in scanned[index].blocks if block[1] == "heading"]
                          if index in scanned else [row.plain for row in rows[:8]])
                for label in labels:
                    if LEADER.search(label):
                        continue
                    if normalized(label) in CONTENTS or SECTION_TITLE.match(label):
                        cuts[index] = label
                        break
            if len(cuts) == 1:
                for index in range(26, len(pages) + 1, 25):
                    cuts[index] = f"{'Страница' if lang == 'ru' else 'Page'} {index}"
            outline = [Bookmark(label, index) for index, label in sorted(cuts.items())]
        if contents:
            start, stop, heading, _ = contents
            cuts[start] = heading
            if not any(entry.page == start and normalized(entry.label) in CONTENTS for entry, _ in entries):
                outline.append(Bookmark(heading, start))
                outline.sort(key=lambda entry: entry.page)
        assets = {}
        if cover:
            assets["cover.jpg"] = snapshot(source, 1, work / "cover.jpg", ["-cropbox", "-scale-to", "1100", "-jpeg"])
            crops["cover.jpg"] = (1, (0, 0, 1, 1), True)
            if all(entry.page != 1 for entry in outline):
                outline.insert(0, Bookmark("Обложка" if lang == "ru" else "Cover", 1))
        sections = {}
        labels = sorted(cuts)
        ranges = list(zip(labels, [*labels[1:], len(pages) + 1]))
        location = {number: f"section-{start:04}.xhtml" for start, stop in ranges for number in range(start, stop)}
        if report:
            report("assemble", 0, len(pages))
        for start, stop in ranges:
            file = f"section-{start:04}.xhtml"
            body = []
            pending = deque()
            for number in range(start, stop):
                if report:
                    report("assemble", number - 1, len(pages))
                if contents and contents[0] <= number < contents[1]:
                    body.append(f'<span id="page-{number}" epub:type="pagebreak" aria-label="{number}"/>')
                    if number == contents[0]:
                        body.append("<!--printed-contents-->")
                    for entry in assigned[number]:
                        entry.fragment = ""
                    continue
                if number == 1 and cover:
                    body.append(f'<span id="page-1" epub:type="pagebreak" aria-label="1"/>'
                                f'<figure class="cover"><img src="cover.jpg" alt="{escape(title)}"/></figure>')
                    for entry in assigned[number]:
                        entry.fragment = ""
                    continue
                if number in title_pages:
                    name = f"title-page-{number}.jpg"
                    assets[name] = snapshot(source, number, work / name,
                                            ["-cropbox", "-scale-to", "1600", "-jpeg", "-jpegopt", "quality=90"])
                    crops[name] = (number, (0, 0, 1, 1), True)
                    body.append(f'<span id="page-{number}" epub:type="pagebreak" aria-label="{number}"/>'
                                f'<figure class="title-page"><img src="{name}" alt="{escape(title)}"/></figure>')
                    for entry in assigned[number]:
                        entry.fragment = ""
                    continue
                page = pages[number - 1]
                if number in scanned:
                    scan_crops(scanned[number], page, number, work, native, crops)
                    body.append(scanned[number].render(number, assigned[number], assets))
                    continue
                rows = clean_rows[number - 1]
                text_size = sum(len(row.plain) for row in rows)
                boxes = (native.image_boxes(number) if native else
                         [element_box(el) for el in page.findall("image")]) if listing_engine else []
                width, height = coordinate(page, "width"), coordinate(page, "height")
                inspect = any(area(box) >= width * height * 0.8 or is_listing_strip(box, width, height)
                              for box in boxes)
                picture = page_picture(source, number, work, native) if inspect else None
                rows, images, regions = compose_captioned_figures(
                    source, number, page, rows, work, assets, native, picture, crops)
                if picture is not None:
                    rows, listings, banners = compose_listings(
                        source, number, page, picture, rows, boxes, regions, listing_work, listing_engine, assets, crops)
                    images.extend(listings)
                    regions.extend(banners)
                if native:
                    images.extend(native.page_figures(number, width, height, text_size >= 160, assets, regions, crops))
                else:
                    images.extend(page_images(source, number, page, work, assets, regions, crops))
                if picture is not None and lang == "ru" and any(area(box) >= width * height * 0.8 for box in boxes):
                    if len(pending) == 4:
                        index, future = pending.popleft()
                        body[index] = future.result()
                    future = text_workers.submit(render_page, number, rows, images, assigned[number], width,
                                                 ocr=(page, picture, listing_engine))
                    pending.append((len(body), future))
                    body.append("")
                else:
                    body.append(render_page(number, rows, images, assigned[number], width))
            for index, future in pending:
                body[index] = future.result()
            sections[file] = xhtml(cuts[start], "\n".join(body), lang)
        if contents:
            start, stop, heading, _ = contents
            file = location[start]
            printed_entries = [(entry, level) for entry, level in entries if entry.page >= stop]
            sections[file] = sections[file].replace("<!--printed-contents-->",
                                                    render_printed_contents(heading, printed_entries, location, offset))
    assets, aliases = compact_images(assets, report)
    if review is not None:
        review.update({name: [crops.get(match[1]) for match in re.finditer(r'<img\b[^>]*\bsrc="([^"]+)"', markup)]
                       for name, markup in sections.items()})
    def image_source(match):
        prefix, name = match.groups()
        position = crops.get(name)
        attributes = f' {PDF_CROP_ATTRIBUTE}="{stored_crop(*position)}"' if position else ""
        return f'{prefix}{aliases.get(name, name)}"{attributes}'

    sections = {name: re.sub(r'(<img\b[^>]*\bsrc=")([^"]+)"', image_source, markup)
                for name, markup in sections.items()}
    if report:
        report("package", len(pages), len(pages))
    return package_book(sections, outline, location, assets, title, author, lang, offset)
