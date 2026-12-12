"""Locate framed prose and figures on scanned pages before writing the OCR text."""

import re


CAPTION = re.compile(r"^(?:рис(?:унок)?[._]?|fig(?:ure)?[._]?)\s*\d+(?:[.,]\d+)*[.:\s]", re.IGNORECASE)
LISTING = re.compile(r"^(?:листинг|listing)\s+\d+(?:[.,]\s*\d+)*(?=[.:\s]|$)", re.IGNORECASE)
INK_RUN = re.compile(rb"\xff+")
PROSE_WORD = re.compile(r"[^\W\d_]{2,}")
PDF_CROP_ATTRIBUTE = "data-pdf2epub-crop"


def stored_crop(page, box, from_cropbox=False):
    return " ".join((str(page), "crop" if from_cropbox else "media", *(f"{value:.8f}" for value in box)))


def area(box):
    return (box[2] - box[0]) * (box[3] - box[1])


def normalized_box(box, width, height):
    left, top, right, bottom = box
    left, right = sorted((left / width, right / width))
    top, bottom = sorted((top / height, bottom / height))
    return left, top, right, bottom


def overlap(first, second):
    return (max(0, min(first[2], second[2]) - max(first[0], second[0])) *
            max(0, min(first[3], second[3]) - max(first[1], second[1])))


def contains(region, line):
    return area(line) > 0 and overlap(region, line) >= area(line) * 0.75


def listing_bands(gray, minimum_depth=0.011, maximum_depth=0.052):
    """Find shallow shaded bands spanning the print area on a scanned page."""
    width, height = gray.size
    left = round(width * 0.09)
    dark = gray.crop((left, 0, width - left, height)).point(
        [255 if value < 222 else 0 for value in range(256)])
    data = dark.tobytes()
    bands = []
    for y in range(round(height * 0.04), round(height * 0.96)):
        if data.count(255, y * dark.width, (y + 1) * dark.width) < dark.width * 0.67:
            continue
        if bands and y - bands[-1][1] <= max(2, round(height * 0.004)):
            bands[-1][1] = y
        else:
            bands.append([y, y])
    return [(left, top, width - left, bottom + 1) for top, bottom in bands
            if height * minimum_depth <= bottom - top + 1 <= height * maximum_depth]


def picture_bands(gray, threshold, tolerance):
    width, height = gray.size
    ink = gray.point([255 if value < threshold else 0 for value in range(256)])
    margin = round(width * 0.04)
    central = ink.crop((margin, 0, width - margin, height))
    pixels = central.tobytes()
    bands = []
    minimum_ink = max(2, round(width * 0.002))
    for y in range(round(height * 0.025), round(height * 0.975)):
        if pixels.count(255, y * central.width, (y + 1) * central.width) < minimum_ink:
            continue
        if bands and y - bands[-1][1] <= tolerance:
            bands[-1][1] = y
        else:
            bands.append([y, y])
    return [(left, start, right, end + 1) for start, end in bands
            if end - start + 1 >= height * 0.035
            for left, _, right, _ in [ink.crop((0, start, width, end + 1)).getbbox()]]


def picture_beside_caption(gray, caption, floor, prose):
    width, height = gray.size
    left, top, right, bottom = caption
    pad = max(3, round(width * 0.004))
    center = (top + bottom) / 2
    columns = []
    if left >= width * 0.55:
        columns.append((0, left - pad, left))
    if right <= width * 0.45:
        columns.append((right + pad, width, right))
    for start, stop, edge in columns:
        column = gray.crop((start, 0, stop, height))
        for x0, y0, x1, y1 in picture_bands(column, 185, max(2, round(height * 0.003))):
            if not (floor <= y0 < center < y1 and height * 0.08 <= y1 - y0 <= height * 0.45
                    and x1 - x0 >= width * 0.22):
                continue
            box = (start + x0, y0, start + x1, y1)
            if min(abs(edge - box[0]), abs(edge - box[2])) > width * 0.06:
                continue
            # A dark screenshot can lack a distinct outline. Body text leaves most pixels light.
            if (sum(gray.crop(box).histogram()[:140]) >= area(box) * 0.45
                    and not any(contains(box, line) for line in prose)):
                return box
    return None


