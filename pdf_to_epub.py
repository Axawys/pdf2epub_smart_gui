"""Batch conversion and printed TOC repair for books."""

import argparse
import json
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import sys
from tempfile import TemporaryDirectory
from xml.etree import ElementTree
from zipfile import BadZipFile

from epub_toc import repaired_epub, write_epub


DIRECTORY = Path(os.environ.get("BOOKCONVERT_HOME", Path(__file__).resolve().parent.parent)).resolve()
PDF_DIRECTORY = DIRECTORY / "PDF"
EPUB_DIRECTORY = DIRECTORY / "EPUB"
MINERU_ENV = DIRECTORY / ".mineru"
MINERU_VERSION = "4.2.3"
MINERU_WORKER = """
import sys
from pathlib import Path
from mineru import parse
from mineru.render import render_epub

source, output, title, author, language, tier, ocr_mode = sys.argv[1:]
print(f'Разбор PDF — {source}', flush=True)
result = parse(Path(source), tier=tier, ocr_mode=ocr_mode)
epub = render_epub(
    result.middle_json, title=title,
    authors=(author,) if author else (), language=language,
)
Path(output).write_bytes(epub)
"""


def options():
    parser = argparse.ArgumentParser(
        prog="mineru-to-epub.sh",
        description="Экспорт PDF в EPUB и очистка печатного оглавления.",
        epilog="Без путей скрипт читает книги из папки PDF и сохраняет результаты в EPUB. Готовые книги пропускаются.",
    )
    parser.add_argument("paths", nargs="*", type=Path, metavar="ПУТЬ", help="PDF-файлы или папки с PDF")
    parser.add_argument("--engine", choices=("mineru", "poppler"), default="mineru",
                        help="mineru по умолчанию, poppler для PDF с текстовым слоем без интернета")
    parser.add_argument("--tier", choices=("basic", "flash"), default="basic", help="режим MinerU")
    parser.add_argument("--ocr-mode", choices=("auto", "txt", "ocr"), default="auto", help="режим OCR MinerU")
    parser.add_argument("--output-dir", "-o", type=Path, metavar="ПАПКА", help="куда сохранять EPUB")
    parser.add_argument("--recursive", "-r", action="store_true", help="включить вложенные папки")
    parser.add_argument("--overwrite", action="store_true", help="заменять существующие результаты")
    parser.add_argument("--lang", metavar="КОД", help="язык EPUB, например ru или en")
    parser.add_argument("--title", metavar="НАЗВАНИЕ", help="название при экспорте одного PDF")
    parser.add_argument("--author", metavar="ИМЯ", help="автор при экспорте одного PDF")
    parser.add_argument("--fix-toc", action="store_true", help="исправить оглавление в указанных EPUB на месте")
    parser.add_argument("--json", action="store_true", help="выводить события прогресса в JSON Lines")
    args = sys.argv[1:]
    if args and args[0] in {"basic", "flash"} and not Path(args[0]).exists():
        args = ["--tier", *args]
    config = parser.parse_intermixed_args(args)
    if config.fix_toc and (not config.paths or config.output_dir or config.title or config.author or config.lang):
        parser.error("Для --fix-toc укажите существующие EPUB-файлы или их папки.")
    if config.lang and not re.fullmatch(r"[a-zA-Z]{2,8}(?:-[a-zA-Z0-9]{1,8})*", config.lang):
        parser.error("Укажите язык в формате ru, en или en-US.")
    return config


def event(config, kind, **fields):
    if config.json:
        print(json.dumps({"event": kind, **fields}, ensure_ascii=False), flush=True)


def collect(paths, suffix, recursive):
    files = {}
    errors = []
    for path in paths:
        if path.is_dir():
            candidates = path.rglob("*") if recursive else path.iterdir()
            files.update(dict.fromkeys(sorted(file.resolve() for file in candidates
                                             if file.suffix.lower() == suffix and file.is_file())))
        elif path.is_file() and path.suffix.lower() == suffix:
            files[path.resolve()] = None
        else:
            errors.append(f"Нужен существующий файл {suffix} или каталог — {path}")
    return list(files), errors


def metadata(source):
    if not shutil.which("pdfinfo"):
        return {}
    result = subprocess.run(["pdfinfo", str(source)], text=True, encoding="utf-8", errors="replace",
                            capture_output=True, env={**os.environ, "LC_ALL": "C.UTF-8"})
    return {key: value.strip() for line in result.stdout.splitlines()
            for key, separator, value in [line.partition(":")] if separator and value.strip()}


def mineru_python():
    binary = MINERU_ENV / "bin" / "python"
    if binary.is_file():
        check = 'from importlib.metadata import version; import sys; sys.exit(version("mineru") != sys.argv[1])'
        if subprocess.run([str(binary), "-c", check, MINERU_VERSION], capture_output=True).returncode == 0:
            return binary
    uv = shutil.which("uv")
    if not uv:
        raise ValueError("Для установки MinerU нужен uv.")
    if not binary.is_file():
        subprocess.run([uv, "venv", "--python", "3.12", str(MINERU_ENV)], check=True)
    subprocess.run([uv, "pip", "install", "--python", str(binary), f"mineru=={MINERU_VERSION}"], check=True)
    return binary


