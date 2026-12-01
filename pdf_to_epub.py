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
from xml.etree import ElementTree
from zipfile import BadZipFile

from epub_toc import repaired_epub, write_epub


DIRECTORY = Path(os.environ.get("BOOKCONVERT_HOME", Path(__file__).resolve().parent.parent)).resolve()
PDF_DIRECTORY = DIRECTORY / "PDF"
EPUB_DIRECTORY = DIRECTORY / "EPUB"


def options():
    parser = argparse.ArgumentParser(
        prog="pdf-to-epub.sh",
        description="Экспорт PDF в EPUB и очистка печатного оглавления.",
        epilog="Без путей скрипт читает книги из папки PDF и сохраняет результаты в EPUB. Готовые книги пропускаются.",
    )
    parser.add_argument("paths", nargs="*", type=Path, metavar="ПУТЬ", help="PDF-файлы или папки с PDF")
    parser.add_argument("--engine", choices=("poppler",), help=argparse.SUPPRESS)
    parser.add_argument("--output-dir", "-o", type=Path, metavar="ПАПКА", help="куда сохранять EPUB")
    parser.add_argument("--recursive", "-r", action="store_true", help="включить вложенные папки")
    parser.add_argument("--overwrite", action="store_true", help="заменять существующие результаты")
    parser.add_argument("--lang", metavar="КОД", help="язык EPUB, например ru или en")
    parser.add_argument("--title", metavar="НАЗВАНИЕ", help="название при экспорте одного PDF")
    parser.add_argument("--author", metavar="ИМЯ", help="автор при экспорте одного PDF")
    parser.add_argument("--fix-toc", action="store_true", help="исправить оглавление в указанных EPUB на месте")
    parser.add_argument("--json", action="store_true", help="выводить события прогресса в JSON Lines")
    config = parser.parse_intermixed_args()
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


def convert(source, config):
    from poppler_epub import convert as convert_poppler

    fields = metadata(source)
    title = config.title or fields.get("Title") or source.stem
    author = config.author or fields.get("Author") or ""

    def report(stage, current=0, total=0):
        event(config, "progress", source=str(source), stage=stage, current=current, total=total)

    return convert_poppler(source, title, author, config.lang, report if config.json else None,
                           int(fields.get("Pages", "0")), DIRECTORY)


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
        if config.output_dir:
            directory = config.output_dir.resolve()
        elif source.is_relative_to(PDF_DIRECTORY):
            directory = EPUB_DIRECTORY / source.parent.relative_to(PDF_DIRECTORY)
        elif source.parent == DIRECTORY and EPUB_DIRECTORY.is_dir():
            directory = EPUB_DIRECTORY
        else:
            directory = source.parent
        output = directory / (source.stem + ".epub")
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
    if not all(shutil.which(cmd) for cmd in ("pdftohtml", "pdftoppm")):
        raise ValueError("Для конвертации нужны pdftohtml и pdftoppm из Poppler.")
    failures = 0
    for output, source in pending:
        try:
            event(config, "started", source=str(source))
            if not config.json:
                print(f"Обработка — {source}", flush=True)
            data = convert(source, config)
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
    except (OSError, ValueError) as error:
        print(error, file=sys.stderr)
        return 1
    return int(bool(failed or errors))


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, signal.default_int_handler)
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(130)
