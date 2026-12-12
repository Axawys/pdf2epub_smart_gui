"""Edit the EPUB reading order with a PDF as the source for previews and illustrations."""

from bisect import bisect_right
from collections import Counter, OrderedDict
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from html import escape
from html.entities import name2codepoint
from io import BytesIO
from itertools import accumulate, count
from math import ceil, floor, isfinite
import os
from pathlib import Path
import posixpath
import re
import shutil
import struct
import subprocess
from tempfile import mkdtemp
from xml.etree import ElementTree as ET
from zipfile import ZIP_DEFLATED, ZipFile

from epub_toc import EPUB_TYPE, HEADINGS, XHTML, element_text, local_name, relative_href, target_from_href
from poppler_epub import DEFINITION_STYLE, snapshot
from scan_layout import PDF_CROP_ATTRIBUTE, normalized_box, stored_crop
from scan_ocr import LINE_CLASSES, combine_lines, find_engine, run_ocr, word_text, words_in


FULL_PAGE = (0, 0, 1, 1)
PREVIEW_OPTIONS = ["-scale-to", "2000", "-png"]
PREVIEW_ERRORS = (OSError, subprocess.CalledProcessError, struct.error)
REVIEW_CACHE_PAGES = 6
PREFETCH_ILLUSTRATED_PAGES = 4
EDITABLE = HEADINGS | {"p", "li", "pre", "div", "dt", "dd", "td", "th", "caption", "figcaption", "blockquote"}
FLOW_CONTAINERS = {"body", "main", "section", "div", "article", "aside", "blockquote", "nav", "header", "footer",
                   "figure", "figcaption", "li", "dd", "td", "th"}
LIST_FORMATS = {"ul", "ol"}
TEXT_FORMATS = HEADINGS | LIST_FORMATS | {"p", "pre", "definition", "caption"}
PHOTO_CAPTION_CLASS = "photo-caption"
PHOTO_CAPTION_STYLE = "text-align: center; font-style: italic; font-size: .9em; margin: .35em 0 .85em"
EMBEDDED_CONTENT = {"audio", "canvas", "embed", "hr", "iframe", "img", "math", "object", "picture",
                    "script", "style", "svg", "video"}
INVALID_XML = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]")
SVG_IMAGE = "{http://www.w3.org/2000/svg}image"
XLINK_HREF = "{http://www.w3.org/1999/xlink}href"
DEFINITION_TERM = "data-pdf2epub-definition-term"
TERM_PREFIX = re.compile(r"[^()\r\n:–—]{1,80}?(?=(?:[ \t]+\([^()\r\n]{1,100}\))?(?:[ \t]+[-–—][ \t]+|:[ \t]+))")
ET.register_namespace("xlink", "http://www.w3.org/1999/xlink")
ET.register_namespace("svg", "http://www.w3.org/2000/svg")


@dataclass
class Page:
    section: str
    end: int
    start: int = 0
    texts: list = field(default_factory=list)
    formats: list = field(default_factory=list)
    figures: list = field(default_factory=list)
    order: list = field(default_factory=list)
    title: str = ""


@dataclass
class Figure:
    image: ET.Element
    parent: ET.Element
    block: ET.Element
    attribute: str

    @property
    def cover(self):
        return "cover" in self.block.get("class", "").split()


@dataclass
class PageEdits:
    texts: list
    crops: list
    formats: list
    added_blocks: list
    text_order: list
    figure_order: list | None
    block_order: list | None


def is_definition(element):
    return (local_name(element) in {"div", "p", "aside", "section", "blockquote"} and
            "definition" in element.get("class", "").split())


def is_photo_caption(element):
    kind = local_name(element)
    return kind == "figcaption" or (kind in {"p", "div"} and PHOTO_CAPTION_CLASS in element.get("class", "").split())


def block_paragraphs(element):
    if ((is_definition(element) or is_photo_caption(element)) and not (element.text or "").strip() and
            all(local_name(child) == "p" and not (child.tail or "").strip() for child in element)):
        return list(element)
    return []


def block_text(element):
    if paragraphs := block_paragraphs(element):
        return "\n\n".join("".join(child.itertext()) for child in paragraphs)
    return "".join(element.itertext())


def editable_nodes(element):
    if (is_definition(element) or is_photo_caption(element)) and block_text(element).strip():
        return [element]
    if "toc-entry" in element.get("class", "").split():
        return [child for child in element if "".join(child.itertext()).strip()]
    nested = [node for child in element for node in editable_nodes(child)]
    if not nested and local_name(element) in EDITABLE and "".join(element.itertext()).strip():
        return [element]
    return nested


def block_format(element, parent):
    kind, container = local_name(element), local_name(parent)
    if kind == "li" and container in LIST_FORMATS:
        return container
    if container not in FLOW_CONTAINERS:
        return ""
    if is_definition(element):
        return "definition"
    if is_photo_caption(element):
        return "caption"
    if kind in HEADINGS or kind == "pre":
        return kind
    return "p" if kind == "p" or kind == "div" else ""


def section_pages(section, body, number=None):
    pages = {}
    current = None if number is None else Page(section, len(body))
    if current is not None:
        pages[number] = current
    for index, element in enumerate(body):
        marker = re.fullmatch(r"page-(\d+)", element.get("id", ""))
        if number is None and marker and element.get(EPUB_TYPE) == "pagebreak":
            if current is not None:
                current.end = index
            current = pages[int(marker[1])] = Page(section, len(body), start=index)
        elif current is not None:
            texts = editable_nodes(element)
            items = {text: ("text", len(current.texts) + offset) for offset, text in enumerate(texts)}
            if texts:
                parents = {child: parent for parent in element.iter() for child in parent}
                parents[element] = body
                current.texts.extend(texts)
                current.formats.extend(block_format(text, parents[text]) for text in texts)
            for parent in (body, *element.iter()):
                for child in ([element] if parent is body else parent):
                    if child.tag == f"{{{XHTML}}}img" and child.get("src"):
                        items[child] = "figure", len(current.figures)
                        current.figures.append(Figure(child, parent, element, "src"))
                    if child.tag == SVG_IMAGE:
                        attribute = "href" if child.get("href") else XLINK_HREF
                        if child.get(attribute):
                            items[child] = "figure", len(current.figures)
                            current.figures.append(Figure(child, parent, element, attribute))
            current.order.extend(items[node] for node in element.iter() if node in items)
    return pages


def cropbox_regions(source, total):
    """Map CropBox snapshots into the MediaBox preview, including PDF page rotation."""
    try:
        output = subprocess.run(["pdfinfo", "-f", "1", "-l", str(total), "-box", str(source)],
                                check=True, capture_output=True, text=True, errors="replace",
                                env={**os.environ, "LC_ALL": "C"}).stdout
    except (OSError, subprocess.CalledProcessError):
        return {}
    boxes = {}
    for number, name, values in re.findall(r"^Page\s+(\d+)\s+(MediaBox|CropBox|rot):\s*([^\n]+)", output, re.M):
        boxes.setdefault(int(number), {})[name] = tuple(map(float, values.split()))
    regions = {}
    for number, fields in boxes.items():
        if not {"MediaBox", "CropBox"} <= fields.keys():
            continue
        x0, y0, x1, y1 = fields["MediaBox"]
        left, bottom, right, top = fields["CropBox"]
        width, height = x1 - x0, y1 - y0
        turn = fields.get("rot", (0,))[0] % 360
        if turn == 90:
            box, width, height = (bottom - y0, left - x0, top - y0, right - x0), height, width
        elif turn == 180:
            box = (x1 - right, bottom - y0, x1 - left, top - y0)
        elif turn == 270:
            box, width, height = (y1 - top, x1 - right, y1 - bottom, x1 - left), height, width
        else:
            box = (left - x0, y1 - top, right - x0, y1 - bottom)
        if width > 0 and height > 0:
            regions[number] = normalized_box(box, width, height)
    return regions


