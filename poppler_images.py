"""Extract source images efficiently when the local Poppler bindings are available."""

from collections import defaultdict
from io import BytesIO
from math import ceil
from pathlib import Path
import re
import shutil
import subprocess

from scan_layout import contains, normalized_box

IMAGE_BUDGET = 8_800_000


def optimized_image(name, payload, edge, quality, image_module):
    try:
        with image_module.open(BytesIO(payload)) as source:
            source.load()
            picture = source.copy()
            picture.thumbnail((edge, edge), image_module.Resampling.LANCZOS)
            alpha = picture.convert("RGBA").getchannel("A") if "A" in picture.getbands() or "transparency" in source.info else None
            if alpha is not None and alpha.getextrema()[0] == 255:
                alpha = None
            if alpha is None:
                picture = picture.convert("L" if picture.mode in {"1", "L"} else "RGB")
                buffer = BytesIO()
                picture.save(buffer, format="JPEG", quality=quality, optimize=True)
                candidates = [(name, payload), (str(Path(name).with_suffix(".jpg")), buffer.getvalue())]
            else:
                picture = picture.convert("RGBA")
                candidates = [(name, payload)]
            if source.format == "PNG" or picture.mode != "RGB":
                buffer = BytesIO()
                picture.quantize(colors=128, dither=image_module.Dither.NONE).save(buffer, format="PNG", optimize=True)
                candidates.append((str(Path(name).with_suffix(".png")), buffer.getvalue()))
            return min(candidates, key=lambda pair: len(pair[1]))
    except (OSError, ValueError):
        return name, payload


def compact_images(assets, report=None):
    """Deduplicate images and reduce large collections within reading-size limits."""
    unique = {}
    aliases = {}
    for name, payload in assets.items():
        aliases[name] = unique.setdefault(payload, name)
    originals = {name: payload for payload, name in unique.items()}
    if sum(map(len, originals.values())) <= IMAGE_BUDGET:
        return originals, aliases
    try:
        from PIL import Image
    except ImportError:
        return originals, aliases
    profiles = [(1000, 75), (820, 68), (680, 64)]
    if report:
        report("optimize")
    for edge, quality in profiles:
        compressed = {}
        renamed = {}
        for name, payload in originals.items():
            if name == "cover.jpg" or name.startswith("title-page-"):
                target, data = name, payload
            else:
                target, data = optimized_image(name, payload, edge, quality, Image)
            compressed[target] = data
            renamed[name] = target
        if sum(map(len, compressed.values())) <= IMAGE_BUDGET:
            break
    return compressed, {name: renamed[base] for name, base in aliases.items()}


