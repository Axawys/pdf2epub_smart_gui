#pragma once

#include <QString>

class QTemporaryDir;

QString booksDirectory();
QString exportDirectory(const QString &books);
QString extractWorker(const QTemporaryDir &temporary);