def preview_box(crop, regions):
    if crop is None:
        return None
    page, (left, top, right, bottom), from_cropbox = crop
    if from_cropbox:
        x0, y0, x1, y1 = regions.get(page, FULL_PAGE)
        left, top, right, bottom = (x0 + left * (x1 - x0), y0 + top * (y1 - y0),
                                     x0 + right * (x1 - x0), y0 + bottom * (y1 - y0))
    box = tuple(max(0, min(1, value)) for value in (left, top, right, bottom))
    return box if box[0] < box[2] and box[1] < box[3] else None


def valid_box(box):
    return (isinstance(box, list) and len(box) == 4 and
            all(type(value) in (int, float) and 0 <= value <= 1 for value in box) and
            box[0] < box[2] and box[1] < box[3])


def read_stored_crop(element, total):
    try:
        page, space, *coordinates = element.get(PDF_CROP_ATTRIBUTE, "").split()
        page = int(page)
        box = tuple(map(float, coordinates))
    except ValueError:
        return None
    if (1 <= page <= total and space in {"crop", "media"} and len(box) == 4 and
            all(map(isfinite, box)) and box[0] < box[2] and box[1] < box[3]):
        return page, box, space == "crop"
    return None


def recognized_paragraphs(result, kind):
    if result is None:
        return ""
    paragraphs = []
    keep_lines = kind in LIST_FORMATS or kind == "pre"
    for paragraph in result.iter():
        if "ocr_par" not in paragraph.get("class", "").split():
            continue
        lines = [" ".join(filter(None, (word_text(word) for word in words_in(line))))
                 for line in paragraph.iter() if line.get("class") in LINE_CLASSES]
        if lines := [line for line in lines if line]:
            paragraphs.append("\n".join(lines) if keep_lines else combine_lines(lines))
    return "\n\n".join(paragraphs)


def replace_text(element, new):
    """Keep inline markup, links and anchors around the unchanged parts of a block."""
    def slots(node):
        if node.text:
            yield node, "text"
        for child in node:
            yield from slots(child)
            if child.tail:
                yield child, "tail"

    nodes = list(slots(element))
    values = [getattr(node, field) for node, field in nodes]
    original = "".join(values)
    ends = list(accumulate(map(len, values)))
    pieces = [[] for _ in values]
    for kind, a, b, c, d in SequenceMatcher(None, original, new).get_opcodes():
        index = bisect_right(ends, a)
        if kind == "equal":
            while a < b:
                end = min(b, ends[index])
                pieces[index].append(new[c:c + end - a])
                c += end - a
                a = end
                index += 1
        elif kind != "delete":
            pieces[min(index, len(pieces) - 1)].append(new[c:d])
    for (node, attribute), parts in zip(nodes, pieces):
        setattr(node, attribute, "".join(parts) or None)
    if "\n" in new and local_name(element) != "pre":
        style = element.get("style", "").rstrip("; ")
        element.set("style", f"{style}; white-space: pre-line" if style else "white-space: pre-line")


def remove_text_block(element, parents):
    def preserve(node):
        return (local_name(node) in EMBEDDED_CONTENT or
                "pagebreak" in node.get(EPUB_TYPE, "").split())

    def clear_text(node):
        if not preserve(node):
            node.text = None
            for child in node:
                clear_text(child)
                child.tail = None

    # A table cell or a block containing media still has a role after its text is removed.
    if local_name(element) in {"td", "th"} or any(preserve(node) for node in element.iter()):
        clear_text(element)
        return

    parent = parents[element]
    identifiers = [node.get("id") for node in element.iter() if node.get("id")]
    if identifiers:
        target = element
        while local_name(parents[target]) not in FLOW_CONTAINERS:
            target = parents[target]
        container = parents[target]
        index = list(container).index(target)
        for offset, identifier in enumerate(identifiers):
            container.insert(index + offset, ET.Element(f"{{{XHTML}}}span", {"id": identifier}))

    index = list(parent).index(element)
    if element.tail:
        if index:
            previous = parent[index - 1]
            previous.tail = (previous.tail or "") + element.tail
        else:
            parent.text = (parent.text or "") + element.tail
    parent.remove(element)


def list_lines(text):
    return [line for line in text.splitlines() if line.strip()]


def flatten_block_paragraphs(element):
    if paragraphs := block_paragraphs(element):
        element.text = None
        for index, paragraph in enumerate(paragraphs):
            paragraph.tag = f"{{{XHTML}}}span"
            paragraph.tail = "\n\n" if index + 1 < len(paragraphs) else None
        if len(paragraphs) > 1:
            style = element.get("style", "").rstrip("; ")
            element.set("style", f"{style}; white-space: pre-line" if style else "white-space: pre-line")


def clear_definition_term(element):
    for parent in element.iter():
        for index, child in enumerate(parent):
            if child.get(DEFINITION_TERM) != "1":
                continue
            text = (child.text or "") + (child.tail or "")
            if index:
                previous = parent[index - 1]
                previous.tail = (previous.tail or "") + text
            else:
                parent.text = (parent.text or "") + text
            parent.remove(child)
            return


def emphasize_definition_term(element):
    while not (element.text or "").strip() and len(element) and local_name(element[0]) in {"p", "span"}:
        element = element[0]
    value = element.text or ""
    match = TERM_PREFIX.match(value.lstrip())
    if not match:
        return
    start = len(value) - len(value.lstrip())
    name = match[0].rstrip()
    if not name or len(name.split()) > 8:
        return
    term = ET.Element(f"{{{XHTML}}}strong", {DEFINITION_TERM: "1"})
    term.text, term.tail = name, value[start + len(name):]
    element.text = value[:start]
    element.insert(0, term)


def set_block_style(element, css_class, rules, enabled):
    classes = [name for name in element.get("class", "").split() if name != css_class]
    block_rules = {rule.strip() for rule in rules.split(";")}
    style = [rule.strip() for rule in element.get("style", "").split(";")
             if rule.strip() and rule.strip() not in block_rules]
    if enabled:
        classes.append(css_class)
        style.append(rules)
    for attribute, value in (("class", " ".join(classes)), ("style", "; ".join(style))):
        if value:
            element.set(attribute, value)
        else:
            element.attrib.pop(attribute, None)


def new_text_blocks(text, kind):
    if not text.strip():
        return []
    if kind == "pre":
        block = ET.Element(f"{{{XHTML}}}pre")
        ET.SubElement(block, f"{{{XHTML}}}code").text = text
        return [block]
    if kind in {"definition", "caption"}:
        block = ET.Element(f"{{{XHTML}}}div" if kind == "definition" else f"{{{XHTML}}}p")
        block.text = text
        if "\n" in text:
            block.set("style", "white-space: pre-line")
        if kind == "definition":
            set_block_style(block, "definition", DEFINITION_STYLE, True)
            emphasize_definition_term(block)
        else:
            set_block_style(block, PHOTO_CAPTION_CLASS, PHOTO_CAPTION_STYLE, True)
        return [block]
    if kind in LIST_FORMATS:
        block = ET.Element(f"{{{XHTML}}}{kind}")
        for line in list_lines(text):
            ET.SubElement(block, f"{{{XHTML}}}li").text = line
        return [block]
    blocks = []
    for line in list_lines(text):
        block = ET.Element(f"{{{XHTML}}}{kind}")
        block.text = line
        blocks.append(block)
    return blocks


def split_list(parent, outer, element):
    """Lift one item while leaving the adjoining items in their original list."""
    items = list(parent)
    index = items.index(element)
    position = list(outer).index(parent)
    following = items[index + 1:]
    if local_name(parent) == "ol" and "reversed" in parent.attrib and not parent.get("start"):
        parent.set("start", str(len(items)))
    tail = parent.tail
    parent.tail = None
    for item in items[index:]:
        parent.remove(item)
    if len(parent) or parent.get("id"):
        position += 1
    else:
        outer.remove(parent)
    outer.insert(position, element)
    if following:
        after = ET.Element(parent.tag, {key: value for key, value in parent.attrib.items() if key != "id"})
        if local_name(parent) == "ol":
            step = -1 if "reversed" in parent.attrib else 1
            start = parent.get("start", str(len(items) if step == -1 else 1))
            value = int(start) if re.fullmatch(r"[+-]?\d+", start) else 1
            for item in items[:index + 1]:
                number = item.get("value", "")
                value = (int(number) if re.fullmatch(r"[+-]?\d+", number) else value) + step
            after.set("start", str(value))
        after.extend(following)
        after.tail = tail
        outer.insert(position + 1, after)
    elif tail:
        element.tail = (element.tail or "") + tail


