#pragma once

#include <QColor>
#include <QFileSystemWatcher>
#include <QObject>
#include <QProcess>
#include <QTimer>

class Theme final : public QObject {
    Q_OBJECT
    Q_PROPERTY(QColor accent READ accent NOTIFY changed)
    Q_PROPERTY(QColor accentText READ accentText NOTIFY changed)
    Q_PROPERTY(int radius READ radius NOTIFY changed)

public:
    explicit Theme(QObject *parent = nullptr, const QString &directory = {});
    QColor accent() const { return m_accent; }
    QColor accentText() const;
    int radius() const { return m_radius; }

signals:
    void changed();

private:
    void reload();
    void refreshRounding();
    QString m_directory;
    QColor m_accent{"#ffd60a"};
    int m_radius = 0;
    QFileSystemWatcher m_watcher;
    QTimer m_debounce;
    QTimer m_roundingTimer;
    QProcess m_rounding;
};
