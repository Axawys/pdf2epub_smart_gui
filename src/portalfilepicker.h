#pragma once

#include "filepicker.h"

#include <QDBusMessage>
#include <QVariantMap>

class PortalFilePicker final : public FilePicker {
    Q_OBJECT

public:
    using FilePicker::FilePicker;
    ~PortalFilePicker() override;
    void open(Kind kind, const QString &title, const QString &initialFolder) override;

private slots:
    void response(uint result, const QVariantMap &data);

private:
    bool subscribe(const QString &path);
    void disconnectResponse();

    QString m_path;
    quint64 m_generation = 0;
};
