"""Recognize the text on scanned pages and keep the illustrations as crops."""

from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from hashlib import sha512
from html import escape
from http.client import HTTPException
from io import BytesIO
import os
from pathlib import Path
import re
import shutil
import subprocess
from tempfile import TemporaryDirectory
from urllib.request import urlopen
from xml.etree import ElementTree as ET

from epub_toc import CONTENTS, LEADER, normalized, page_label
from scan_layout import CAPTION, LISTING, area, classify_regions, contains, double_border, framed_boxes, parallel_sides


RUSSIAN_MODEL = "rus.traineddata"
RUSSIAN_MODEL_SIZE = 3_861_738
# https://github.com/gentoo/gentoo/blob/master/app-text/tessdata_fast/Manifest
RUSSIAN_MODEL_SHA512 = (
    "65254c36df8274cee0a2c32e9632f3c2c3c2c0032314bf0a99a4c23309e862da7"
    "c038ed85745d58697a814f44c656f22ef5a7815ae2bec33f80de1de8e1ea9dd"
)
RUSSIAN_MODEL_URLS = (
    "https://raw.githubusercontent.com/tesseract-ocr/tessdata_fast/4.1.0/rus.traineddata",
    "https://distfiles.gentoo.org/distfiles/f2/rus.traineddata-tessdata_fast-4.1.0",
)
CYRILLIC = re.compile(r"[А-Яа-яЁё]")
LATIN_WORD = re.compile(r"[A-Za-z][A-Za-z0-9]*(?:[-./][A-Za-z0-9]+)*")
LOOKALIKES = str.maketrans("авекмнорстхуг015", "abekmhopctxyrois")
UI_LABEL_SUFFIXES = {"sign": {"in", "out", "up"}, "log": {"in", "out"}}
NOTICE_HEADINGS = {"ВАЖНО!", "ВНИМАНИЕ!", "ПРИМЕЧАНИЕ!", "СОВЕТ!", "ПРЕДУПРЕЖДЕНИЕ!"}
DOT_LEADERS = re.compile(rb"(?:\xff{1,2}\x00{2,5}){13,}")
LINE_CLASSES = {"ocr_line", "ocr_header", "ocr_textfloat", "ocr_caption"}
FRAGMENT_CONFIDENCE = 70
BULLET = "•"
BULLET_LOOKALIKES = frozenset("oeое0®©")
SECTION_TITLE = re.compile(r"^(?:глава|часть|chapter|part)\s+(?:\d+|[ivxlcdm]+)\b", re.IGNORECASE)
PART_NUMBER = re.compile(r"^((?:часть|part)\s+)([IVXLCDMІ1|]+)(?=[.\s:]|$)", re.IGNORECASE)
ROMAN_LOOKALIKES = str.maketrans({"L": "I", "І": "I", "1": "I", "|": "I"})
IP_COMPOUND = re.compile(r"(?<!\w)[IІl1Г\[|][PР](?=[\-‐‑](?:пакет|адрес))", re.IGNORECASE)


def model_directory():
    cache = Path(os.environ.get("XDG_CACHE_HOME", ""))
    if not cache.is_absolute():
        cache = Path.home() / ".cache"
    return cache / "pdf2epub" / "tessdata"


def download_russian_model(directory):
    last_error = None
    for url in RUSSIAN_MODEL_URLS:
        try:
            with urlopen(url, timeout=12) as response:
                data = response.read(RUSSIAN_MODEL_SIZE + 1)
            if len(data) != RUSSIAN_MODEL_SIZE or sha512(data).hexdigest() != RUSSIAN_MODEL_SHA512:
                raise ValueError("Контрольная сумма модели OCR не совпала.")
        except (OSError, HTTPException, ValueError) as error:
            last_error = error
            continue
        break
    else:
        raise ValueError(
            f"Не удалось скачать русскую модель OCR. Проверьте интернет или поместите "
            f"{RUSSIAN_MODEL} в {directory}."
        ) from last_error
    directory.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=directory) as temporary:
        model = Path(temporary) / RUSSIAN_MODEL
        model.write_bytes(data)
        model.replace(directory / RUSSIAN_MODEL)


