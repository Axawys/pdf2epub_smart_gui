// Uses the XDG request pattern from Omacut (MIT, David Heinemeier Hansson).
#include "portalfilepicker.h"

#include <QDBusConnection>
#include <QDBusMetaType>
#include <QDBusObjectPath>
#include <QDBusPendingCallWatcher>
#include <QDBusPendingReply>
#include <QFile>
#include <QRandomGenerator>

namespace {
constexpr auto Service = "org.freedesktop.portal.Desktop";
constexpr auto Request = "org.freedesktop.portal.Request";

struct Rule {
    uint field;
    QString value;
};
struct Filter {
    QString name;
    QList<Rule> rules;
};

QDBusArgument &operator<<(QDBusArgument &arg, const Rule &rule)
{
    arg.beginStructure();
    arg << rule.field << rule.value;
    arg.endStructure();
    return arg;
}

const QDBusArgument &operator>>(const QDBusArgument &arg, Rule &rule)
{
    arg.beginStructure();
    arg >> rule.field >> rule.value;
    arg.endStructure();
    return arg;
}

QDBusArgument &operator<<(QDBusArgument &arg, const Filter &filter)
{
    arg.beginStructure();
    arg << filter.name << filter.rules;
    arg.endStructure();
    return arg;
}

const QDBusArgument &operator>>(const QDBusArgument &arg, Filter &filter)
{
    arg.beginStructure();
    arg >> filter.name >> filter.rules;
    arg.endStructure();
    return arg;
}
}

PortalFilePicker::~PortalFilePicker()
{
    if (!m_path.isEmpty()) {
        auto message = QDBusMessage::createMethodCall(Service, m_path, Request, "Close");
        QDBusConnection::sessionBus().asyncCall(message);
        disconnectResponse();
    }
}

bool PortalFilePicker::subscribe(const QString &path)
{
    m_path = path;
    return QDBusConnection::sessionBus().connect(Service, m_path, Request, "Response",
                                                 this, SLOT(response(uint,QVariantMap)));
}

void PortalFilePicker::disconnectResponse()
{
    if (m_path.isEmpty())
        return;
    QDBusConnection::sessionBus().disconnect(Service, m_path, Request, "Response",
                                             this, SLOT(response(uint,QVariantMap)));
    m_path.clear();
}

void PortalFilePicker::open(Kind kind, const QString &title, const QString &initialFolder)
{
    const auto bus = QDBusConnection::sessionBus();
    if (!bus.isConnected()) {
        emit failed(tr("The desktop file picker is unavailable."));
        return;
    }
    disconnectResponse();
    const auto generation = ++m_generation;
    auto sender = bus.baseService().mid(1);
    sender.replace('.', '_');
    const auto token = QStringLiteral("bookconvert_%1").arg(QRandomGenerator::global()->generate64());
    if (!subscribe(QStringLiteral("/org/freedesktop/portal/desktop/request/%1/%2").arg(sender, token))) {
        disconnectResponse();
        emit failed(tr("The desktop file picker is unavailable."));
        return;
    }

    auto folder = QFile::encodeName(initialFolder);
    folder.append('\0');
    QVariantMap options{{"handle_token", token}, {"modal", true}, {"multiple", kind == PdfFiles},
                        {"directory", kind == Folder}, {"current_folder", folder}};
    if (kind != Folder) {
        qDBusRegisterMetaType<Rule>();
        qDBusRegisterMetaType<QList<Rule>>();
        qDBusRegisterMetaType<Filter>();
        qDBusRegisterMetaType<QList<Filter>>();
        const QList<Filter> filters{kind == ReviewEpub
            ? Filter{tr("EPUB books"), {{1, "application/epub+zip"}, {0, "*.[eE][pP][uU][bB]"}}}
            : Filter{tr("PDF documents"), {{1, "application/pdf"}, {0, "*.[pP][dD][fF]"}}}};
        options.insert("filters", QVariant::fromValue(filters));
    }

    auto call = QDBusMessage::createMethodCall(Service, "/org/freedesktop/portal/desktop",
                                               "org.freedesktop.portal.FileChooser", "OpenFile");
    call << QString() << title << options;
    auto *pending = new QDBusPendingCallWatcher(bus.asyncCall(call), this);
    connect(pending, &QDBusPendingCallWatcher::finished, this, [this, generation](auto *watcher) {
        const QDBusPendingReply<QDBusObjectPath> reply = *watcher;
        watcher->deleteLater();
        if (generation != m_generation || m_path.isEmpty())
            return;
        if (reply.isError()) {
            disconnectResponse();
            emit failed(tr("The desktop file picker could not be opened.") + "\n" + reply.error().message());
            return;
        }
        const QString path = reply.value().path();
        if (path != m_path) {
            disconnectResponse();
            if (!subscribe(path)) {
                disconnectResponse();
                emit failed(tr("The desktop file picker is unavailable."));
            }
        }
    });
}

void PortalFilePicker::response(uint result, const QVariantMap &data)
{
    disconnectResponse();
    if (result == 1) {
        emit cancelled();
        return;
    }
    if (result != 0) {
        emit failed(tr("The desktop file picker could not return the selection."));
        return;
    }
    QList<QUrl> urls;
    for (const auto &value : data.value("uris").toStringList())
        urls.append(QUrl(value));
    emit selected(urls);
}
