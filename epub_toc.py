"""Repair printed tables of contents in reflowable EPUB files."""

import posixpath
import re
from collections import Counter
from dataclasses import dataclass
from difflib import SequenceMatcher
from io import BytesIO
from itertools import chain
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import quote, unquote, urlsplit
from xml.etree import ElementTree as ET
from zipfile import ZipFile


XHTML = "http://www.w3.org/1999/xhtml"
EPUB = "http://www.idpf.org/2007/ops"
EPUB_TYPE = f"{{{EPUB}}}type"
ET.register_namespace("", XHTML)
ET.register_namespace("epub", EPUB)

LEADER = re.compile(
    r"\s*(?:[.․·…]\s*){6,}(?:[,:;][.․·…,:;\s]*)?"
    r"((?=[0-9OО.,:;\s]*\d)[0-9OО](?:[.,:;\s]*[0-9OО])*|[ivxlcdm]+)[.,:;\s]*$",
    re.IGNORECASE,
)
CONTENTS = {"оглавление", "содержание", "краткоеоглавление", "подробноеоглавление",
            "краткоесодержание", "подробноесодержание", "содержаниекниги",
            "contents", "tableofcontents", "briefcontents", "contentsataglance", "toc"}
HEADINGS = {f"h{level}" for level in range(1, 7)}
ROW_TAGS = HEADINGS | {"p", "div", "li", "td"}
STYLE = """
.toc-entry {display: flex; align-items: baseline; gap: .6em; margin: .28em 0;}
.toc-title {flex: 1 1 auto; min-width: 0; overflow-wrap: break-word;}
.toc-title a {text-decoration: none;}
.toc-page {flex: 0 0 auto; margin-left: .45em; white-space: nowrap; font-variant-numeric: tabular-nums;}
.toc-level-0 {margin-top: .75em; font-weight: bold;}
.toc-level-1 {padding-left: .75em;}
.toc-level-2 {padding-left: 1.5em;}
"""


def normalized(text):
    return "".join(c for c in text.casefold().replace("ё", "е") if c.isalnum())


def local_name(element):
    return element.tag.rsplit("}", 1)[-1]


def element_text(element):
    return "".join(element.itertext()).strip()


def page_label(text):
    if any(char.isdecimal() for char in text):
        return "".join(text.split()).translate(str.maketrans("OoОо", "0000"))
    return text


def target_from_href(path, href):
    url = urlsplit(href)
    if url.scheme or url.netloc or url.query:
        return None
    target = posixpath.normpath(posixpath.join(posixpath.dirname(path), unquote(url.path))) if url.path else path
    return target, unquote(url.fragment)


def relative_href(path, target):
    destination, fragment = target
    relative = quote(posixpath.relpath(destination, posixpath.dirname(path)))
    if fragment:
        return f"{relative}#{quote(fragment)}"
    return relative


@dataclass
class ContentsRow:
    element: ET.Element
    title: str
    page: str


def find_rows(tree, is_contents, continuation):
    body = tree.find(f"{{{XHTML}}}body")
    if body is None:
        return [], False
    leaves = [el for el in body.iter() if local_name(el) in ROW_TAGS
              and all(local_name(child) not in ROW_TAGS for child in el.iter() if child is not el)]
    rows = []
    active = is_contents
    ended = False
    text_count = 0
    for el in leaves:
        text = element_text(el)
        if not text:
            continue
        text_count += 1
        match = LEADER.search(text)
        name = normalized(text)
        if name in CONTENTS:
            active = True
            continue
        if active and local_name(el) in HEADINGS and match is None:
            if rows:
                ended = True
                break
            if not is_contents:
                active = False
        if match and (active or continuation):
            title = text[:match.start()].strip()
            if title:
                # The OCR layer may turn a leader dot into punctuation next to the page number.
                number = match.group(1).translate(str.maketrans("", "", ".,:;"))
                rows.append(ContentsRow(el, title, page_label(number)))
    if not active and (not continuation or len(rows) < 4 or len(rows) / max(1, text_count) < 0.75):
        return [], False
    return rows, bool(rows) and not ended


