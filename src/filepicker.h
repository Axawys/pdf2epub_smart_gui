#pragma once

#include <QObject>
#include <QUrl>

class FilePicker : public QObject {
    Q_OBJECT

public:
    enum Kind { PdfFiles, Folder, ReviewEpub, ReviewPdf };
    using QObject::QObject;
    virtual void open(Kind kind, const QString &title, const QString &initialFolder) = 0;

signals:
    void selected(const QList<QUrl> &urls);
    void failed(const QString &message);
    void cancelled();
};