def captioned_picture_boxes(image, captions, prose=(), grouped=()):
    """Find continuous visual areas above or beside figure captions."""
    width, height = image.size
    gray = image.convert("L")
    bands = picture_bands(gray, 185, max(2, round(height * 0.0018)))

    boxes = []
    frames = None
    soft_bands = None
    pad = max(3, round(width * 0.004))
    floor = 0
    for caption in sorted(captions, key=lambda cap: cap[1]):
        cap_left, cap_top, cap_right, cap_bottom = caption
        candidate = None
        for left, top, right, bottom in reversed(bands):
            if bottom > cap_top:
                continue
            if top < floor or cap_top - bottom + 1 > height * 0.035:
                break
            if (bottom - top > height * 0.72 or right - left < width * 0.16
                    or min(right, cap_right) <= max(left, cap_left)):
                continue
            candidate = left, top, right, bottom
            break
        # A pale window can have only its toolbar or footer in the dark-pixel bands.
        if candidate is None or candidate[3] - candidate[1] < height * 0.12:
            if frames is None:
                frames = framed_boxes(image)
        if candidate is None:
            center = (cap_top + cap_bottom) / 2
            nearby = []
            for left, top, right, bottom in frames:
                if top < floor or bottom - top < height * 0.04:
                    continue
                below = (0 < cap_top - bottom <= height * 0.035
                         and left < cap_right and right > cap_left)
                beside = (top < center < bottom
                          and min(abs(cap_left - right), abs(left - cap_right)) <= width * 0.06
                          and (right <= cap_left - pad or left >= cap_right + pad))
                if below or beside:
                    nearby.append((left, top, right, bottom))
            candidate = max(nearby, key=area, default=None)
        if candidate is None:
            if soft_bands is None:
                soft_bands = picture_bands(gray, 208, max(4, round(height * 0.0065)))
            for box in reversed(soft_bands):
                left, top, right, bottom = box
                if bottom > cap_top:
                    continue
                if top < floor or cap_top - bottom > height * 0.024:
                    break
                if (height * 0.10 <= bottom - top <= height * 0.55 and right - left >= width * 0.30
                        and left < cap_right and right > cap_left
                        and not any(contains(box, line) for line in prose)):
                    candidate = box
                    break
        if candidate is None:
            candidate = picture_beside_caption(gray, caption, floor, prose)
        if candidate is not None:
            left, top, right, bottom = candidate
            limit = cap_top if bottom <= cap_top else height
            aligned_above = [box for box in reversed(bands)
                             if floor <= box[1] < box[3] <= top and top - box[3] <= height * 0.045
                             and abs(box[0] - left) <= width * 0.025 and abs(box[2] - right) <= width * 0.025]
            if limit == cap_top and aligned_above and frames is None:
                frames = framed_boxes(image)
            if limit == cap_top and frames:
                # Aligned outlines can share a side, even when a light strip crosses the figure.
                for x0, y0, x1, y1 in sorted(frames, key=lambda box: box[1], reverse=True):
                    if (floor <= y0 <= bottom and top <= y1 <= cap_top
                            and max(abs(x0 - left), abs(x1 - right)) <= width * 0.018):
                        top, bottom = min(top, y0), max(bottom, y1)
                        left, right = min(left, x0), max(right, x1)
            if limit == cap_top:
                # Pale rows and labels within an image can split the darker projection.
                if soft_bands is None:
                    soft_bands = picture_bands(gray, 208, max(4, round(height * 0.0065)))
                original = (left, top, right, bottom)
                for box in soft_bands:
                    x0, y0, x1, y1 = box
                    if (floor <= y0 <= top and bottom <= y1 <= cap_top and cap_top - y1 <= height * 0.035
                            and y1 - y0 <= height * 0.72 and x1 - x0 <= (right - left) * 1.45
                            and overlap(box, original) >= area(original) * 0.90
                            and not any(contains(box, line) for line in prose)):
                        left, top, right, bottom = min(left, x0), y0, max(right, x1), y1
                        break
                if caption in grouped:
                    for x0, y0, x1, y1 in reversed(bands):
                        if (floor <= y0 < y1 <= top and top - y1 <= height * 0.052
                                and bottom - y0 <= height * 0.87
                                and abs(x0 - left) <= width * 0.025 and abs(x1 - right) <= width * 0.025):
                            left, top, right = min(left, x0), y0, max(right, x1)
                    bottom = cap_top
            boxes.append((max(0, left - pad), max(floor, top - pad),
                          min(width, right + pad), min(limit, bottom + pad)))
            floor = max(cap_bottom, bottom)
        else:
            floor = cap_bottom
    return boxes


