"""Convert text PDFs to reflowable EPUB with Poppler and the Python standard library."""

from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timezone
from html import escape
from io import BytesIO
from pathlib import Path
import re
import shutil
import subprocess
from tempfile import TemporaryDirectory
from uuid import uuid4
from xml.etree import ElementTree as ET
from zipfile import ZIP_DEFLATED, ZIP_STORED, ZipFile

from epub_toc import CONTENTS, LEADER, normalized
from poppler_images import NativeImages


CSS = """
body {margin: 4% 5%; line-height: 1.36;}
h1, h2, h3 {line-height: 1.2; break-after: avoid;}
p {margin: .6em 0;}
pre {font-size: .88em; white-space: pre-wrap; overflow-wrap: break-word;}
code {font-family: monospace;}
figure {margin: .85em 0; text-align: center; break-inside: avoid;}
img {max-width: 100%; height: auto;}
.cover img {max-height: 94vh;}
.line {overflow-wrap: break-word;}
"""


def coordinate(element, name):
    return float(element.attrib[name])


def text(element):
    return "".join(element.itertext()).replace("\uf072", "▪").replace("\u00a0", " ")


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
        return "".join(result)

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
    if row.top < height * 0.16 or row.top > height * 0.88:
        label = re.sub(r"^\d+\s*|\s*\d+$", "", row.plain)
        return round(row.top / 4), normalized(label)
    return None


@dataclass
class Bookmark:
    label: str
    page: int
    fragment: str = ""
    children: list = field(default_factory=list)


def read_outline(element, last_page, prefix="b"):
    bookmarks = []
    if element is None:
        return bookmarks
    for child in element:
        if child.tag == "item":
            target = child.get("page", "")
            page = int(target) if target.isdecimal() else 0
            if 1 <= page <= last_page and text(child).strip():
                bookmarks.append(Bookmark(text(child).strip(), page, f"{prefix}-{len(bookmarks) + 1}"))
        elif child.tag == "outline" and bookmarks:
            bookmarks[-1].children.extend(read_outline(child, last_page, bookmarks[-1].fragment))
    return bookmarks


def image_groups(page):
    groups = []
    for el in sorted(page.findall("image"), key=lambda el: coordinate(el, "top")):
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


def page_images(source, index, page, work, assets):
    result = []
    page_width = coordinate(page, "width")
    for number, group in enumerate(image_groups(page), 1):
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
        percent = min(100, max(10, round(width / page_width * 130)))
        result.append((top, f'<figure><img src="{asset}" alt="" style="width: {percent}%"/></figure>'))
    return result


def map_headings(bookmarks, rows):
    found = {}
    for entry in bookmarks:
        label = normalized(entry.label)
        for index, row in enumerate(rows):
            if index in found:
                continue
            title = normalized(row.plain)
            numbered = re.match(r"^\d+(?:\.\d+)+", entry.label)
            prefix = numbered and row.plain.startswith(numbered[0] + ".")
            if title == label or (prefix and title and label.startswith(title) and len(title) >= 8):
                found[index] = entry
                break
        else:
            entry.fragment = ""
    return found