def format_block(body, element, kind, created_lists):
    parents = {child: parent for parent in body.iter() for child in parent}
    parent = parents[element]
    if is_definition(element) and kind != "definition":
        flatten_block_paragraphs(element)
        clear_definition_term(element)
        set_block_style(element, "definition", DEFINITION_STYLE, False)
    if is_photo_caption(element) and kind != "caption":
        flatten_block_paragraphs(element)
        set_block_style(element, PHOTO_CAPTION_CLASS, PHOTO_CAPTION_STYLE, False)
    if local_name(element) == "li":
        outer = parents[parent]
        split_list(parent, outer, element)
        parent = outer
        element.attrib.pop("value", None)
    if local_name(element) == "pre" and len(element) == 1 and element[0].tag == f"{{{XHTML}}}code":
        code = element[0]
        if not code.attrib:
            element.remove(code)
            element.text = (element.text or "") + (code.text or "")
            element.extend(code)
            if code.tail:
                if len(element):
                    element[-1].tail = (element[-1].tail or "") + code.tail
                else:
                    element.text += code.tail

    if kind == "definition":
        element.tag = f"{{{XHTML}}}div"
        set_block_style(element, "definition", DEFINITION_STYLE, True)
        emphasize_definition_term(element)
    elif kind == "caption":
        element.tag = f"{{{XHTML}}}p"
        set_block_style(element, PHOTO_CAPTION_CLASS, PHOTO_CAPTION_STYLE, True)
    elif kind in LIST_FORMATS:
        lines = list_lines("".join(element.itertext()))
        if lines:
            replace_text(element, lines[0])
        element.tag = f"{{{XHTML}}}li"
        position = list(parent).index(element)
        previous = parent[position - 1] if position else None
        tag = f"{{{XHTML}}}{kind}"
        if previous in created_lists and previous.tag == tag:
            listing = previous
            listing.tail = (listing.tail or "") + (element.tail or "")
        else:
            listing = ET.Element(tag)
            listing.tail = element.tail
            parent.insert(position, listing)
            created_lists.add(listing)
        parent.remove(element)
        element.tail = None
        listing.append(element)
        for line in lines[1:]:
            ET.SubElement(listing, f"{{{XHTML}}}li").text = line
    else:
        element.tag = f"{{{XHTML}}}{kind}"
        if kind == "pre":
            style = re.sub(r"(?:^|;)\s*white-space:\s*pre-line\s*(?=;|$)", "", element.get("style", ""))
            if style:
                element.set("style", style.lstrip("; "))
            else:
                element.attrib.pop("style", None)
            code = ET.Element(f"{{{XHTML}}}code")
            code.text = element.text
            element.text = None
            code.extend(element)
            element[:] = [code]


def package_path(book):
    container = ET.fromstring(book.read("META-INF/container.xml"))
    rootfile = container.find(".//{*}rootfile")
    if rootfile is None or not rootfile.get("full-path"):
        raise ValueError("В EPUB не найден путь к описанию книги.")
    return rootfile.get("full-path")


def package_items(package):
    return {item.get("id"): item for item in package.findall("./{*}manifest/{*}item")}


def read_xhtml(data):
    try:
        return ET.fromstring(data)
    except ET.ParseError as error:
        if "undefined entity" not in str(error):
            raise

    def replace(match):
        number = name2codepoint.get(match[1].decode("ascii"))
        return f"&#{number};".encode("ascii") if number is not None else match[0]

    return ET.fromstring(re.sub(rb"&([A-Za-z][A-Za-z0-9]+);", replace, data))


def navigation_entries(elements, depth=0):
    for element in elements:
        if local_name(element) in {"ol", "ul"}:
            for item in element.findall("{*}li"):
                label = next((child for child in item if local_name(child) in {"a", "span"}), None)
                if label is not None:
                    yield element_text(label), label.get("href"), depth
                yield from navigation_entries(item, depth + 1)


def ncx_entries(parent, depth=0):
    for point in parent.findall("{*}navPoint"):
        content = point.find("{*}content")
        yield point.findtext("./{*}navLabel/{*}text", ""), content.get("src") if content is not None else None, depth
        yield from ncx_entries(point, depth + 1)


def contents_tree(book, package_path, item):
    if item is not None:
        try:
            if target := target_from_href(package_path, item.get("href", "")):
                return target[0], read_xhtml(book.read(target[0]))
        except (KeyError, ValueError, ET.ParseError):
            pass
    return "", None


def image_target(section, figure):
    target = target_from_href(section, figure.image.get(figure.attribute))
    return target[0] if target else None


def remove_figure(body, figure):
    # Keep captions, anchors and text surrounding inline images.
    siblings = list(figure.parent)
    index = siblings.index(figure.image)
    if figure.image.tail:
        if index:
            previous = siblings[index - 1]
            previous.tail = (previous.tail or "") + figure.image.tail
        else:
            figure.parent.text = (figure.parent.text or "") + figure.image.tail
    if figure.image.get("id"):
        anchor = ET.Element(f"{{{XHTML}}}span", {"id": figure.image.get("id")})
        figure.parent.insert(index, anchor)
    figure.parent.remove(figure.image)
    if (figure.block.tag in {f"{{{XHTML}}}figure", "{http://www.w3.org/2000/svg}svg"}
            and not any(el.get("id") for el in figure.block.iter())
            and not "".join(figure.block.itertext()).strip()
            and not any(el.get("src") or el.tag == SVG_IMAGE for el in figure.block.iter())):
        block_index = list(body).index(figure.block)
        if figure.block.tail:
            if block_index:
                previous = body[block_index - 1]
                previous.tail = (previous.tail or "") + figure.block.tail
            else:
                body.text = (body.text or "") + figure.block.tail
        body.remove(figure.block)


def order_texts(texts, added_count):
    return [index for index, value in enumerate(texts) if value is not None] + list(
        range(len(texts), len(texts) + added_count))


def order_blocks(page, texts, added_count, figure_count):
    return ([item for item in page.order if item[0] == "figure" or texts[item[1]] is not None]
            + [("text", index) for index in range(len(texts), len(texts) + added_count)]
            + [("figure", index) for index in range(len(page.figures), figure_count)])


def validated_block_order(order, expected):
    if not isinstance(order, list) or len(order) != len(expected):
        raise ValueError("Некорректный порядок блоков.")
    if any(not isinstance(item, (list, tuple)) or len(item) != 2 or item[0] not in ("text", "figure")
           or type(item[1]) is not int for item in order):
        raise ValueError("Некорректный порядок блоков.")
    order = [tuple(item) for item in order]
    if set(order) != set(expected):
        raise ValueError("Некорректный порядок блоков.")
    return order


def validate_order(order, expected):
    if (not isinstance(order, list) or len(order) != len(expected) or
            any(type(index) is not int for index in order) or set(order) != set(expected)):
        raise ValueError("Некорректный порядок блоков.")


def xhtml_element(tag, *children, **attributes):
    element = ET.Element(f"{{{XHTML}}}{tag}", attributes)
    element.extend(children)
    return element