def navigation_index(path, tree, documents):
    toc = {}
    pages = {}
    contents_documents = set()
    printed_offset = None
    for nav in tree.iter(f"{{{XHTML}}}nav"):
        nav_type = nav.attrib.get(EPUB_TYPE, "").split()
        if "page-list" in nav_type:
            value = nav.get("data-printed-page-offset", "")
            if re.fullmatch(r"-?[0-9]{1,3}", value):
                printed_offset = int(value)
        for link in nav.iter(f"{{{XHTML}}}a"):
            target = target_from_href(path, link.get("href", ""))
            if not target or target[0] not in documents:
                continue
            fragment_ids = documents[target[0]][1]
            if target[1] and target[1] not in fragment_ids:
                continue
            label = element_text(link)
            if "page-list" in nav_type:
                pages[label.casefold()] = target
            if "toc" in nav_type:
                name = normalized(label)
                toc.setdefault(name, []).append((label, target))
                if name in CONTENTS:
                    contents_documents.add(target[0])
    return toc, pages, contents_documents, printed_offset


def page_numbers_by_target(documents, pages):
    labels = {target: label for label, target in pages.items() if label.isdecimal()}
    numbers = {}
    for path, (tree, _) in documents.items():
        page = labels.get((path, ""))
        for el in tree.iter():
            identifier = el.get("id")
            if identifier:
                target = path, identifier
                if target in labels:
                    page = labels[target]
                    numbers.setdefault((path, ""), int(page))
                if page is not None:
                    numbers[target] = int(page)
    return numbers


def consistent_offset(rows, toc, numbers):
    votes = Counter()
    for row in rows:
        matches = toc.get(normalized(row.title), [])
        if len(matches) == 1 and row.page.isdecimal():
            number = numbers.get(matches[0][1])
            if number is not None:
                votes[number - int(row.page)] += 1
    if votes:
        offset, count = votes.most_common(1)[0]
        if count >= 3 and count >= 0.8 * votes.total():
            return offset
    return None


def repaired_rows(tree):
    for element in tree.iter():
        if "toc-entry" not in element.get("class", "").split():
            continue
        title = element.find('./{*}span[@class="toc-title"]')
        page = element.find('./{*}span[@class="toc-page"]')
        if title is not None and page is not None:
            yield ContentsRow(element, element_text(title), element_text(page))


def matching_numbered_heading(title, page, toc, numbers):
    section = re.match(r"^\d+(?:\.\d+)+\.", title)
    if not section or not page.isdecimal():
        return []
    return [(label, target) for entries in toc.values() for label, target in entries
            if label.startswith(section[0] + " ") and numbers.get(target) == int(page)
            and SequenceMatcher(None, normalized(title), normalized(label), autojunk=False).ratio() >= 0.88]


def rewrite_row(row, path, toc, pages, numbers, offset):
    original_links = [el for el in row.element.iter(f"{{{XHTML}}}a") if el.get("href")]
    original_ids = [el.get("id") for el in row.element.iter() if el is not row.element and el.get("id")]
    styles = {local_name(el) for el in row.element.iter()}
    page = row.page.casefold()
    link = original_links[0].get("href") if len(original_links) == 1 else None
    if offset is not None and page.isdecimal():
        page = str(int(page) + offset)
    matches = toc.get(normalized(row.title), [])
    if len(matches) > 1 and page.isdecimal():
        matches = [match for match in matches if numbers.get(match[1]) == int(page)]
    if not matches and offset is not None:
        matches = matching_numbered_heading(row.title, page, toc, numbers)
    title, destination = matches[0] if len(matches) == 1 else (row.title, None)
    if not link:
        if destination is None and (offset is not None or not page.isdecimal()):
            destination = pages.get(page)
        if destination:
            link = relative_href(path, destination)
    elif destination and pages.get(page) == target_from_href(path, link):
        link = relative_href(path, destination)

    entry = row.element
    entry.text = None
    entry[:] = []
    entry.attrib.pop("style", None)
    numbering = re.match(r"\d+(?:\.\d+)+", title)
    level = 0 if {"b", "strong"} & styles else 1
    if numbering and numbering[0].count(".") >= 2:
        level = 2
    if local_name(entry) == "td":
        entry = ET.SubElement(entry, f"{{{XHTML}}}div")
    entry.set("class", f"toc-entry toc-level-{level}")
    label = ET.SubElement(entry, f"{{{XHTML}}}span", {"class": "toc-title"})
    label.tail = " "
    for identifier in original_ids:
        ET.SubElement(label, f"{{{XHTML}}}span", {"id": identifier})
    if link:
        label = ET.SubElement(label, f"{{{XHTML}}}a", {"href": link})
    label.text = title
    ET.SubElement(entry, f"{{{XHTML}}}span", {"class": "toc-page"}).text = row.page


