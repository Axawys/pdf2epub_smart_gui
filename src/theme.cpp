// Live accent and rounding follow the Omacut theme pattern (MIT, David Heinemeier Hansson).
#include "theme.h"

#include <QDir>
#include <QFile>
#include <QFileInfo>
#include <QJsonDocument>
#include <QJsonObject>
#include <QRegularExpression>
#include <cmath>

Theme::Theme(QObject *parent, const QString &directory)
    : QObject(parent), m_directory(directory.isEmpty() ? QDir::homePath() + "/.local/state/omarchy/current" : directory)
{
    m_debounce.setSingleShot(true);
    m_debounce.setInterval(120);
    connect(&m_watcher, &QFileSystemWatcher::fileChanged, this, [this] { m_debounce.start(); });
    connect(&m_watcher, &QFileSystemWatcher::directoryChanged, this, [this] { m_debounce.start(); });
    connect(&m_debounce, &QTimer::timeout, this, &Theme::reload);

    connect(&m_rounding, &QProcess::finished, this, [this](int code, auto status) {
        const auto value = QJsonDocument::fromJson(m_rounding.readAllStandardOutput()).object().value("int");
        if (code != 0 || status != QProcess::NormalExit || !value.isDouble())
            return;
        const auto radius = qBound(0, value.toInt(), 28);
        if (m_radius != radius) {
            m_radius = radius;
            emit changed();
        }
    });
    m_roundingTimer.setInterval(3000);
    connect(&m_roundingTimer, &QTimer::timeout, this, &Theme::refreshRounding);
    if (!qEnvironmentVariableIsEmpty("HYPRLAND_INSTANCE_SIGNATURE"))
        m_roundingTimer.start();
    reload();
}

QColor Theme::accentText() const
{
    const auto linear = [](double value) {
        return value <= .04045 ? value / 12.92 : std::pow((value + .055) / 1.055, 2.4);
    };
    const auto luminance = .2126 * linear(m_accent.redF()) + .7152 * linear(m_accent.greenF())
        + .0722 * linear(m_accent.blueF());
    return luminance > .179 ? QColor(Qt::black) : QColor(Qt::white);
}

void Theme::reload()
{
    const auto old = m_watcher.files() + m_watcher.directories();
    if (!old.isEmpty())
        m_watcher.removePaths(old);
    const auto theme = m_directory + "/theme";
    const auto colors = theme + "/colors.toml";
    for (const auto &path : {QFileInfo(m_directory).absolutePath(), m_directory, theme, colors})
        if (QFileInfo::exists(path))
            m_watcher.addPath(path);

    QColor accent("#ffd60a");
    QFile file(colors);
    if (file.open(QIODevice::ReadOnly)) {
        static const QRegularExpression pattern(
            R"re(^\s*accent\s*=\s*["'](#[0-9a-fA-F]{6})["'])re", QRegularExpression::MultilineOption);
        const auto match = pattern.match(QString::fromUtf8(file.readAll()));
        if (match.hasMatch())
            accent = QColor(match.captured(1));
    }
    if (m_accent != accent) {
        m_accent = accent;
        emit changed();
    }
    refreshRounding();
}

void Theme::refreshRounding()
{
    if (qEnvironmentVariableIsEmpty("HYPRLAND_INSTANCE_SIGNATURE") || m_rounding.state() != QProcess::NotRunning)
        return;
    m_rounding.start("hyprctl", {"-j", "getoption", "decoration:rounding"});
    QTimer::singleShot(1000, &m_rounding, [this] {
        if (m_rounding.state() != QProcess::NotRunning)
            m_rounding.kill();
    });
}
