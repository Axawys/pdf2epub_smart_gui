#pragma once

#include <QFileSystemWatcher>
#include <QJsonObject>
#include <QTranslator>

class Translator final : public QTranslator {
    Q_OBJECT
    Q_PROPERTY(QString language READ language NOTIFY changed)
    Q_PROPERTY(bool mirrored READ mirrored NOTIFY changed)

public:
    explicit Translator(QObject *parent = nullptr, const QString &file = {});
    QString language() const { return m_language; }
    bool mirrored() const;
    bool isEmpty() const override { return false; }
    QString translate(const char *context, const char *sourceText, const char *disambiguation, int n) const override;

signals:
    void changed();

private:
    void reload();
    QString m_file;
    QString m_language;
    QJsonObject m_strings;
    QFileSystemWatcher m_watcher;
};