def horizontal_strokes(ink, minimum_width):
    width, height = ink.size
    pixels = ink.tobytes()
    positions = []
    for y in range(round(height * 0.035), round(height * 0.97)):
        spans = []
        row = pixels[y * width:(y + 1) * width]
        for match in INK_RUN.finditer(row):
            left, right = match.span()
            if spans and left - spans[-1][1] <= 3:
                spans[-1] = spans[-1][0], right
            else:
                spans.append((left, right))
        for left, right in spans:
            if right - left < width * minimum_width or row.count(255, left, right) < (right - left) * 0.78:
                continue
            if positions:
                x0, top, previous, x1 = positions[-1]
                if y == previous + 1 and abs(x0 - left) <= 6 and abs(x1 - right) <= 6:
                    positions[-1] = min(left, x0), top, y, max(right, x1)
                    continue
            positions.append((left, y, y, right))
    return positions


def framed_boxes(image, minimum_width=0.20):
    # Detect the sides independently so the shades within a window do not split it into strips.
    from PIL import Image, ImageChops

    gray = image.convert("L")
    width = min(1000, image.width)
    height = round(image.height * width / image.width)
    gray = gray.resize((width, height), Image.Resampling.LANCZOS)
    ink = gray.point([255 if shade < 214 else 0 for shade in range(256)])
    if ink.histogram()[255] >= width * height * 0.75:
        return []
    horizontal = ImageChops.lighter(ink, ImageChops.offset(ink, 0, 1))
    strokes = horizontal_strokes(horizontal, minimum_width)
    rectangles = []
    seen = set()
    for index, (left, top, _, right) in enumerate(strokes):
        for bottom_left, _, bottom, bottom_right in strokes[index + 1:]:
            depth = bottom - top
            if depth > height * 0.60:
                break
            if depth < height * 0.015 or abs(left - bottom_left) > 8 or abs(right - bottom_right) > 8:
                continue
            # Two nearly full vertical sides distinguish a border from unrelated horizontal rules.
            sides = (
                ink.crop((max(0, min(x, y) - 3), top, min(width, max(x, y) + 4), bottom)).getprojection()[1]
                for x, y in ((left, bottom_left), (right - 1, bottom_right - 1))
            )
            if any(sum(side) < depth * 0.77 for side in sides):
                continue
            candidate = (min(left, bottom_left), top, max(right, bottom_right), bottom)
            key = tuple(coordinate // 3 for coordinate in candidate)
            if key not in seen:
                seen.add(key)
                rectangles.append(candidate)
    scale = image.width / width
    return [tuple(round(coordinate * scale) for coordinate in box) for box in rectangles]


def double_border(box, candidate, width):
    left, top, right, bottom = box
    vertical_gaps = candidate[1] - top, bottom - candidate[3]
    return (all(width * 0.0025 <= gap <= width * 0.017 for gap in vertical_gaps)
            and max(abs(left - candidate[0]), abs(right - candidate[2])) <= width * 0.017)


def parallel_sides(image, box):
    from PIL import Image

    left, top, right, bottom = box
    radius = max(4, round(image.width * 0.014))
    inset = max(3, round((bottom - top) * 0.08))
    for x in (left, right):
        strip = image.crop((max(0, x - radius), top + inset, min(image.width, x + radius), bottom - inset))
        strip = strip.convert("L").transpose(Image.Transpose.TRANSPOSE)
        ink = strip.point([255 if shade < 214 else 0 for shade in range(256)]).tobytes()
        columns = [
            index for index in range(strip.height)
            if ink.count(255, index * strip.width, (index + 1) * strip.width) >= strip.width * 0.62
        ]
        if not any(second - first >= 2 for first, second in zip(columns, columns[1:])):
            return False
    return True


def prose_box(box, lines):
    inside = [(line, value) for line, value in lines if contains(box, line)]
    if not inside or sum(sum(char.isalpha() for char in value) for _, value in inside) < 35:
        return False
    # Small labels scattered across a drawing should not turn the drawing into prose.
    occupied = sum(area(line) for line, value in inside if len(value.split()) >= 4)
    return occupied >= area(box) * 0.20


def stacked_frames(frames, width, height, top, bottom):
    cells = sorted(
        (box for box in frames if top <= box[1] < box[3] <= bottom
         and height * 0.013 <= box[3] - box[1] <= height * 0.06
         and 2 * (box[3] - box[1]) <= box[2] - box[0] <= width * 0.32),
        key=lambda box: box[1],
    )
    chains = []
    for cell in cells:
        left, start, right, end = cell
        neighbors = (
            (count, first) for previous, count, first in chains
            if -height * 0.002 <= start - previous[3] <= height * 0.024
            and max(abs(left - previous[0]), abs(right - previous[2])) <= width * 0.009
            and abs((end - start) - (previous[3] - previous[1])) <= height * 0.016
        )
        count, first = max(neighbors, default=(0, start), key=lambda chain: (chain[0], -chain[1]))
        chains.append((cell, count + 1, first))
    return min(
        (first for cell, count, first in chains if count >= 4 and bottom - cell[3] <= height * 0.06),
        default=None,
    )


def stacked_figure(gray, caption, lines, definitions, frames):
    from PIL import Image

    width, height = gray.size
    bottom = caption[1]
    top = max(round(height * 0.05), bottom - round(height * 0.48))
    for _, _, _, end in definitions:
        if top < end <= bottom:
            top = end
    for box, label in lines:
        if top < box[3] <= bottom and CAPTION.match(label):
            top = box[3]
    first = stacked_frames(frames, width, height, top, bottom)
    if first is None:
        return None

    # Boxed labels inside the stack are layout evidence. Only prose above the first box bounds the figure.
    boundary = None
    for box, text in lines:
        if (top < box[3] < first and box[2] - box[0] >= width * 0.25
                and len(PROSE_WORD.findall(text)) >= 3):
            top = box[3]
            boundary = box
    left = round(width * 0.06)
    right = width - left
    ink = gray.crop((left, top, right, bottom)).point([255 if shade < 150 else 0 for shade in range(256)])
    spans = []
    for mask in (ink, ink.transpose(Image.Transpose.TRANSPOSE)):
        pixels = mask.tobytes()
        positions = [index for index in range(mask.height)
                     if pixels.count(255, index * mask.width, (index + 1) * mask.width) >= 3]
        if not positions:
            return None
        spans.append((positions[0], positions[-1] + 1))
    (y0, y1), (x0, x1) = spans
    if y0 < height * 0.005 or ink.height - y1 > height * 0.045:
        return None
    pad = max(3, round(width * 0.004))
    box = (max(left, left + x0 - pad), max(top, top + y0 - pad),
           min(right, left + x1 + pad), min(bottom, top + y1 + pad))
    if boundary and has_text_continuation(box, boundary, lines, width, height):
        return None
    return box


def has_text_continuation(box, boundary, lines, width, height):
    # A short last line of the preceding paragraph can sit beside a drawing.
    return any(0 <= line[1] - boundary[3] <= height * 0.013
               and abs(line[0] - boundary[0]) <= width * 0.035
               and any(char.isalnum() for char in text)
               and overlap(box, line)
               for line, text in lines)


def separated_screenshot(gray, caption, lines, photos):
    width, height = gray.size
    for left, top, right, bottom in photos:
        if (right - left < width * 0.65 or bottom - top < height * 0.08
                or not 0 <= caption[1] - bottom <= height * 0.045
                or min(right, caption[2]) <= max(left, caption[0])):
            continue
        footer = gray.crop((left, top, right, bottom))
        if sum(footer.histogram()[:120]) < footer.width * footer.height * 0.55:
            continue
        bound = max(round(height * 0.05), top - round(height * 0.14))
        if bound >= top:
            continue
        header = gray.crop((left, bound, right, top)).point([255 if shade < 120 else 0 for shade in range(256)])
        pixels = header.tobytes()
        rows = [pixels.count(255, y * header.width, (y + 1) * header.width) for y in range(header.height)]
        start = None
        for y, count in enumerate([*rows, 0]):
            if count >= header.width * 0.72:
                if start is None:
                    start = y
                continue
            if start is None:
                continue
            first, start = start, None
            if y - first < height * 0.006 or len(rows) - y < height * 0.025:
                continue
            if sum(count < header.width * 0.015 for count in rows[y:]) < height * 0.018:
                continue
            upper = bound + first
            if any(upper <= line[1] < top and (CAPTION.match(text) or
                   sum(len(word) >= 4 for word in PROSE_WORD.findall(text)) >= 4) for line, text in lines):
                continue
            return (left, upper - 3, right, bottom)
    return None


def graphic_above_caption(gray, caption, lines):
    width, height = gray.size
    bottom = caption[1]
    top = max(round(height * 0.05), bottom - round(height * 0.48))
    boundary = None
    for box, text in lines:
        if top < box[3] <= bottom and (CAPTION.match(text) or
                (box[2] - box[0] >= width * 0.25 and len(PROSE_WORD.findall(text)) >= 3)):
            top = box[3]
            boundary = box
    if bottom - top < height * 0.045:
        return None

    left = round(width * 0.06)
    ink = gray.crop((left, top, width - left, bottom)).point([255 if shade < 150 else 0 for shade in range(256)])
    pixels = ink.tobytes()
    groups = []
    run = 0
    gap = max(3, round(height * 0.0035))
    minimum_ink = max(2, round(width * 0.002))
    # Follow the ink between text and caption, including strokes OCR read as stray characters.
    for y in range(ink.height):
        if pixels.count(255, y * ink.width, (y + 1) * ink.width) < minimum_ink:
            run = 0
            continue
        run += 1
        if groups and y - groups[-1][1] <= gap:
            groups[-1][1] = y
            groups[-1][2] = max(groups[-1][2], run)
        else:
            groups.append([y, y, run])

    for start, end, longest in reversed(groups):
        if ink.height - end > height * 0.035:
            break
        # If ink touches the preceding OCR line, that line may be part of the drawing.
        if boundary and start < height * 0.005:
            continue
        if longest < height * 0.05:
            continue
        x0, _, x1, _ = ink.crop((0, start, ink.width, end + 1)).getbbox()
        if x1 - x0 < width * 0.15 or min(left + x1, caption[2]) <= max(left + x0, caption[0]):
            continue
        pad = max(3, round(width * 0.004))
        box = (max(left, left + x0 - pad), max(top, top + start - pad),
               min(width - left, left + x1 + pad), min(bottom, top + end + 1 + pad))
        if boundary and has_text_continuation(box, boundary, lines, width, height):
            return None
        return box
    return None


def classify_regions(image, lines, photos):
    frames = framed_boxes(image)
    definitions = []
    for box in frames:
        if (any(double_border(box, inner, image.width) and prose_box(inner, lines) for inner in frames)
                and parallel_sides(image, box)):
            if not any(overlap(box, previous) >= area(box) * 0.9 for previous in definitions):
                definitions.append(box)

    illustrations = []
    used_captions = []
    gray = None
    small_frames = None
    captions = sorted((box for box, label in lines if CAPTION.match(label)), key=lambda box: box[1])
    for caption in captions:
        options = [
            box for box in frames
            if 0 <= caption[1] - box[3] <= image.height * 0.03
            and min(caption[2], box[2]) > max(caption[0], box[0])
            and not any(overlap(box, definition) >= area(box) * 0.5 for definition in definitions)
            and not any(overlap(box, earlier) for earlier in used_captions)
            and not any(overlap(box, previous) >= min(area(box), area(previous)) * 0.9
                        for previous in illustrations)
        ]
        if options:
            bottom = max(box[3] for box in options)
            box = max((candidate for candidate in options if bottom - candidate[3] <= image.height * 0.008), key=area)
        else:
            if gray is None:
                gray = image.convert("L")
                small_frames = framed_boxes(gray, minimum_width=0.105)
            box = (separated_screenshot(gray, caption, lines, photos)
                   or stacked_figure(gray, caption, lines, definitions, small_frames)
                   or graphic_above_caption(gray, caption, lines))
            if not box or any(overlap(box, region) for region in definitions + illustrations):
                continue
            # Keep the original crop when the new bounds only cover part of it.
            if any(0 < overlap(box, photo) < area(photo) * 0.85 for photo in photos):
                continue
            if any(overlap(box, photo) >= area(box) * 0.94 for photo in photos):
                continue
        if not any(overlap(box, previous) >= area(box) * 0.9 for previous in illustrations):
            illustrations.append(box)
            used_captions.append(caption)

    claimed = definitions + illustrations
    illustrations.extend(box for box in photos if not any(overlap(box, region) >= area(box) * 0.5 for region in claimed))
    return definitions, illustrations