def languages(binary, directory):
    option = ["--tessdata-dir", str(directory)] if directory else []
    process = subprocess.run([binary, *option, "--list-langs"], capture_output=True, text=True)
    detected = process.stdout.splitlines()
    if process.returncode != 0 or not detected:
        return {}
    if directory is None:
        location = re.search(r'"([^"]+)"', detected[0])
        if not location:
            return {}
        directory = Path(location[1])
    return {name: directory / f"{name}.traineddata" for name in detected[1:]}


def find_engine(books, language, work, *, download=False, report=None):
    binary = shutil.which("tesseract")
    if not binary:
        return None
    configured = os.environ.get("PDF2EPUB_TESSDATA")
    bundled = os.environ.get("PDF2EPUB_BUNDLED_TESSDATA")
    local = books / "scripts" / ".ocr" if books is not None else None
    directories = [Path(configured)] if configured else []
    if local and local.is_dir():
        directories.append(local)
    if bundled and Path(bundled).is_dir():
        directories.append(Path(bundled))
    cached = model_directory()
    directories.extend((None, cached))
    models = {}
    for directory in directories:
        for name, path in languages(binary, directory).items():
            models.setdefault(name, path)
    required = "rus" if language == "ru" else "eng"
    if required not in models:
        if not download or required != "rus":
            return None
        if report:
            report("ocr-model")
        download_russian_model(cached)
        models["rus"] = cached / RUSSIAN_MODEL
    directory = models[required].parent
    chosen = required
    if required == "rus" and "eng" in models:
        chosen = "rus+eng"
        if models["eng"].parent != directory:
            directory = work / "ocr-tessdata"
            directory.mkdir()
            for name in ("rus", "eng"):
                (directory / f"{name}.traineddata").symlink_to(models[name].resolve())
    return [binary, "stdin", "stdout", "--tessdata-dir", str(directory), "-l", chosen, "--psm", "3",
            "--dpi", "220", "-c", "tessedit_create_hocr=1"]


def scan_file(paths, aspect_ratio, image_module):
    choices = []
    for path in paths:
        if path.suffix.lower() not in {".jpg", ".jpeg", ".jp2", ".png", ".tif", ".tiff", ".pbm", ".ppm"}:
            continue
        try:
            with image_module.open(path) as image:
                width, height = image.size
        except OSError:
            continue
        if min(width, height) >= 550 and 0.8 <= width / height / aspect_ratio <= 1.25:
            choices.append((width * height, path))
    return max(choices, default=(0, None))[1]


def bbox(element):
    match = re.search(r"\bbbox (\d+) (\d+) (\d+) (\d+)", element.get("title", ""))
    return tuple(map(int, match.groups())) if match else None


def combine_lines(lines):
    text = lines[0]
    for line in lines[1:]:
        if re.search(r"[А-Яа-яЁё]{2,}-$", text) and re.match(r"^[а-яё]{2,}", line):
            text = text[:-1] + "\u00ad" + line
        else:
            text += " " + line
    return text


def words_in(element):
    return [word for word in element.iter() if word.get("class") == "ocrx_word"]


def word_text(word):
    value = "".join(word.itertext()).strip()
    # In these networking terms OCR often reads the uppercase I as a bracket or Г.
    return IP_COMPOUND.sub("IP", value)


def word_confidence(word):
    score = re.search(r"\bx_wconf (\d+)", word.get("title", ""))
    return int(score[1]) if score else 0


def lookalike_key(text):
    return normalized(text).translate(LOOKALIKES)


