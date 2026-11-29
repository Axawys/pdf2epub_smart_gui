"""Extract source images efficiently when the local Poppler bindings are available."""

from collections import defaultdict
from io import BytesIO
from pathlib import Path
import re
import shutil
import subprocess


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

    def page_figures(self, number, width, height, has_text, assets):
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
            if large_image and has_text:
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
            image_width = min(100, max(10, round(item_width / width * 130)))
            top = area.y1 + height - crop.y2
            output.append((top, f'<figure><img src="{name}" alt="" style="width: {image_width}%"/></figure>'))
        return output
