#include "translator.h"

#include <QDir>
#include <QFile>
#include <QFileInfo>
#include <QJsonDocument>
#include <QLocale>
#include <QRegularExpression>

Translator::Translator(QObject *parent, const QString &file)
    : QTranslator(parent), m_file(file.isEmpty() ? QDir::homePath() + "/.config/omarchy/language" : file)
{
    connect(&m_watcher, &QFileSystemWatcher::fileChanged, this, &Translator::reload);
    connect(&m_watcher, &QFileSystemWatcher::directoryChanged, this, &Translator::reload);
    reload();
}

bool Translator::mirrored() const
{
    return QLocale(m_language).textDirection() == Qt::RightToLeft;
}

void Translator::reload()
{
    const auto watched = m_watcher.files() + m_watcher.directories();
    if (!watched.isEmpty())
        m_watcher.removePaths(watched);
    for (const auto &path : {QFileInfo(m_file).absolutePath(), m_file}) {
        if (QFileInfo::exists(path))
            m_watcher.addPath(path);
    }

    QFile setting(m_file);
    QString language = "ru";
    if (setting.open(QIODevice::ReadOnly)) {
        const QString value = QString::fromUtf8(setting.readAll()).trimmed();
        static const QRegularExpression syntax("^[a-zA-Z]{2,3}(?:[-_][a-zA-Z0-9]{2,8})*$");
        if (syntax.match(value).hasMatch())
            language = value;
    }
    if (language == m_language)
        return;
    m_language = language;
    QFile strings(":/i18n/" + language.section(QRegularExpression("[-_]"), 0, 0).toLower() + ".json");
    m_strings = strings.open(QIODevice::ReadOnly) ? QJsonDocument::fromJson(strings.readAll()).object() : QJsonObject();
    QLocale::setDefault(QLocale(m_language));
    emit changed();
}

QString Translator::translate(const char *, const char *sourceText, const char *, int) const
{
    return m_strings.value(QString::fromUtf8(sourceText)).toString();
}