def english_candidates(root, known_terms):
    # Use adjacent Latin words or the book's own bookmark vocabulary to avoid
    # treating an isolated Cyrillic word as English merely because it looks similar.
    for paragraph in root.iter():
        if paragraph.get("class") != "ocr_par":
            continue
        words = words_in(paragraph)
        texts = [word_text(word) for word in words]
        for index, (word, value) in enumerate(zip(words, texts)):
            if not CYRILLIC.search(value):
                continue
            previous = texts[index - 1].casefold() if index else ""
            if previous in UI_LABEL_SUFFIXES and re.fullmatch(r"[а-яё]{2,3}", value, re.IGNORECASE):
                yield word, UI_LABEL_SUFFIXES[previous]
                continue
            key = lookalike_key(value)
            if not re.fullmatch(r"[a-z]{3,}", key):
                continue
            neighbors = texts[max(0, index - 1):index + 2]
            if key in known_terms or any(LATIN_WORD.fullmatch(s.strip(".,:;()!?")) for s in neighbors):
                yield word, {key}


def restore_english(candidates, english):
    by_position = {bbox(word): word for word in words_in(english) if word_confidence(word) >= 80}
    for word, keys in candidates:
        alternative = by_position.get(bbox(word))
        if alternative is None:
            continue
        value = word_text(alternative)
        if LATIN_WORD.fullmatch(value.strip(".,:;!?()[]")) and lookalike_key(value) in keys:
            word[:] = []
            word.text = value


def restore_notice_headings(root, image, command):
    from PIL import Image, ImageOps

    russian = command[:]
    russian[russian.index("-l") + 1] = "rus"
    russian[russian.index("--psm") + 1] = "7"
    for line in root.iter():
        if line.get("class") not in LINE_CLASSES or len(words := words_in(line)) != 1:
            continue
        word = words[0]
        value = word_text(word)
        if value in NOTICE_HEADINGS or not re.fullmatch(r"[A-ZА-ЯЁ]{3,16}!", value) or not (box := bbox(word)):
            continue
        key = lookalike_key(value)
        expected = {heading for heading in NOTICE_HEADINGS
                    if len(heading) == len(value)
                    and sum(a != b for a, b in zip(key, lookalike_key(heading))) <= 1}
        if not expected:
            continue
        left, top, right, bottom = box
        margin = max(4, round((bottom - top) / 3))
        crop = image.crop((max(0, left - margin), max(0, top - margin),
                           min(image.width, right + margin), min(image.height, bottom + margin))).convert("L")
        crop = crop.resize((crop.width * 2, crop.height * 2), Image.Resampling.LANCZOS)
        data = BytesIO()
        ImageOps.expand(crop, border=10, fill="white").save(data, "PNG", compress_level=1)
        try:
            alternate = run_ocr(russian, data.getvalue())
        except (ET.ParseError, OSError, subprocess.TimeoutExpired):
            continue
        if alternate is not None and len(found := words_in(alternate)) == 1:
            label = word_text(found[0])
            if label in expected and word_confidence(found[0]) >= 85:
                word[:] = []
                word.text = label


def fragmented_lines(root):
    for line in root.iter():
        if line.get("class") not in LINE_CLASSES:
            continue
        words = [(word, bbox(word), word_confidence(word)) for word in words_in(line)]
        if any(first[1] and second[1] and max(first[2], second[2]) < FRAGMENT_CONFIDENCE
               and (CYRILLIC.search(word_text(first[0])) or CYRILLIC.search(word_text(second[0])))
               for first, second in zip(words, words[1:])):
            yield line, words