def text_at_slot(element, old_parent, parent, old_slot):
    """Keep the original block and make it valid in the destination container."""
    kind, source, destination = local_name(element), local_name(old_parent), local_name(parent)
    if kind == "li" and source in LIST_FORMATS and source != destination:
        element = xhtml_element(source, element)
    elif kind in {"dt", "dd"} and destination != "dl":
        element = xhtml_element("dl", element)
    elif kind == "figcaption" and old_parent is not parent:
        element.tag = f"{{{XHTML}}}p"
        set_block_style(element, PHOTO_CAPTION_CLASS, PHOTO_CAPTION_STYLE, True)
    elif kind in {"td", "th", "caption"} and destination != source:
        element.tag = f"{{{XHTML}}}div"
        for attribute in ("colspan", "rowspan", "headers", "scope"):
            element.attrib.pop(attribute, None)

    kind = local_name(element)
    if destination in LIST_FORMATS and kind != "li":
        return xhtml_element("li", element, style="list-style-type: none")
    if destination == "dl" and kind not in {"dt", "dd"}:
        return xhtml_element("dd", element)
    if destination == "tr" and kind not in {"td", "th"}:
        return xhtml_element(local_name(old_slot), element, **{
            key: value for key, value in old_slot.attrib.items() if key in {"rowspan", "colspan"}
        })
    if destination == "table" and kind != "caption":
        return xhtml_element("caption", element)
    if destination in {"p", "span", "a"} and kind in (HEADINGS | {"p", "pre", "div", "ol", "ul", "dl", "figure"}):
        parent.tag = f"{{{XHTML}}}div"
    return element


def reorder_text_blocks(body, desired, preserve_captions=True):
    members = set(desired)
    current = [node for node in body.iter() if node in members]
    if current == desired:
        return
    captions = [node for node in current if preserve_captions and local_name(node) in {"caption", "figcaption"}]
    if captions != [node for node in desired if node in captions]:
        captions = []
    keep = set(captions)
    old_start = new_start = 0
    for boundary in [*captions, None]:
        old_end = current.index(boundary) if boundary is not None else len(current)
        new_end = desired.index(boundary) if boundary is not None else len(desired)
        matcher = SequenceMatcher(None, current[old_start:old_end], desired[new_start:new_end], autojunk=False)
        for start, _, size in matcher.get_matching_blocks():
            keep.update(current[old_start + start:old_start + start + size])
        old_start, new_start = old_end + 1, new_end + 1

    first = next(node for node in desired if node in keep)
    previous = None
    for node in desired:
        if node not in keep:
            parents = {child: parent for parent in body.iter() for child in parent}
            old_parent = parents[node]
            anchor = previous if previous is not None else first
            parent = parents[anchor]
            # A caption is a reference point for the whole figure or table when moving another block.
            if old_parent is not parent and local_name(anchor) in {"caption", "figcaption"}:
                anchor, parent = parent, parents[parent]
            position = list(old_parent).index(node)
            if node.tail:
                if position:
                    old_parent[position - 1].tail = (old_parent[position - 1].tail or "") + node.tail
                else:
                    old_parent.text = (old_parent.text or "") + node.tail
                node.tail = None
            old_parent.remove(node)
            position = list(parent).index(anchor) + (previous is not None)
            parent.insert(position, text_at_slot(node, old_parent, parent, anchor))
        previous = node


def reorder_mixed_blocks(body, blocks):
    desired = [node for _, node in blocks]
    positions = {node: index for index, node in enumerate(desired)}
    if [node for node in body.iter() if node in positions] == desired:
        return

    parents = {child: parent for parent in body.iter() for child in parent}

    def ancestors(node):
        while (node := parents[node]) is not body:
            yield node

    units = {}
    for kind, image in blocks:
        if kind != "figure" or image in units:
            continue
        ancestors_of_image = list(ancestors(image))
        root = next((node for node in ancestors_of_image if local_name(node) == "figure"), None)
        if root is None:
            root = next((node for node in ancestors_of_image if local_name(node) in {"svg", "p"}), None)
        if root is None or any(parent in positions for parent in ancestors(root)):
            continue
        owned = [node for node in root.iter() if node in positions]
        if local_name(root) == "svg" or (
                root not in positions and all(positions[b] == positions[a] + 1 for a, b in zip(owned, owned[1:]))
                and not any(node in units for node in owned)):
            units.update((node, root) for node in owned)

    # Separate illustrations from enclosing text or captions when they have independent destinations.
    split_figures = set()
    for kind, image in blocks:
        if kind != "figure" or image in units:
            continue
        graphic = next((node for node in ancestors(image) if local_name(node) == "svg"), image)
        containers = [node for node in ancestors(graphic) if node in positions or local_name(node) == "figure"]
        if not containers:
            units.update((node, graphic) for node in graphic.iter() if node in positions)
            continue
        host = containers[-1]
        split_figures.update(node for node in containers if local_name(node) == "figure")
        parent = parents[graphic]
        offset = list(parent).index(graphic)
        if graphic.tail:
            if offset:
                parent[offset - 1].tail = (parent[offset - 1].tail or "") + graphic.tail
            else:
                parent.text = (parent.text or "") + graphic.tail
            graphic.tail = None
        parent.remove(graphic)
        outer = parents[host]
        unit = xhtml_element("figure", graphic)
        outer.insert(list(outer).index(host) + 1, text_at_slot(unit, parent, outer, host))
        units.update((node, unit) for node in graphic.iter() if node in positions)

    reorder_text_blocks(body, list(dict.fromkeys(units.get(node, node) for node in desired)), preserve_captions=False)
    for figure in split_figures:
        if len(figure) == 0 and not (figure.text or "").strip():
            remove_text_block(figure, parents)


def reorder_slots(body, desired):
    """Permute occupied image slots, leaving the other content and slot tails in place."""
    members = set(desired)
    slots = [node for node in body.iter() if node in members]
    if slots == desired:
        return True
    if len(slots) != len(desired):
        return False
    parents = {child: parent for parent in body.iter() for child in parent}
    for element in slots:
        ancestor = parents[element]
        while ancestor is not body:
            if ancestor in members:
                return False
            ancestor = parents[ancestor]
    markers = []
    for element in slots:
        parent = parents[element]
        position = list(parent).index(element)
        marker = ET.Element("review-slot")
        marker.tail, element.tail = element.tail, None
        parent[position] = marker
        markers.append((parent, marker))
    for (parent, marker), element in zip(markers, desired):
        element.tail = marker.tail
        parent[list(parent).index(marker)] = element
    return True


def reorder_figures(body, images):
    parents = {child: parent for parent in body.iter() for child in parent}
    roots = []
    for image in images:
        root = image
        while root is not body and local_name(root) not in {"figure", "svg"}:
            root = parents[root]
        roots.append(image if root is body else root)
    if (len(set(roots)) == len(roots) and all(local_name(parents[root]) in FLOW_CONTAINERS for root in roots)
            and reorder_slots(body, roots)):
        return
    if all(image.tag == f"{{{XHTML}}}img" for image in images):
        reorder_slots(body, images)
    else:
        # An SVG image node stays in its SVG coordinate space. Move whole SVGs where possible.
        unique_roots = list(dict.fromkeys(root if local_name(root) == "svg" else image
                                          for root, image in zip(roots, images)))
        reorder_slots(body, unique_roots)


def attach_photo_captions(body, captions):
    if not captions:
        return
    parents = {child: parent for parent in body.iter() for child in parent}
    for caption in captions:
        if local_name(caption) == "figcaption":
            continue
        parent = parents[caption]
        index = list(parent).index(caption)
        if not index:
            continue
        figure = parent[index - 1]
        if (local_name(figure) != "figure" or (figure.tail or "").strip()
                or figure.find(f"{{{XHTML}}}figcaption") is not None
                or not any(node.tag in {f"{{{XHTML}}}img", SVG_IMAGE} for node in figure.iter())):
            continue
        parent.remove(caption)
        caption.tag = f"{{{XHTML}}}figcaption"
        figure.tail = (figure.tail or "") + (caption.tail or "")
        caption.tail = None
        figure.append(caption)


READER_TAGS = HEADINGS | {
    "p", "div", "span", "b", "strong", "i", "em", "u", "s", "sup", "sub", "small",
    "pre", "code", "blockquote", "ul", "ol", "li", "dl", "dt", "dd", "table", "caption",
    "thead", "tbody", "tfoot", "tr", "th", "td", "br", "hr",
}
READER_STYLES = {"text-align", "font-weight", "font-style", "font-size", "text-indent", "white-space",
                 "list-style-type", "margin-left", "margin-right", "direction"}


