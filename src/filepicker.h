#pragma once

#include <QObject>
#include <QUrl>

class FilePicker : public QObject {
    Q_OBJECT

public:
    using QObject::QObject;
    virtual void open(bool directory, const QString &title, const QString &initialFolder) = 0;

signals:
    void selected(bool directory, const QList<QUrl> &urls);
    void failed(const QString &message);
    void cancelled();
};
