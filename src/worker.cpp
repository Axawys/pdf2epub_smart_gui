#include "worker.h"

#include <QCoreApplication>
#include <QDir>
#include <QFile>
#include <QFileInfo>
#include <QStandardPaths>
#include <QTemporaryDir>

QString booksDirectory()
{
    const auto configured = qEnvironmentVariable("BOOKCONVERT_HOME");
    if (!configured.isEmpty())
        return QFileInfo(configured).absoluteFilePath();
    const auto executable = QDir(QCoreApplication::applicationDirPath());
    const auto local = QDir::cleanPath(executable.absoluteFilePath("../.."));
    const auto documents = QStandardPaths::writableLocation(QStandardPaths::DocumentsLocation);
    for (const auto &candidate : {local, documents + "/Books"}) {
        if (QDir(candidate + "/PDF").exists() && QDir(candidate + "/EPUB").exists())
            return candidate;
    }
    const auto appData = QStandardPaths::writableLocation(QStandardPaths::AppLocalDataLocation);
    return appData.isEmpty() ? QDir::homePath() : appData;
}

QString exportDirectory(const QString &books)
{
    const auto local = QDir(books).filePath("EPUB");
    if (QDir(local).exists())
        return local;
    const auto documents = QStandardPaths::writableLocation(QStandardPaths::DocumentsLocation);
    return QDir(documents).exists() ? documents : QDir::homePath();
}

QString extractWorker(const QTemporaryDir &temporary)
{
    if (!temporary.isValid())
        return {};
    for (const auto &name : {"pdf_to_epub.py", "epub_toc.py", "epub_review.py", "poppler_epub.py", "poppler_images.py",
                             "scan_ocr.py", "scan_layout.py"}) {
        if (!QFile::copy(QString(":/worker/") + name, temporary.filePath(name)))
            return {};
    }
    return temporary.filePath("pdf_to_epub.py");
}