def reader_markup(element, width, image_url):
    """Render the ebook's page structure using Qt's supported rich text tags and local assets."""
    kind = local_name(element)
    if kind in {"script", "style", "iframe", "object", "embed", "audio", "video"}:
        return ""
    if kind in {"img", "image"}:
        href = element.get("src") or element.get("href") or element.get(XLINK_HREF)
        url = image_url(href) if href else ""
        if not url:
            return escape(element.get("alt", ""))
        declared = re.search(r"(?:^|;)\s*width:\s*(\d{1,6}(?:\.\d{1,6})?)\s*(%|px)", element.get("style", ""))
        size = width
        if declared:
            amount = float(declared[1])
            size = max(1, min(width, int(width * amount / 100 if declared[2] == "%" else amount)))
        elif re.fullmatch(r"[0-9]{1,6}", element.get("width", "")):
            size = max(1, min(width, int(element.get("width"))))
        return f'<img src="{escape(url, quote=True)}" width="{size}" />'
    if kind in {"br", "hr"}:
        return f"<{kind} />"

    inner = escape(element.text or "") + "".join(
        reader_markup(child, width, image_url) + escape(child.tail or "") for child in element)
    if kind == "figure":
        return f'<div align="center">{inner}</div>'
    if is_photo_caption(element):
        return f'<p align="center" style="font-size: small; white-space: pre-line"><em>{inner}</em></p>'
    if is_definition(element):
        return ('<table width="100%" cellspacing="0" cellpadding="10" style="border: 3px double #333333">'
                f'<tr><td><div style="white-space: pre-line">{inner}</div></td></tr></table>')
    if kind not in READER_TAGS:
        return inner
    attributes = ""
    styles = []
    for rule in element.get("style", "").split(";"):
        key, _, value = rule.partition(":")
        key, value = key.strip().lower(), value.strip()
        if key in READER_STYLES and re.fullmatch(r"[\w #.,%+-]{1,60}", value):
            styles.append(f"{key}: {value}")
    if "centered-text" in element.get("class", "").split():
        styles.append("text-align: center")
    if styles:
        attributes += f' style="{escape("; ".join(styles), quote=True)}"'
    for key in ("start", "colspan", "rowspan"):
        if re.fullmatch(r"-?\d{1,6}", value := element.get(key, "")):
            attributes += f' {key}="{value}"'
    return f"<{kind}{attributes}>{inner}</{kind}>"


def reader_svg(data):
    svg = read_xhtml(data)
    if local_name(svg) != "svg":
        raise ValueError("Некорректная иллюстрация SVG.")
    for element in svg.iter():
        for child in list(element):
            if local_name(child) in {"script", "style", "foreignObject"}:
                element.remove(child)
        for key, value in list(element.attrib.items()):
            name = key.rsplit("}", 1)[-1].lower()
            urls = re.findall(r"url\s*\(\s*['\"]?([^)'\"]*)", value, re.IGNORECASE)
            if (name.startswith("on") or name == "base"
                    or (name in {"href", "src"} and not value.startswith(
                        ("#", "data:image/png;base64,", "data:image/jpeg;base64,", "data:image/gif;base64,")))
                    or any(not url.startswith("#") for url in urls)):
                del element.attrib[key]
    return ET.tostring(svg)