def restore_fragmented_terms(lines, english, known_terms):
    for alternative in words_in(english):
        value = word_text(alternative)
        score = word_confidence(alternative)
        if score < 80 or normalized(value) not in known_terms:
            continue
        if not LATIN_WORD.fullmatch(value.strip(".,:;!?()[]")) or not (box := bbox(alternative)):
            continue
        left, top, right, bottom = box
        # A spurious accent or bracket can stick out above or below the English word.
        height = bottom - top
        margin = max(2, height // 2)
        region = left - 2, top - margin, right + 2, bottom + margin
        for line, words in lines:
            indices = [index for index, (_, bounds, _) in enumerate(words) if bounds and contains(region, bounds)]
            if len(indices) < 2 or indices[-1] - indices[0] + 1 != len(indices):
                continue
            start, end = indices[0], indices[-1] + 1
            group = words[start:end]
            texts = [word_text(word) for word, _, _ in group]
            if not all(texts) or not any(CYRILLIC.search(chunk) for chunk in texts):
                continue
            scores = [confidence for _, _, confidence in group]
            if max(scores) >= 80 or sum(confidence < FRAGMENT_CONFIDENCE for confidence in scores) < 2:
                continue
            if (abs(left - min(bounds[0] for _, bounds, _ in group)) > margin or
                    abs(right - max(bounds[2] for _, bounds, _ in group)) > margin):
                continue
            first = group[0][0]
            first[:] = []
            first.text = value
            first.set("title", alternative.get("title"))
            parents = {child: parent for parent in line.iter() for child in parent}
            for word, _, _ in group[1:]:
                parents[word].remove(word)
            words[start:end] = [(first, box, score)]
            break


def has_contents_leaders(image):
    gray = image.convert("L")
    gray = gray.resize((1000, round(1000 * gray.height / gray.width)))
    strip = gray.crop((180, round(gray.height * 0.04), 915, round(gray.height * 0.94)))
    for threshold in (155, 175):
        pixels = strip.point([255 if shade < threshold else 0 for shade in range(256)]).tobytes()
        matches, previous = 0, -9
        for row in range(strip.height):
            if row - previous <= 8:
                continue
            line = pixels[row * strip.width:(row + 1) * strip.width]
            if any(match.end() > 570 for match in DOT_LEADERS.finditer(line)):
                matches, previous = matches + 1, row
                if matches == 3:
                    return True
    return False


def is_scanned_bullet(image, line, words):
    if len(words) < 2:
        return False
    value, _, marker = words[0]
    if value in {BULLET, "●", "∙"}:
        return True
    following = words[1][2]
    if value.casefold() not in BULLET_LOOKALIKES or not (line and marker and following):
        return False
    left, top, right, bottom = marker
    width, height = right - left, bottom - top
    line_height = line[3] - line[1]
    if (height < max(3, line_height * 0.20) or height > line_height * 0.68 or
            not 0.75 * height <= width <= 1.30 * height or following[0] - right < line_height * 0.35):
        return False
    # A printed dot is solid at the center, unlike an isolated o, e, or registration symbol.
    ink = image.crop(marker).convert("L").point(lambda shade: 255 if shade < 150 else 0)
    if ink.histogram()[255] < width * height * 0.60:
        return False
    center = ink.crop((width // 3, height // 3, width - width // 3, height - height // 3))
    return center.histogram()[255] >= center.width * center.height * 0.85


def restore_part_number(value, bookmarks):
    part = PART_NUMBER.match(value)
    if not part:
        return value
    prefix, number = part.groups()
    suffix = value[part.end():]
    key = number.upper().translate(ROMAN_LOOKALIKES)
    candidates = set()
    for bookmark in bookmarks:
        reference = PART_NUMBER.match(bookmark.label)
        if not reference or reference[1].strip().casefold() != prefix.strip().casefold():
            continue
        numeral = reference[2].upper()
        if not re.fullmatch(r"[IVXLCDM]+", numeral) or numeral.translate(ROMAN_LOOKALIKES) != key:
            continue
        reference_suffix = bookmark.label[reference.end():]
        if normalized(suffix) and normalized(suffix) != normalized(reference_suffix):
            continue
        candidates.add((numeral, "." if reference_suffix.startswith(".") else ""))
    if len(candidates) != 1:
        return value
    numeral, punctuation = next(iter(candidates))
    if numeral == number:
        return value
    return prefix + numeral + (suffix or punctuation)


@dataclass
class ScanPage:
    blocks: list
    assets: dict
    printed_page: int | None
    contents_rows: list = field(default_factory=list)
    has_leaders: bool = False
    centered: bool = False
    crops: dict = field(default_factory=dict)
    source_image: Path | None = None

    def render(self, number, bookmarks, assets):
        assets.update(self.assets)
        marker = f'<span id="page-{number}" epub:type="pagebreak" role="doc-pagebreak" aria-label="{number}"/>'
        fragments = {}
        for bookmark in bookmarks:
            if bookmark.fragment:
                fragments.setdefault(normalized(bookmark.label), []).append(bookmark)
        entries = [marker]
        in_list = False
        for _, structure, data in self.blocks:
            if in_list and structure != "bullet":
                entries.append("</ul>")
                in_list = False
            if structure == "photo":
                entries.append(f'<figure><img src="{data}" alt=""/></figure>')
                continue
            if structure == "definition":
                paragraphs = "".join(f"<p>{escape(paragraph)}</p>" for paragraph in data)
                entries.append(f'<div class="definition">{paragraphs}</div>')
                continue
            if structure == "heading":
                data = restore_part_number(data, bookmarks)
            key = normalized(data)
            matches = fragments.pop(key, [])
            text = escape(data)
            if structure == "bullet":
                if not in_list:
                    entries.append('<ul class="scan-list">')
                    in_list = True
                anchor = f' id="{matches[0].fragment}"' if matches else ""
                aliases = "".join(f'<span id="{entry.fragment}"/>' for entry in matches[1:])
                entries.append(f"<li{anchor}>{aliases}{text}</li>")
                continue
            tag = "h2" if structure == "heading" or matches else "p"
            style = ' class="centered-text"' if self.centered else ""
            if structure == "listing":
                tag, style, text = "p", ' class="listing-title"', f"<em>{text}</em>"
            if matches:
                entries.extend(f'<span id="{entry.fragment}"/>' for entry in matches[1:])
                entries.append(f'<{tag}{style} id="{matches[0].fragment}">{text}</{tag}>')
            else:
                entries.append(f"<{tag}{style}>{text}</{tag}>")
        if in_list:
            entries.append("</ul>")
        for pending in fragments.values():
            for bookmark in pending:
                bookmark.fragment = ""
        return "\n".join(entries)


def parse_scan(root, image, number, has_leaders=False):
    width, height = image.size
    records = []
    text_boxes = []
    confidence = []
    page_labels = []
    contents_rows = []
    line_count = 0
    photos, tables = [], []
    recognized = {}
    for node in root.iter():
        kind = node.get("class")
        if kind in LINE_CLASSES:
            words = [(value, word_confidence(word), bbox(word)) for word in words_in(node)
                     if (value := word_text(word))]
            if words:
                location = bbox(node)
                if is_scanned_bullet(image, location, words):
                    _, score, position = words[0]
                    words[0] = BULLET, score, position
                recognized[node] = location, words, " ".join(word[0] for word in words)
        elif kind in {"ocr_photo", "ocr_image", "ocr_table"} and (box := bbox(node)):
            left, top, right, bottom = box
            if (right - left >= width * 0.17 and bottom - top >= height * 0.04 and
                    (right - left) * (bottom - top) <= width * height * 0.78):
                (tables if kind == "ocr_table" else photos).append(box)
    definitions, figures = classify_regions(image, [(box, label) for box, _, label in recognized.values() if box], photos)
    definition_text = {box: [] for box in definitions}

    for node in root.iter():
        if node.get("class") != "ocr_par" or not (location := bbox(node)):
            continue
        groups = []
        group = []
        grouped_definitions = {}
        for line in node.iter():
            if line not in recognized:
                continue
            location_line, words, row = recognized[line]
            if location_line:
                definition = next((box for box in definitions if contains(box, location_line)), None)
                illustration = not CAPTION.match(row) and any(contains(box, location_line) for box in figures)
                if definition or illustration:
                    if group:
                        groups.append(group)
                        group = []
                    if definition:
                        confidence.extend(score for _, score, _ in words if score)
                        grouped_definitions.setdefault(definition, []).append(row)
                        line_count += 1
                    continue
                text_boxes.append(location_line)
            right_number = None
            for value, score, position in words:
                if has_leaders and score >= 65 and position and position[0] >= width * 0.77:
                    if re.fullmatch(r"\d{1,4}", value):
                        right_number = int(value)
            if right_number is not None:
                contents_rows.append((row, right_number))
            if location_line and (location_line[3] <= height * 0.045 or location_line[1] >= height * 0.955):
                first = page_label(words[0][0])
                last = page_label(words[-1][0])
                for label in (first, last):
                    if label.isdecimal() and 0 < int(label) and abs(number - int(label)) <= 64:
                        page_labels.append(int(label))
                continue
            if LISTING.match(row):
                if group:
                    groups.append(group)
                    group = []
                records.append((location_line[1] if location_line else location[1], "listing", row))
                line_count += 1
                confidence.extend(score for _, score, _ in words if score)
                continue
            if group and row.startswith(BULLET + " "):
                groups.append(group)
                group = []
            group.append((location_line[1] if location_line else location[1], row))
            confidence.extend(score for _, score, _ in words if score)
        if group:
            groups.append(group)
        for definition, lines in grouped_definitions.items():
            definition_text[definition].append(combine_lines(lines))
        for lines in groups:
            line_count += len(lines)
            if any(LEADER.search(row) for _, row in lines):
                records.extend((top, "text", row) for top, row in lines)
            else:
                value = combine_lines([row for _, row in lines])
                if value.startswith(BULLET + " "):
                    records.append((lines[0][0], "bullet", value.removeprefix(BULLET + " ")))
                    continue
                title = normalized(value) in CONTENTS or (
                    len(value) < 115 and len(lines) <= 2 and
                    (SECTION_TITLE.match(value) or re.match(r"^\d+(?:\.\d+)+\.?\s", value))
                )
                records.append((lines[0][0], "heading" if title else "text", value))

    definition_size = sum(len(text) for paragraphs in definition_text.values() for text in paragraphs)
    if not has_leaders and not definition_size and not (figures and records) and (
            line_count < 3 or sum(len(record[2]) for record in records) + definition_size < 150):
        return None
    if not confidence or sum(confidence) / len(confidence) < 53:
        return None

    for box, paragraphs in definition_text.items():
        if paragraphs:
            records.append((box[1], "definition", paragraphs))
    figures.extend(box for box in tables if not any(contains(region, box) for region in definitions + figures))
    figures.extend(unrecognized_figures(image, text_boxes + figures + definitions))
    assets = {}
    crops = {}
    for left, top, right, bottom in figures:
        pad = 8
        box = (max(0, left - pad), max(0, top - pad), min(width, right + pad), min(height, bottom + pad))
        crop = image.crop(box)
        buffer = BytesIO()
        crop.save(buffer, "JPEG", quality=83, optimize=True)
        name = f"ocr-{number}-{len(assets) + 1}.jpg"
        assets[name] = buffer.getvalue()
        crops[name] = (box[0] / width, box[1] / height, box[2] / width, box[3] / height)
        records.append((top, "photo", name))
    printed = Counter(page_labels).most_common(1)[0][0] if page_labels else None
    return ScanPage(sorted(records, key=lambda record: record[0]), assets, printed, contents_rows, has_leaders,
                    crops=crops)


def run_ocr(command, image_data):
    result = subprocess.run(command, input=image_data, capture_output=True, timeout=90,
                            env={**os.environ, "OMP_THREAD_LIMIT": "1"})
    return ET.fromstring(result.stdout) if result.returncode == 0 else None


def recognize_crop(image, engine, segmentation, language=None):
    data = BytesIO()
    image.save(data, format="PNG")
    command = engine.copy()
    command[command.index("--psm") + 1] = str(segmentation)
    if language:
        command[command.index("-l") + 1] = language
    try:
        return run_ocr(command, data.getvalue())
    except (OSError, ET.ParseError, subprocess.TimeoutExpired):
        return None


def listing_ocr(image, engine, segmentation, language=None):
    """Read a small listing crop while retaining the bounding boxes of its words."""
    from PIL import ImageOps

    if segmentation == 7:
        image = image.resize((image.width * 2, image.height * 2))
    else:
        image = ImageOps.expand(image.convert("L"), border=16, fill=255)
    result = recognize_crop(image, engine, segmentation, language)
    if result is None:
        return []
    lines = []
    for line in result.iter():
        if line.get("class") in LINE_CLASSES:
            words = [(box, "".join(word.itertext()).strip())
                     for word in words_in(line) if (box := bbox(word))]
            if words:
                lines.append(words)
    return lines


def short_text_lines(root, width, height, origin=(0, 0)):
    lines = []
    for node in root.iter():
        if node.get("class") not in LINE_CLASSES or not (box := bbox(node)):
            continue
        x, y = origin
        left, top, right, bottom = (box[0] + x, box[1] + y, box[2] + x, box[3] + y)
        if top < height * 0.045 or bottom > height * 0.955:
            continue
        words = [(word_text(word), word_confidence(word)) for word in words_in(node)]
        label = " ".join(value for value, _ in words).strip()
        if sum(char.isalpha() for char in label) < 3:
            continue
        if CAPTION.match(label) or abs((left + right) / 2 - width / 2) > width * 0.15:
            return []
        if not words or sum(score for _, score in words) < 75 * len(words):
            return []
        lines.append(((left, top, right, bottom), label))
    lines.sort(key=lambda line: (line[0][1], line[0][0]))
    return lines


def short_text_page(root, picture, command):
    from PIL import ImageDraw

    width, height = picture.size
    lines = short_text_lines(root, width, height)
    if not 1 <= len(lines) <= 6 or sum(len(label) for _, label in lines) > 180:
        return None
    ink = picture.convert("L").point([255 if value < 170 else 0 for value in range(256)])
    if ink.histogram()[255] > width * height * 0.05:
        return None

    frames = framed_boxes(picture)
    frame = min((box for box in frames if box[3] - box[1] < height * 0.26
                 and all(contains(box, line) for line, _ in lines)), key=area, default=None)
    drawing = ImageDraw.Draw(ink)
    if frame:
        if any(double_border(outer, inner, width) and parallel_sides(picture, outer)
               for outer in frames for inner in frames if contains(outer, frame)):
            return None
        pad = max(4, round(width * 0.014))
        left, top, right, bottom = frame
        interior = (left + pad, top + pad, right - pad, bottom - pad)
        if interior[0] >= interior[2] or interior[1] >= interior[3]:
            return None
        data = BytesIO()
        picture.crop(interior).convert("L").save(data, "PNG", compress_level=1)
        block_command = command.copy()
        block_command[block_command.index("--psm") + 1] = "6"
        try:
            block = run_ocr(block_command, data.getvalue())
        except (OSError, ET.ParseError, subprocess.TimeoutExpired):
            return None
        if block is None or not (lines := short_text_lines(block, width, height, interior[:2])):
            return None
        for side in (
            (left - pad, top - pad, right + pad, top + pad),
            (left - pad, bottom - pad, right + pad, bottom + pad),
            (left - pad, top, left + pad, bottom),
            (right - pad, top, right + pad, bottom),
        ):
            drawing.rectangle(side, fill=0)

    top, bottom = lines[0][0][1], max(box[3] for box, _ in lines)
    value = combine_lines([label for _, label in lines])
    if not 10 <= sum(char.isalpha() for char in value) <= 165 or not height * .14 < top < bottom < height * .83:
        return None
    if bottom - top > height * .25:
        return None
    for (left, y0, right, y1), _ in lines:
        drawing.rectangle((left - 6, y0 - 6, right + 6, y1 + 6), fill=0)
    residual = ink.crop((round(width * .045), round(height * .045), round(width * .955), round(height * .955)))
    remaining = residual.histogram()[255]
    if remaining > width * height * .0014:
        return None
    shape = residual.getbbox()
    if shape and shape[3] - shape[1] > height * .025 and remaining > width * height * .00020:
        return None

    kind = "heading" if SECTION_TITLE.match(value) else "text"
    return ScanPage([(top, kind, value)], {}, None, centered=True)


def recognize(number, filename, command, image_module, known_terms, contents_limit):
    try:
        with image_module.open(filename) as source:
            picture = source.convert("RGB")
        picture.thumbnail((1850, 1850), image_module.Resampling.LANCZOS)
        data = BytesIO()
        picture.convert("L").save(data, "PNG", compress_level=1)
        image_data = data.getvalue()
        root = run_ocr(command, image_data)
        if root is not None:
            has_leaders = number < contents_limit and has_contents_leaders(picture)
            if not has_leaders and ("rus+eng" in command or "rus" in command):
                restore_notice_headings(root, picture, command)
            if "rus+eng" in command:
                candidates = list(english_candidates(root, known_terms))
                fragments = list(fragmented_lines(root)) if known_terms else []
                if candidates or fragments:
                    try:
                        english = run_ocr(["eng" if arg == "rus+eng" else arg for arg in command], image_data)
                    except (ET.ParseError, OSError, subprocess.TimeoutExpired):
                        english = None
                    if english is not None:
                        restore_english(candidates, english)
                        restore_fragmented_terms(fragments, english, known_terms)
            if not has_leaders:
                short = short_text_page(root, picture, command)
                if short is not None:
                    return short
            return parse_scan(root, picture, number, has_leaders)
    except (ET.ParseError, OSError, ValueError, subprocess.TimeoutExpired):
        return None
    return None


def unrecognized_figures(image, covered):
    from PIL import ImageDraw

    width, height = image.size
    ink = image.convert("L").point([255 if value < 150 else 0 for value in range(256)])
    drawing = ImageDraw.Draw(ink)
    for left, top, right, bottom in covered:
        drawing.rectangle((left - 8, top - 8, right + 8, bottom + 8), fill=0)
    left, top = int(width * 0.06), int(height * 0.05)
    right, bottom = width - left, height - top
    ink = ink.crop((left, top, right, bottom))
    ink.thumbnail((220, 260))
    ink = ink.point([255 if value >= 40 else 0 for value in range(256)])
    small_width, small_height = ink.size

    groups = []
    for y in range(small_height):
        if not ink.crop((0, y, small_width, y + 1)).getbbox():
            continue
        if groups and y - groups[-1][1] <= 3:
            groups[-1][1] = y
        else:
            groups.append([y, y])
    scale_x = (right - left) / small_width
    scale_y = (bottom - top) / small_height
    figures = []
    for start, stop in groups:
        extent = stop + 1 - start
        if not small_height * 0.03 <= extent <= small_height * 0.45:
            continue
        x0, _, x1, _ = ink.crop((0, start, small_width, stop + 1)).getbbox()
        if x1 - x0 >= small_width * 0.15:
            figures.append((int(left + x0 * scale_x), int(top + start * scale_y),
                            int(left + x1 * scale_x), int(top + (stop + 1) * scale_y)))
    return figures


def recover_pages(candidates, books, language, page_count, work, known_terms, contents_limit, report=None):
    try:
        from PIL import Image
    except ImportError:
        return {}
    scans = {}
    for number, paths, ratio in candidates:
        candidate = scan_file(paths, ratio, Image)
        if candidate is not None:
            scans[number] = candidate
    if not scans:
        return {}
    sparse_book = len(scans) >= page_count * 0.7
    engine = find_engine(books, language, work, download=sparse_book, report=report)
    if engine is None:
        if sparse_book:
            model = "rus.traineddata" if language == "ru" else "eng.traineddata"
            raise ValueError(f"В PDF отсканированные страницы. Для распознавания нужен Tesseract и модель {model}.")
        return {}
    if report:
        report("ocr", 0, len(scans))
    pages = {}
    with ThreadPoolExecutor(max_workers=min(4, os.cpu_count() or 1)) as pool:
        pending = {
            pool.submit(recognize, page, filename, engine, Image, known_terms, contents_limit): page
            for page, filename in scans.items()
        }
        for index, future in enumerate(as_completed(pending), 1):
            result = future.result()
            if result is not None:
                page = pending[future]
                result.source_image = scans[page]
                pages[page] = result
            if report:
                report("ocr", index, len(scans))
    if sparse_book and len(pages) < len(scans) * 0.5:
        raise ValueError(f"Распознано {len(pages)} из {len(scans)} сканов. Проверьте язык OCR и качество PDF.")
    return pages