def repaired_epub(data, *, printed_page_offset=None):
    """Return the EPUB and the number of repaired rows, preserving all other members."""
    with ZipFile(BytesIO(data)) as archive:
        container = ET.fromstring(archive.read("META-INF/container.xml"))
        rootfile = container.find(".//{*}rootfile")
        if rootfile is None or not rootfile.get("full-path"):
            raise ValueError("В EPUB не найден путь к описанию книги")
        package_path = rootfile.get("full-path")
        package = ET.fromstring(archive.read(package_path))
        manifest = {item.get("id"): item for item in package.findall("./{*}manifest/{*}item")}
        documents = {}
        nav = None
        for item in manifest.values():
            if item.get("media-type") != "application/xhtml+xml":
                continue
            target = target_from_href(package_path, item.get("href", ""))
            if not target or target[0] == package_path:
                raise ValueError("Некорректная ссылка на раздел EPUB")
            path, _ = target
            tree = ET.fromstring(archive.read(path))
            identifiers = {el.get("id") for el in tree.iter() if el.get("id")}
            documents[path] = tree, identifiers
            if "nav" in item.get("properties", "").split():
                nav = path, tree
        toc, pages, contents_documents, stored_offset = navigation_index(*nav, documents) if nav else ({}, {}, set(), None)
        all_rows = {}
        continuation = False
        for ref in package.findall("./{*}spine/{*}itemref"):
            item = manifest[ref.get("idref")]
            target = target_from_href(package_path, item.get("href", ""))
            if not target or target[0] not in documents:
                continue
            path, _ = target
            if nav and path == nav[0]:
                continue
            rows, continuation = find_rows(documents[path][0], path in contents_documents, continuation)
            if rows:
                all_rows[path] = rows
        count = sum(map(len, all_rows.values()))
        if not count:
            return data, 0
        numbers = page_numbers_by_target(documents, pages)
        offset = printed_page_offset if printed_page_offset is not None else stored_offset
        if offset is None:
            earlier = (row for tree, _ in documents.values() for row in repaired_rows(tree))
            offset = consistent_offset(chain(chain.from_iterable(all_rows.values()), earlier), toc, numbers)
        replacements = {}
        for path, rows in all_rows.items():
            tree = documents[path][0]
            for row in rows:
                rewrite_row(row, path, toc, pages, numbers, offset)
            head = tree.find(f"{{{XHTML}}}head")
            if head is None:
                head = ET.Element(f"{{{XHTML}}}head")
                tree.insert(0, head)
            if all(style.text != STYLE for style in head.findall(f"{{{XHTML}}}style")):
                ET.SubElement(head, f"{{{XHTML}}}style", {"type": "text/css"}).text = STYLE
            replacements[path] = ET.tostring(tree, encoding="utf-8", xml_declaration=True)
        output = BytesIO()
        with ZipFile(output, "w") as fixed:
            fixed.comment = archive.comment
            for member in archive.infolist():
                payload = replacements.get(member.filename)
                fixed.writestr(member, payload if payload is not None else archive.read(member))
    return output.getvalue(), count


def write_epub(path, data, *, overwrite=False):
    with ZipFile(BytesIO(data)) as archive:
        mimetype = archive.infolist()[0]
        if (mimetype.filename != "mimetype" or mimetype.compress_type != 0
                or archive.read(mimetype) != b"application/epub+zip" or archive.testzip() is not None):
            raise ValueError("Некорректный контейнер EPUB")
    path = Path(path)
    with TemporaryDirectory(dir=path.parent) as directory:
        staged = Path(directory) / path.name
        staged.write_bytes(data)
        if overwrite:
            staged.replace(path)
        else:
            path.hardlink_to(staged)