class Draft:
    def __init__(self, source, data, crops, work, pdf_pages=0):
        self.source = source
        self.data = data
        self.work = work
        self.pages = {}
        self.edits = {}
        self.dimensions = {}
        self.preview = None
        self.previews = OrderedDict()
        self.pending_previews = {}
        self.reader_assets = None
        self.references = Counter()
        self.crops = {}
        self.pdf_pages = pdf_pages
        self.existing = crops is None
        self.mode = "pages"
        self.reference_pages = {}
        self.thumbnail_pages = OrderedDict()
        self.thumbnail_names = count()
        with ZipFile(BytesIO(data)) as book:
            self.package = package_path(book)
            package = ET.fromstring(book.read(self.package))
            self.language = package.findtext("./{*}metadata/{*}language", "").strip().lower().split("-")[0]
            self.ocr_engines = {}
            if self.existing:
                bodies = self.index_existing(book, package)
            else:
                bodies = {}
                directory = posixpath.dirname(self.package)
                for name, boxes in crops.items():
                    section = posixpath.join(directory, name)
                    body = read_xhtml(book.read(section)).find(f"{{{XHTML}}}body")
                    bodies[section] = body
                    figures = list(body.iter(f"{{{XHTML}}}img"))
                    self.crops.update(zip(figures, boxes, strict=True))
                    self.pages.update(section_pages(section, body))
                self.pdf_pages = len(self.pages)
            self.contents = self.index_contents(book, package, bodies)
        if not self.pages:
            raise ValueError("В EPUB нет доступных для редактирования разделов.")
        if self.existing:
            for page in self.pages.values():
                for figure in page.figures:
                    if origin := read_stored_crop(figure.image, self.pdf_pages):
                        self.crops[figure.image] = origin
        self.illustrated_pages = {number for number, page in self.pages.items() if page.figures}
        self.references.update(image_target(page.section, figure)
                               for page in self.pages.values() for figure in page.figures)
        self.regions = cropbox_regions(source, self.pdf_pages) if any(
            crop and crop[2] for crop in self.crops.values()) else {}

    def index_existing(self, book, package):
        manifest = package_items(package)
        sections = {}
        for ref in package.findall("./{*}spine/{*}itemref"):
            item = manifest.get(ref.get("idref"))
            if item is None or item.get("media-type") not in {"application/xhtml+xml", "text/html"}:
                continue
            target = target_from_href(self.package, item.get("href", ""))
            if not target or target[0] in sections:
                continue
            tree = read_xhtml(book.read(target[0]))
            body = tree.find(f"{{{XHTML}}}body")
            if body is not None:
                title = next(("".join(el.itertext()).strip() for el in body.iter()
                              if local_name(el) in HEADINGS and "".join(el.itertext()).strip()), None)
                if title is None:
                    title = tree.findtext(f"{{{XHTML}}}head/{{{XHTML}}}title", "").strip()
                sections[target[0]] = body, title
        indexed = [page for section, (body, _) in sections.items()
                   for page in section_pages(section, body).items()]
        if [number for number, _ in indexed] == list(range(1, self.pdf_pages + 1)):
            self.pages.update(indexed)
        else:
            self.mode = "sections"
            for number, (section, (body, title)) in enumerate(sections.items(), 1):
                page = section_pages(section, body, number)[number]
                page.title = title or Path(section).stem
                self.pages[number] = page
        return {section: body for section, (body, _) in sections.items()}

    def index_contents(self, book, package, bodies):
        manifest = package_items(package)
        nav_item = next((item for item in manifest.values() if "nav" in item.get("properties", "").split()), None)
        nav_path, nav_tree = contents_tree(book, self.package, nav_item)
        navs = {} if nav_tree is None else {
            kind: node for node in nav_tree.iter() if local_name(node) == "nav"
            for kind in node.get(EPUB_TYPE, "").split()
        }
        spine = package.find("{*}spine")
        ncx_item = manifest.get(spine.get("toc")) if spine is not None else None
        if ncx_item is None:
            ncx_item = next((item for item in manifest.values() if
                             item.get("media-type") == "application/x-dtbncx+xml"), None)
        ncx_path, ncx_tree = contents_tree(book, self.package, ncx_item)

        def linked_target(path, href):
            try:
                return target_from_href(path, href) if href else None
            except ValueError:
                return None

        page_labels = {}
        if self.mode == "sections":
            page_list = ncx_tree.find("{*}pageList") if ncx_tree is not None else None
            if page_list is not None:
                for entry in page_list.findall("{*}pageTarget"):
                    content = entry.find("{*}content")
                    label = entry.findtext("./{*}navLabel/{*}text", "").strip() or entry.get("value", "").strip()
                    if content is not None and label and (target := linked_target(ncx_path, content.get("src"))):
                        page_labels[target] = label
            if (page_list := navs.get("page-list")) is not None:
                for link in page_list.iter(f"{{{XHTML}}}a"):
                    if (label := element_text(link)) and (target := linked_target(nav_path, link.get("href"))):
                        page_labels[target] = label

        targets = {}
        headings = []
        for number, page in self.pages.items():
            body = bodies[page.section]
            root = page.section, ""
            body_id = page.section, body.get("id")
            blocks = {element: index for index, element in enumerate(page.texts)}
            block_labels = {}
            next_block = 0
            label = str(number) if self.mode == "pages" else page_labels.get(body_id, page_labels.get(root, ""))

            def index_element(element, block=None):
                nonlocal next_block, label
                identifier = element.get("id") or (element.get("name") if local_name(element) == "a" else None)
                target = page.section, identifier
                if self.mode == "sections":
                    if target in page_labels:
                        label = page_labels[target]
                    elif ("pagebreak" in element.get(EPUB_TYPE, "").split() or
                          "doc-pagebreak" in element.get("role", "").split()):
                        marker = re.fullmatch(r"page-(\d+)", identifier or "")
                        label = (element.get("aria-label") or element.get("title") or element_text(element)
                                 or (marker[1] if marker else "")).strip()
                if element in blocks:
                    block = blocks[element]
                    block_labels[block] = label
                    next_block = block + 1
                if identifier:
                    position = block if block is not None else min(next_block, len(blocks) - 1)
                    targets.setdefault(target, (number, position, label))
                for child in element:
                    index_element(child, block)

            for element in body[page.start:page.end]:
                index_element(element)
            start_label = page_labels.get(root, block_labels.get(0, label))
            targets.setdefault(root, (number, -1, start_label))
            if body_id[1]:
                targets.setdefault(body_id, (number, -1, page_labels.get(body_id, start_label)))
            page_headings = [
                {"title": element_text(element), "depth": max(0, int(local_name(element)[1:]) - 2),
                 "page": number, "block": index, "pageLabel": block_labels[index]}
                for index, element in enumerate(page.texts) if local_name(element) in HEADINGS
            ]
            headings.extend(page_headings or (
                [{"title": page.title, "depth": 0, "page": number, "block": -1, "pageLabel": start_label}]
                if page.title else []))

        def resolve(path, entries):
            result = []
            for title, href, depth in entries:
                title = " ".join(title.split())
                if not title:
                    continue
                page, block, label = targets.get(linked_target(path, href), (0, -1, ""))
                result.append({"title": title, "depth": depth, "page": page, "block": block, "pageLabel": label})
            return result if any(entry["page"] for entry in result) else []

        if (nav := navs.get("toc")) is not None and (contents := resolve(nav_path, navigation_entries(nav))):
            return contents
        if ncx_tree is not None and (nav := ncx_tree.find("{*}navMap")) is not None:
            if contents := resolve(ncx_path, ncx_entries(nav)):
                return contents
        return headings

    def originals(self, page):
        return [block_text(element) for element in page.texts]

    def render_preview(self, reference):
        path = self.work / f"page-{reference}.png"
        try:
            data = snapshot(self.source, reference, path, PREVIEW_OPTIONS)
            return path, struct.unpack(">II", data[16:24])
        except PREVIEW_ERRORS:
            path.unlink(missing_ok=True)
            raise

    def cache_preview(self, reference, rendered):
        self.previews[reference], self.dimensions[reference] = rendered
        if len(self.previews) > REVIEW_CACHE_PAGES:
            _, path = self.previews.popitem(last=False)
            path.unlink(missing_ok=True)

    def preview_for(self, reference):
        if (future := self.pending_previews.pop(reference, None)) is not None:
            try:
                self.cache_preview(reference, future.result())
            except PREVIEW_ERRORS:
                # The normal page request can retry a failed prefetch.
                pass
        if reference not in self.previews:
            self.cache_preview(reference, self.render_preview(reference))
        self.previews.move_to_end(reference)
        return self.previews[reference]

    def prefetch_previews(self, references, executor):
        for reference, future in list(self.pending_previews.items()):
            if reference in references:
                continue
            if future.cancel():
                del self.pending_previews[reference]
            elif future.done():
                del self.pending_previews[reference]
                try:
                    path, _ = future.result()
                    path.unlink(missing_ok=True)
                except PREVIEW_ERRORS:
                    pass
        for reference in references:
            if reference not in self.previews and reference not in self.pending_previews:
                self.pending_previews[reference] = executor.submit(self.render_preview, reference)

    def prefetch_illustrations(self, number, executor):
        if self.mode == "pages":
            references = sorted(page for page in self.illustrated_pages if page > number)
        else:
            references = sorted({crop[0] for crop in self.crops.values() if crop and
                                 crop[0] > self.reference_pages[number]})
        self.prefetch_previews(references[:PREFETCH_ILLUSTRATED_PAGES], executor)

    def figure_thumbnail(self, book, target, number):
        thumbnails = self.thumbnail_pages[number]
        if target is None or target in thumbnails:
            return thumbnails.get(target, "")
        suffix = Path(target).suffix.lower()
        if suffix not in {".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".bmp", ".tif", ".tiff", ".avif"}:
            return ""
        if target not in book.NameToInfo:
            return ""
        path = self.work / f"illustration-{next(self.thumbnail_names)}{suffix}"
        path.write_bytes(book.read(target))
        thumbnails[target] = str(path)
        return str(path)

    def crop_thumbnail(self, edit, reference, number):
        if not edit.get("box") or edit["pdfPage"] == reference:
            return ""
        thumbnails = self.thumbnail_pages[number]
        key = edit["pdfPage"], tuple(edit["box"])
        if key not in thumbnails:
            name = f"crop-preview-{next(self.thumbnail_names)}.png"
            path = self.work / name
            try:
                path.write_bytes(self.render_crop(edit["pdfPage"], "thumbnail-render.png", edit["box"]))
            except (OSError, subprocess.CalledProcessError):
                return ""
            thumbnails[key] = str(path)
        return thumbnails[key]

    def describe(self, number, reference=None):
        page = self.pages[number]
        reference = reference or self.reference_pages.get(number, number if self.mode == "pages" else 1)
        changes = self.edits.get(number)
        texts = changes.texts if changes else self.originals(page)
        crops = changes.crops if changes else [None] * len(page.figures)
        self.reference_pages[number] = reference
        problem = ""
        self.preview = None
        try:
            self.preview = self.preview_for(reference)
        except PREVIEW_ERRORS as error:
            problem = str(error)

        if crops:
            self.thumbnail_pages.setdefault(number, {})
            self.thumbnail_pages.move_to_end(number)
            if len(self.thumbnail_pages) > REVIEW_CACHE_PAGES:
                _, thumbnails = self.thumbnail_pages.popitem(last=False)
                for path in thumbnails.values():
                    Path(path).unlink(missing_ok=True)
        figures = []
        with ZipFile(BytesIO(self.data)) as book:
            for index, figure in enumerate(page.figures):
                origin = self.crops.get(figure.image)
                edit = crops[index] or {}
                thumbnail = self.figure_thumbnail(book, image_target(page.section, figure), number)
                figures.append({"label": figure.image.get("alt", ""), "original": preview_box(origin, self.regions),
                                "originalPage": origin[0] if origin else 0,
                                "thumbnail": thumbnail, "cropThumbnail": self.crop_thumbnail(edit, reference, number),
                                "crop": edit.get("box"), "cropPage": edit.get("pdfPage", 0),
                                "removed": edit.get("remove", False)})
        for crop in crops[len(page.figures):]:
            figures.append({"added": True, "crop": crop["box"], "cropPage": crop["pdfPage"],
                            "after": crop.get("after", -1),
                            "cropThumbnail": self.crop_thumbnail(crop, reference, number)})

        width, height = self.dimensions.get(reference, (0, 0)) if self.preview else (0, 0)
        return {
            "page": number, "pages": len(self.pages), "pdfPage": reference, "pdfPages": self.pdf_pages,
            "previousIllustrated": max((page for page in self.illustrated_pages if page < number), default=0),
            "nextIllustrated": min((page for page in self.illustrated_pages if page > number), default=0),
            "sections": [entry.title for entry in self.pages.values()] if self.mode == "sections" else [],
            "contents": self.contents,
            "preview": str(self.preview or ""), "previewError": problem,
            "previewWidth": width, "previewHeight": height,
            "texts": texts, "formats": changes.formats if changes else page.formats,
            "addedBlocks": changes.added_blocks if changes else [],
            "textOrder": changes.text_order if changes else order_texts(texts, 0),
            "figureOrder": changes.figure_order if changes else None,
            "blockOrder": (changes.block_order if changes and changes.block_order is not None else
                           order_blocks(page, texts, len(changes.added_blocks) if changes else 0, len(figures))),
            "figures": figures, "existing": self.existing,
        }

    def update(self, number, texts, crops, added_blocks, formats=None, text_order=None, figure_order=None,
               block_order=None):
        page = self.pages[number]
        if len(texts) != len(page.texts) or len(crops) < len(page.figures):
            raise ValueError("Данные правок не соответствуют открытому разделу.")
        if (not isinstance(added_blocks, list) or
                any(not isinstance(block, dict) for block in added_blocks)):
            raise ValueError("Некорректные данные новых текстовых блоков.")
        expected = order_texts(texts, len(added_blocks))
        natural_order = order_blocks(page, texts, len(added_blocks), len(crops))
        if block_order is not None:
            block_order = validated_block_order(block_order, natural_order)
        if text_order is None:
            text_order = expected
        validate_order(text_order, expected)
        if figure_order is not None:
            validate_order(figure_order, range(len(crops)))
        # A null edit removes the original block while keeping its index for illustration placement.
        values = [value for value in texts if value is not None] + [block.get("text") for block in added_blocks]
        if any(not isinstance(value, str) or INVALID_XML.search(value) for value in values):
            raise ValueError("Текст содержит недопустимые символы.")
        if formats is None:
            formats = page.formats
        if (not isinstance(formats, list) or len(formats) != len(page.formats) or
                any(not isinstance(kind, str) or kind not in TEXT_FORMATS
                    for kind in (block.get("format") for block in added_blocks)) or
                any(not isinstance(value, str) or (value != original and (not original or value not in TEXT_FORMATS))
                    for value, original in zip(formats, page.formats))):
            raise ValueError("Неподдерживаемый формат текстового блока.")
        changes = []
        for index, edit in enumerate(crops):
            new = index >= len(page.figures)
            if not new and edit is None:
                changes.append(None)
                continue
            if isinstance(edit, list):
                edit = {"box": edit, "pdfPage": self.reference_pages[number]}
            if not isinstance(edit, dict):
                raise ValueError("Некорректные данные иллюстрации.")
            removed = not new and edit.get("remove") is True
            box, reference, after = edit.get("box"), edit.get("pdfPage"), edit.get("after", -1)
            if removed and box is None:
                changes.append({"remove": True})
                continue
            if (not valid_box(box) or type(reference) is not int or
                    reference not in self.dimensions or type(after) is not int or not -1 <= after < len(texts)):
                raise ValueError("Границы иллюстрации должны находиться внутри открытой страницы PDF.")
            origin = self.crops.get(page.figures[index].image) if not new else None
            if origin and reference == origin[0] and tuple(box) == preview_box(origin, self.regions):
                changes.append({"remove": True} if removed else None)
            else:
                changes.append({"box": box, "pdfPage": reference, "after": after, "remove": removed})

        if any(not (edit and edit.get("remove")) for edit in changes):
            self.illustrated_pages.add(number)
        else:
            self.illustrated_pages.discard(number)
        if (texts == self.originals(page) and formats == page.formats and not any(changes)
                and not added_blocks and text_order == expected
                and (block_order is None or block_order == natural_order)
                and (figure_order is None or figure_order == list(range(len(crops))))):
            self.edits.pop(number, None)
        else:
            self.edits[number] = PageEdits(texts, changes, formats, added_blocks, text_order, figure_order, block_order)

    def render_crop(self, reference, name, box):
        width, height = self.dimensions[reference]
        left, top = floor(box[0] * width), floor(box[1] * height)
        right, bottom = ceil(box[2] * width), ceil(box[3] * height)
        options = [*PREVIEW_OPTIONS, "-x", str(left), "-y", str(top),
                   "-W", str(right - left), "-H", str(bottom - top)]
        path = self.work / name
        try:
            return snapshot(self.source, reference, path, options)
        finally:
            path.unlink(missing_ok=True)

    def recognize_selection(self, number, box, language, books, report, kind="p"):
        reference = self.reference_pages[number]
        if not self.preview or not valid_box(box) or reference not in self.dimensions:
            raise ValueError("Выделите область внутри открытой страницы PDF.")
        if not isinstance(language, str) or language not in {"", "ru", "en"}:
            raise ValueError("Выберите язык распознавания.")
        if not isinstance(kind, str) or kind not in TEXT_FORMATS:
            raise ValueError("Неподдерживаемый формат текстового блока.")
        if not language:
            text = " ".join(self.originals(self.pages[number])).casefold()
            cyrillic = sum("а" <= char <= "я" or char == "ё" for char in text)
            latin = sum("a" <= char <= "z" for char in text)
            language = "ru" if self.language in {"ru", "rus"} or cyrillic > latin else "en"
        if language not in self.ocr_engines:
            work = self.work / f"ocr-{language}"
            work.mkdir(exist_ok=True)
            engine = find_engine(books, language, work, download=True, report=report)
            if engine is None:
                model = "rus" if language == "ru" else "eng"
                raise ValueError(f"Для распознавания нужен Tesseract с языковой моделью {model}.")
            engine[engine.index("--psm") + 1] = "6"
            self.ocr_engines[language] = engine
        data = self.render_crop(reference, "ocr-selection.png", box)
        try:
            recognized = recognized_paragraphs(run_ocr(self.ocr_engines[language], data), kind)
        except subprocess.TimeoutExpired as error:
            raise ValueError("Распознавание выделенной области заняло слишком много времени.") from error
        if not recognized:
            raise ValueError("В выбранной области не удалось распознать текст.")
        return recognized

    def apply_page_edits(self, body, page, changes, add_image):
        crops = changes.crops
        boundary = body[page.end] if page.end < len(body) else None
        for element, value in zip(page.texts, changes.texts):
            if value is not None and block_text(element) != value:
                definition = is_definition(element)
                if definition or is_photo_caption(element):
                    flatten_block_paragraphs(element)
                if definition:
                    clear_definition_term(element)
                replace_text(element, value)
                if definition:
                    emphasize_definition_term(element)

        # A newly added block can contain several XHTML elements. Move them together.
        moving_text = (changes.block_order is None
                       and changes.text_order != order_texts(changes.texts, len(changes.added_blocks)))
        moving_mixed = (changes.block_order is not None and
                        changes.block_order != order_blocks(page, changes.texts, len(changes.added_blocks), len(crops)))
        group_added = moving_text or moving_mixed
        added = []
        captions = []
        end = page.end
        for block in changes.added_blocks:
            nodes = new_text_blocks(block["text"], block["format"])
            if block["format"] == "caption":
                captions.extend(nodes)
            if group_added:
                wrapper = xhtml_element("div", *nodes) if nodes else None
                added.append(wrapper)
                nodes = [wrapper] if wrapper is not None else []
            for node in nodes:
                body.insert(end, node)
                end += 1
        if moving_text:
            nodes = [*page.texts, *added]
            reorder_text_blocks(body, [nodes[index] for index in changes.text_order if nodes[index] is not None])

        parents = {child: parent for parent in body.iter() for child in parent}
        insertions = {}
        images = [figure.image for figure in page.figures]
        for index, edit in enumerate(crops[len(page.figures):], len(page.figures)):
            target = add_image(index, edit, False)
            image = xhtml_element("img", src=relative_href(page.section, (target, "")), alt="",
                                  style="max-width: 100%; height: auto;")
            image.set(PDF_CROP_ATTRIBUTE, stored_crop(edit["pdfPage"], edit["box"]))
            images.append(image)
            parent = body
            position = list(body).index(boundary) if boundary is not None else len(body)
            if changes.block_order is None and edit["after"] >= 0:
                anchor = page.texts[edit["after"]]
                while local_name(parents[anchor]) not in FLOW_CONTAINERS:
                    anchor = parents[anchor]
                parent = parents[anchor]
                position = list(parent).index(anchor) + 1
            insertions.setdefault(parent, []).append((position, xhtml_element("figure", image)))
        for parent, entries in insertions.items():
            for position, element in sorted(reversed(entries), key=lambda item: item[0], reverse=True):
                parent.insert(position, element)

        replaced = []
        for index, (figure, edit) in enumerate(zip(page.figures, crops)):
            if edit is None:
                continue
            cover = figure.cover and not self.existing
            replaced.append((image_target(page.section, figure), cover))
            if edit.get("remove"):
                remove_figure(body, figure)
                images[index] = None
            else:
                target = add_image(index, edit, cover)
                figure.image.set(figure.attribute, relative_href(page.section, (target, "")))
                if figure.image.tag == f"{{{XHTML}}}img":
                    figure.image.set(PDF_CROP_ATTRIBUTE, stored_crop(edit["pdfPage"], edit["box"]))
                if figure.image.get("style", "").startswith("width:") and not self.existing:
                    box = edit["box"]
                    size = min(100, max(10, round((box[2] - box[0]) * 130)))
                    figure.image.set("style", f"width: {size}%")
        if None in changes.texts:
            parents = {child: parent for parent in body.iter() for child in parent}
            for element, value in zip(page.texts, changes.texts):
                if value is None:
                    remove_text_block(element, parents)
        if moving_mixed:
            nodes = {"text": [*page.texts, *added], "figure": images}
            ordered = [(kind, nodes[kind][index]) for kind, index in changes.block_order if nodes[kind][index] is not None]
            reorder_mixed_blocks(body, ordered)
        if group_added:
            parents = {child: parent for parent in body.iter() for child in parent}
            for wrapper in added:
                if wrapper is not None:
                    parent = parents[wrapper]
                    position = list(parent).index(wrapper)
                    wrapper[-1].tail = wrapper.tail
                    parent[position:position + 1] = list(wrapper)
        created_lists = set()
        for element, value, kind, before in zip(page.texts, changes.texts, changes.formats, page.formats):
            if value is not None and kind != before:
                format_block(body, element, kind, created_lists)
            if value is not None and kind == "caption":
                captions.append(element)
        if changes.block_order is None and changes.figure_order is not None:
            reorder_figures(body, [images[index] for index in changes.figure_order if images[index] is not None])
        attach_photo_captions(body, captions)
        return replaced

    def reader_preview(self, number, width):
        if type(width) is not int or not 120 <= width <= 1200:
            raise ValueError("Некорректный размер предпросмотра EPUB.")
        if self.reader_assets is not None:
            shutil.rmtree(self.reader_assets)
            self.reader_assets = None
        work = self.reader_assets = Path(mkdtemp(prefix="reader-", dir=self.work))
        section = self.pages[number].section
        with ZipFile(BytesIO(self.data)) as book:
            tree = read_xhtml(book.read(section))
            body = tree.find(f"{{{XHTML}}}body")
            pages = section_pages(section, body, number if self.mode == "sections" else None)
            page = pages[number]
            first = body[page.start] if self.mode == "pages" else None
            last = body[page.end] if page.end < len(body) else None
            assets = {}

            def add_image(index, edit, _cover):
                target = posixpath.join(posixpath.dirname(section), f"review-preview-{index}.png")
                while target in book.NameToInfo or target in assets:
                    target = target.removesuffix(".png") + "-crop.png"
                assets[target] = self.render_crop(edit["pdfPage"], "reader-crop.png", edit["box"])
                return target

            if number in self.edits:
                self.apply_page_edits(body, page, self.edits[number], add_image)
            children = list(body)
            start = children.index(first) + 1 if first is not None else 0
            stop = children.index(last) if last is not None else len(children)

            def image_url(href):
                try:
                    path = target_from_href(section, href)
                except ValueError:
                    return ""
                if not path:
                    return ""
                target = path[0]
                suffix = Path(target).suffix.lower()
                if suffix not in {".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".bmp", ".tif", ".tiff", ".avif"}:
                    return ""
                payload = assets.get(target)
                if payload is None and target in book.NameToInfo:
                    payload = book.read(target)
                if payload is None:
                    return ""
                if suffix == ".svg":
                    try:
                        payload = reader_svg(payload)
                    except (ValueError, ET.ParseError):
                        return ""
                output = work / f"image-{next(self.thumbnail_names)}{suffix}"
                output.write_bytes(payload)
                return output.as_uri()

            return "<html><body>" + escape((body.text or "") if first is None else (first.tail or "")) + "".join(
                reader_markup(element, width, image_url) + escape(element.tail or "")
                for element in children[start:stop]) + "</body></html>"

    def export(self):
        if not self.edits:
            return self.data
        references = self.references.copy()
        replacements = {}
        removed = set()
        images = {}
        package_changed = False
        sections = {}
        for number in sorted(self.edits, reverse=True):
            sections.setdefault(self.pages[number].section, []).append(number)
        with ZipFile(BytesIO(self.data)) as original:
            package = ET.fromstring(original.read(self.package))
            manifest = package.find("{*}manifest")
            items = {}
            identifiers = set(package_items(package))
            item_tag = package.find("./{*}manifest/{*}item").tag
            filenames = set(original.namelist())
            for item in manifest:
                target = target_from_href(self.package, item.get("href", ""))
                if target:
                    items[target[0]] = item
                    filenames.add(target[0])

            def add_image(number, index, edit, cover):
                base = f"manual-{number}-{index + 1}"
                identifier = base
                sequence = 2
                while True:
                    name = f"{identifier}.png"
                    target = posixpath.join(posixpath.dirname(self.package), name)
                    if identifier not in identifiers and target not in filenames:
                        break
                    identifier = f"{base}-{sequence}"
                    sequence += 1
                attributes = {"id": identifier, "href": name, "media-type": "image/png"}
                if cover:
                    attributes["properties"] = "cover-image"
                ET.SubElement(manifest, item_tag, attributes)
                images[target] = self.render_crop(edit["pdfPage"], name, edit["box"])
                identifiers.add(identifier)
                filenames.add(target)
                return target

            for section, numbers in sections.items():
                tree = read_xhtml(original.read(section))
                body = tree.find(f"{{{XHTML}}}body")
                pages = section_pages(section, body, numbers[0] if self.mode == "sections" else None)
                for number in numbers:
                    replaced = self.apply_page_edits(body, pages[number], self.edits[number],
                                                     lambda index, edit, cover: add_image(number, index, edit, cover))
                    for old, cover in replaced:
                        if old in items and not self.existing:
                            if cover:
                                items[old].attrib.pop("properties", None)
                                package_changed = True
                            references[old] -= 1
                            if references[old] == 0:
                                manifest.remove(items[old])
                                removed.add(old)
                replacements[section] = ET.tostring(tree, encoding="utf-8", xml_declaration=True)
            if images or removed or package_changed:
                replacements[self.package] = ET.tostring(package, encoding="utf-8", xml_declaration=True)
            result = BytesIO()
            with ZipFile(result, "w") as archive:
                archive.comment = original.comment
                for member in original.infolist():
                    if member.filename not in removed:
                        data = replacements[member.filename] if member.filename in replacements else original.read(member)
                        archive.writestr(member, data)
                for name, payload in images.items():
                    archive.writestr(name, payload, compress_type=ZIP_DEFLATED)
        return result.getvalue()