def convert(source, config, mineru):
    fields = metadata(source)
    title = config.title or fields.get("Title") or source.stem
    author = config.author or fields.get("Author") or ""
    language = config.lang
    if config.engine == "poppler":
        from poppler_epub import convert as convert_poppler
        def report(stage, current=0, total=0):
            event(config, "progress", source=str(source), stage=stage, current=current, total=total)
        return convert_poppler(source, title, author, language, report if config.json else None,
                               int(fields.get("Pages", "0")))
    if not language and re.search(r"[А-Яа-яЁё]", title):
        language = "ru"
    env = {**os.environ, "MINERU_TELEMETRY_DISABLED": "1"}
    env.setdefault("MINERU_MODEL_ONNX_DEVICE", "cpu")
    with TemporaryDirectory(prefix="mineru-epub-") as work:
        output = Path(work) / "book.epub"
        event(config, "progress", source=str(source), stage="mineru", current=0, total=0)
        subprocess.run([str(mineru), "-c", MINERU_WORKER, str(source), str(output), title, author,
                        language or "und", config.tier, config.ocr_mode], env=env, check=True,
                       stdout=sys.stderr if config.json else None)
        return output.read_bytes()


def repair_existing(files, config):
    failures = 0
    for path in files:
        try:
            result, count = repaired_epub(path.read_bytes())
            if count:
                write_epub(path, result, overwrite=True)
            event(config, "result", source=str(path), status="complete", output=str(path), rows=count)
            if not config.json:
                print(f"{path} — исправлено строк оглавления: {count}", flush=True)
        except (OSError, ValueError, KeyError, BadZipFile, ElementTree.ParseError) as error:
            print(f"{path} — {error}", file=sys.stderr)
            event(config, "result", source=str(path), status="failed", detail=str(error))
            failures += 1
    return failures


def convert_batch(files, config):
    if (config.title or config.author) and len(files) != 1:
        raise ValueError("Параметры --title и --author можно задать только для одного PDF.")
    jobs = {}
    for source in files:
        suffix = " (MinerU).epub" if config.engine == "mineru" else ".epub"
        if config.output_dir:
            directory = config.output_dir.resolve()
        elif source.is_relative_to(PDF_DIRECTORY):
            directory = EPUB_DIRECTORY / source.parent.relative_to(PDF_DIRECTORY)
        elif source.parent == DIRECTORY and EPUB_DIRECTORY.is_dir():
            directory = EPUB_DIRECTORY
        else:
            directory = source.parent
        output = directory / (source.stem + suffix)
        if output in jobs:
            raise ValueError(f"Одинаковое имя EPUB для {jobs[output]} и {source} — {output}")
        jobs[output] = source
    pending = []
    for output, source in jobs.items():
        if output.exists() and not config.overwrite:
            event(config, "result", source=str(source), status="skipped", output=str(output))
            if not config.json:
                print(f"Пропуск, EPUB уже существует — {output}", flush=True)
        else:
            pending.append((output, source))
    if not pending:
        return 0
    if config.engine == "poppler" and not all(shutil.which(cmd) for cmd in ("pdftohtml", "pdftoppm")):
        raise ValueError("Для локального режима нужны pdftohtml и pdftoppm из Poppler.")
    if config.engine == "mineru":
        event(config, "progress", source="", stage="setup", current=0, total=0)
        mineru = mineru_python()
    else:
        mineru = None
    failures = 0
    for output, source in pending:
        try:
            event(config, "started", source=str(source))
            if not config.json:
                print(f"Обработка — {source}", flush=True)
            data = convert(source, config, mineru)
            event(config, "progress", source=str(source), stage="toc", current=0, total=0)
            data, count = repaired_epub(data)
            event(config, "progress", source=str(source), stage="write", current=0, total=0)
            output.parent.mkdir(parents=True, exist_ok=True)
            write_epub(output, data, overwrite=config.overwrite)
            event(config, "result", source=str(source), status="complete", output=str(output), rows=count)
            if not config.json:
                print(f"Готово — {output}. Исправлено строк оглавления: {count}", flush=True)
        except (OSError, ValueError, KeyError, BadZipFile, ElementTree.ParseError, subprocess.CalledProcessError) as error:
            message = f"программа завершилась с кодом {error.returncode}" if isinstance(error, subprocess.CalledProcessError) else error
            print(f"{source} — {message}", file=sys.stderr)
            event(config, "result", source=str(source), status="failed", detail=str(message))
            failures += 1
    return failures


def main():
    config = options()
    suffix = ".epub" if config.fix_toc else ".pdf"
    book_directory = EPUB_DIRECTORY if config.fix_toc else PDF_DIRECTORY
    paths = config.paths or [book_directory if book_directory.is_dir() else DIRECTORY]
    if not config.recursive and book_directory.is_dir() and any(path.resolve() == DIRECTORY for path in paths):
        paths = [*paths, book_directory]
    files, errors = collect(paths, suffix, config.recursive)
    for error in errors:
        print(error, file=sys.stderr)
    if not files:
        print(f"Файлы {suffix} не найдены.", file=sys.stderr)
        return 1
    try:
        failed = repair_existing(files, config) if config.fix_toc else convert_batch(files, config)
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        if isinstance(error, subprocess.CalledProcessError):
            print("Установка MinerU завершилась ошибкой. Подробности выше.", file=sys.stderr)
        else:
            print(error, file=sys.stderr)
        return 1
    return int(bool(failed or errors))


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, signal.default_int_handler)
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(130)