class NativeImages:
    @classmethod
    def open(cls, source, work):
        if source.stat().st_size < 20 * 1024**2 or not shutil.which("pdfimages"):
            return None
        try:
            import gi
            from PIL import Image

            gi.require_version("Poppler", "0.18")
            gi.require_foreign("cairo")
            from gi.repository import GLib, Poppler
        except (ImportError, ValueError):
            return None

        try:
            document = Poppler.Document.new_from_file(source.as_uri(), None)
        except GLib.Error:
            return None
        return cls(document, Image, work)

    def __init__(self, document, image, work):
        self.document = document
        self.image = image
        self.work = work
        self.files = defaultdict(list)

    def extract(self, source):
        prefix = self.work / "raw"
        subprocess.run(["pdfimages", "-all", "-p", str(source), str(prefix)],
                       check=True, stderr=subprocess.DEVNULL)
        for file in self.work.glob("raw-*"):
            match = re.fullmatch(r"raw-(\d+)-(\d+)", file.stem)
            if match and file.suffix not in {".jb2g", ".params"}:
                self.files[int(match.group(1))].append(file)
        for files in self.files.values():
            files.sort(key=lambda file: int(file.stem.rsplit("-", 1)[1]))

    def image_boxes(self, number):
        page = self.document.get_page(number - 1)
        return [(area.x1, area.y1, area.x2, area.y2)
                for item in page.get_image_mapping() if (area := item.area)]

    def has_full_page_image(self, number):
        page = self.document.get_page(number - 1)
        width, height = page.get_size()
        for left, top, right, bottom in self.image_boxes(number):
            covered_width = min(width, right) - max(0, left)
            covered_height = min(height, bottom) - max(0, top)
            if covered_width >= width * 0.9 and covered_height >= height * 0.9:
                return True
        return False

    def raw_payload(self, path, large_image):
        if path.suffix in {".jpg", ".png"}:
            return path.suffix, path.read_bytes()
        if path.suffix == ".jb2e" and shutil.which("jbig2dec"):
            shared = path.with_suffix(".jb2g")
            sources = [str(shared), str(path)] if shared.exists() else [str(path)]
            result = subprocess.run(["jbig2dec", "-q", "-e", "-t", "png", "-o", "-", *sources],
                                    capture_output=True)
            if result.returncode == 0 and result.stdout.startswith(b"\x89PNG\r\n\x1a\n"):
                return ".png", result.stdout
        if path.suffix in {".jp2", ".tif", ".tiff", ".ppm", ".pbm"}:
            with self.image.open(path) as image:
                if path.suffix == ".jp2" and large_image and max(image.size) > 1950:
                    image.reduce = 1
                output = BytesIO()
                if image.mode in {"1", "RGBA", "LA"}:
                    image.save(output, format="PNG")
                    return ".png", output.getvalue()
                image.convert("RGB").save(output, format="JPEG", quality=91)
                return ".jpg", output.getvalue()
        return None

    def render_picture(self, number):
        import cairo

        page = self.document.get_page(number - 1)
        width, height = page.get_size()
        scale = 2
        surface = cairo.ImageSurface(cairo.FORMAT_RGB24, ceil(width * scale), ceil(height * scale))
        context = cairo.Context(surface)
        context.set_source_rgb(1, 1, 1)
        context.paint()
        context.scale(scale, scale)
        buffer = BytesIO()
        try:
            page.render(context)
            surface.write_to_png(buffer)
        except cairo.Error:
            return None
        buffer.seek(0)
        with self.image.open(buffer) as image:
            return image.convert("RGB")

    def page_figures(self, number, width, height, has_text, assets, excluded=(), crops=None):
        native_page = self.document.get_page(number - 1)
        same_page = self.files.get(number, [])
        if not same_page:
            return []
        mappings = sorted(native_page.get_image_mapping(), key=lambda item: item.image_id)
        if not mappings:
            return []
        crop = native_page.get_crop_box()
        output = []
        matched = len(same_page) == len(mappings)
        for index, item in enumerate(mappings):
            area = item.area
            item_width, item_height = area.x2 - area.x1, area.y2 - area.y1
            if min(item_width, item_height) < 4:
                continue
            large_image = item_width * item_height > width * height * 0.8
            top = area.y1 + height - crop.y2
            box = (area.x1, top, area.x2, top + item_height)
            if (large_image and (has_text or excluded)) or any(contains(region, box) for region in excluded):
                continue
            path = same_page[index] if matched else None
            if path is None and large_image:
                large_files = [file for file in same_page if file.suffix in {".jp2", ".jpg"}]
                if large_files:
                    path = max(large_files, key=lambda file: file.stat().st_size)
            try:
                raw = self.raw_payload(path, large_image) if path is not None else None
            except (OSError, ValueError, RuntimeError):
                raw = None
            if raw is None:
                surface = native_page.get_image(item.image_id)
                if surface is None:
                    continue
                buffer = BytesIO()
                surface.write_to_png(buffer)
                raw = ".png", buffer.getvalue()
            extension, data = raw
            name = f"image-{number}-{index + 1}{extension}"
            assets[name] = data
            if crops is not None:
                crops[name] = (number, normalized_box(box, width, height), False)
            image_width = min(100, max(10, round(item_width / width * 130)))
            output.append((top, f'<figure><img src="{name}" alt="" style="width: {image_width}%"/></figure>'))
        return output