def render_page(index, rows, images, bookmarks, page_width):
    marker = f'<span id="page-{index}" epub:type="pagebreak" role="doc-pagebreak" aria-label="{index}"/>'
    blocks = [marker]
    headings = map_headings(bookmarks, rows)
    is_contents = sum(bool(LEADER.search(row.plain)) for row in rows) >= 3
    ordered = sorted([(row.top, row, headings.get(i)) for i, row in enumerate(rows)] +
                     [(top, image, None) for top, image in images], key=lambda item: item[0])
    mode = None
    buffer = []

    def flush():
        if not buffer:
            return
        if mode == "code":
            left = min(row.left for row in buffer)
            body = escape("\n".join(row.code(left) for row in buffer))
            blocks.append(f"<pre><code>{body}</code></pre>")
        else:
            body = buffer[0].markup()
            for prev, row in zip(buffer, buffer[1:]):
                if (prev.right > page_width * 0.78 and re.search(r"[А-Яа-яЁё]{2,}-$", prev.plain)
                        and re.match(r"^[а-яё]{2,}", row.plain)):
                    body = re.sub(r"-(?=(?:</(?:em|strong)>)*$)", "&#173;", body) + row.markup()
                else:
                    body += " " + row.markup()
            blocks.append(f"<p>{body}</p>")
        buffer.clear()

    for _, item, heading in ordered:
        if isinstance(item, str):
            flush()
            blocks.append(item)
            continue
        if heading is not None or normalized(item.plain) in CONTENTS:
            flush()
            fragment = f' id="{heading.fragment}"' if heading else ""
            blocks.append(f"<h2{fragment}>{item.markup()}</h2>")
            continue
        if is_contents or (item.spaced and not item.monospace) or item.plain.startswith(("▪", "•")):
            flush()
            blocks.append(f'<p class="line">{item.markup()}</p>')
            continue
        kind = "code" if item.monospace else "prose"
        if buffer:
            previous = buffer[-1]
            if (kind != mode or item.top - previous.top > max(item.size, previous.size) * 1.38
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


def xhtml(title, body, lang):
    return f'''<?xml version="1.0" encoding="UTF-8"?>
<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops" xml:lang="{escape(lang)}" lang="{escape(lang)}">
<head><meta charset="utf-8"/><title>{escape(title)}</title><link rel="stylesheet" href="book.css" type="text/css"/></head>
<body>{body}</body></html>'''


def package_book(sections, bookmarks, location, assets, title, author, lang):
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
    nav = xhtml(toc_name, f'<nav epub:type="toc"><h1>{toc_name}</h1>{links(bookmarks)}</nav>'
                f'<nav epub:type="page-list" hidden="hidden"><h2>{pages_name}</h2><ol>{page_list}</ol></nav>', lang)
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
    with subprocess.Popen(args, stdout=subprocess.PIPE, text=True, encoding="utf-8", errors="replace") as process:
        for line in process.stdout:
            match = re.fullmatch(r"Page-(\d+)", line.strip())
            if match:
                report("extract", int(match.group(1)), page_count)
        if process.wait():
            raise subprocess.CalledProcessError(process.returncode, args)


def convert(source, title, author, language, report=None, page_count=0):
    with TemporaryDirectory(prefix="pdf-to-epub-") as directory:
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
            raise ValueError("Poppler не извлёк текст или изображения. Для этой книги нужен MinerU с OCR.")
        lang = language or detect_language(all_rows)
        headers = Counter(header_key(row, page) for page, rows in zip(pages, all_rows) for row in rows)
        headers.pop(None, None)
        outline = read_outline(root.find("outline"), len(pages))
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
                for row in rows[:8]:
                    label = row.plain
                    if LEADER.search(label):
                        continue
                    if (normalized(label) in CONTENTS or
                            re.match(r"^(?:глава|часть|chapter|part)\s+\d+\b", label, re.IGNORECASE)):
                        cuts[index] = label
                        break
            if len(cuts) == 1:
                for index in range(26, len(pages) + 1, 25):
                    cuts[index] = f"{'Страница' if lang == 'ru' else 'Page'} {index}"
            outline = [Bookmark(label, index) for index, label in sorted(cuts.items())]
        assets = {}
        cover = not all_rows[0] and bool(native.files.get(1) if native else pages[0].findall("image"))
        if cover:
            assets["cover.jpg"] = snapshot(source, 1, work / "cover.jpg", ["-cropbox", "-scale-to", "1100", "-jpeg"])
            if all(entry.page != 1 for entry in outline):
                outline.insert(0, Bookmark("Обложка" if lang == "ru" else "Cover", 1))
        sections = {}
        location = {}
        labels = sorted(cuts)
        if report:
            report("assemble", 0, len(pages))
        for start, stop in zip(labels, [*labels[1:], len(pages) + 1]):
            file = f"section-{start:04}.xhtml"
            body = []
            for number in range(start, stop):
                if report:
                    report("assemble", number - 1, len(pages))
                location[number] = file
                if number == 1 and cover:
                    body.append(f'<span id="page-1" epub:type="pagebreak" aria-label="1"/>'
                                f'<figure class="cover"><img src="cover.jpg" alt="{escape(title)}"/></figure>')
                    for entry in assigned[number]:
                        entry.fragment = ""
                    continue
                page = pages[number - 1]
                rows = [row for row in all_rows[number - 1] if headers[header_key(row, page)] < 3]
                if native:
                    text_size = sum(len(row.plain) for row in rows)
                    images = native.page_figures(number, coordinate(page, "width"), coordinate(page, "height"),
                                                 text_size >= 160, assets)
                else:
                    images = page_images(source, number, page, work, assets)
                body.append(render_page(number, rows, images, assigned[number], coordinate(page, "width")))
            sections[file] = xhtml(cuts[start], "\n".join(body), lang)
        if report:
            report("package", len(pages), len(pages))
    return package_book(sections, outline, location, assets, title, author, lang)
