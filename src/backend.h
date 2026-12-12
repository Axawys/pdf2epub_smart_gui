#pragma once

#include "filepicker.h"

#include <QAbstractListModel>
#include <QByteArray>
#include <QProcess>
#include <QTemporaryDir>
#include <QUrl>
#include <QVariantMap>

class QJsonObject;

class Backend final : public QAbstractListModel {
    Q_OBJECT
    Q_PROPERTY(int count READ count NOTIFY queueChanged)
    Q_PROPERTY(QString outputDirectory READ outputDirectory NOTIFY outputDirectoryChanged)
    Q_PROPERTY(QString displayOutputDirectory READ displayOutputDirectory NOTIFY outputDirectoryChanged)
    Q_PROPERTY(bool running READ running NOTIFY activityChanged)
    Q_PROPERTY(bool picking READ picking NOTIFY activityChanged)
    Q_PROPERTY(int completed READ completed NOTIFY progressChanged)
    Q_PROPERTY(int stageCurrent READ stageCurrent NOTIFY progressChanged)
    Q_PROPERTY(int stageTotal READ stageTotal NOTIFY progressChanged)
    Q_PROPERTY(QString stage READ stage NOTIFY progressChanged)
    Q_PROPERTY(QString currentBook READ currentBook NOTIFY progressChanged)
    Q_PROPERTY(int succeeded READ succeeded NOTIFY progressChanged)
    Q_PROPERTY(int skipped READ skipped NOTIFY progressChanged)
    Q_PROPERTY(int failed READ failed NOTIFY progressChanged)
    Q_PROPERTY(QString outcome READ outcome NOTIFY progressChanged)
    Q_PROPERTY(QString problem READ problem NOTIFY progressChanged)
    Q_PROPERTY(bool pending READ pending NOTIFY queueChanged)
    Q_PROPERTY(bool reviewing READ reviewing NOTIFY reviewChanged)
    Q_PROPERTY(QVariantMap review READ review NOTIFY reviewChanged)
    Q_PROPERTY(bool reviewBusy READ reviewBusy NOTIFY reviewBusyChanged)
    Q_PROPERTY(QString reviewError READ reviewError NOTIFY reviewErrorChanged)
    Q_PROPERTY(QString reviewEpub READ reviewEpub NOTIFY reviewFilesChanged)
    Q_PROPERTY(QString reviewPdf READ reviewPdf NOTIFY reviewFilesChanged)
    Q_PROPERTY(QString savedReview READ savedReview NOTIFY progressChanged)

public:
    explicit Backend(FilePicker *picker, const QString &books, QObject *parent = nullptr);
    ~Backend() override;

    int rowCount(const QModelIndex &parent = {}) const override;
    QVariant data(const QModelIndex &index, int role) const override;
    QHash<int, QByteArray> roleNames() const override;

    int count() const { return m_files.size(); }
    QString outputDirectory() const { return m_output; }
    QString displayOutputDirectory() const;
    bool running() const { return m_running; }
    bool picking() const { return m_picking; }
    int completed() const { return succeeded() + skipped() + failed(); }
    int stageCurrent() const { return m_current; }
    int stageTotal() const { return m_total; }
    QString stage() const { return m_stage; }
    QString currentBook() const { return m_currentBook; }
    int succeeded() const { return m_succeeded; }
    int skipped() const { return m_skipped; }
    int failed() const { return m_failed; }
    QString outcome() const { return m_outcome; }
    QString problem() const { return m_problem; }
    bool pending() const;
    bool reviewing() const { return !m_review.isEmpty(); }
    QVariantMap review() const { return m_review; }
    bool reviewBusy() const { return m_reviewBusy; }
    QString reviewError() const { return m_reviewError; }
    QString reviewEpub() const { return m_reviewEpub; }
    QString reviewPdf() const { return m_reviewPdf; }
    QString savedReview() const { return m_savedReview; }

    Q_INVOKABLE void chooseFiles();
    Q_INVOKABLE void chooseOutput();
    Q_INVOKABLE void chooseReviewEpub();
    Q_INVOKABLE void chooseReviewPdf();
    Q_INVOKABLE bool editEpub();
    Q_INVOKABLE void addUrls(const QList<QUrl> &urls);
    Q_INVOKABLE void remove(int row);
    Q_INVOKABLE void clear();
    Q_INVOKABLE void convert(bool overwrite, bool review = false);
    Q_INVOKABLE void goToReviewPage(int page, const QVariantMap &edits, int pdfPage);
    Q_INVOKABLE void saveReview(const QVariantMap &edits);
    Q_INVOKABLE void previewReview(const QVariantMap &edits, int width);
    Q_INVOKABLE void recognizeReviewArea(const QVariantList &box, const QString &language, const QString &format);
    Q_INVOKABLE void skipReview();
    Q_INVOKABLE void cancel();
    Q_INVOKABLE void openOutput() const;

signals:
    void queueChanged();
    void outputDirectoryChanged();
    void activityChanged();
    void progressChanged();
    void reviewChanged();
    void reviewBusyChanged();
    void reviewErrorChanged();
    void reviewTextReady(const QString &text);
    void reviewPreviewReady(const QString &html);
    void reviewFilesChanged();

private:
    enum Role { NameRole = Qt::UserRole + 1, PathRole, StatusRole, DetailRole };
    struct File {
        QString path;
        QString status;
        QString detail;
    };

    void pick(FilePicker::Kind kind);
    QString converterProgram();
    void startProcess(const QString &python, const QStringList &arguments);
    void collectOutput();
    void collectErrors();
    void handleEvent(const QJsonObject &event);
    void finish(int exitCode);
    void stopProcess();
    void setStatus(int row, const QString &status, const QString &detail = {});
    void reportProblem(const QString &problem);
    void resetProgress();
    void sendReviewAction(QJsonObject action);
    void setReviewBusy(bool busy);
    void setReviewError(const QString &error);
    void resetReview();

    FilePicker *m_picker;
    QString m_books;
    QString m_output;
    QList<File> m_files;
    QTemporaryDir m_workerDirectory;
    QString m_worker;
    QProcess m_process;
    QByteArray m_buffer;
    QByteArray m_errors;
    bool m_running = false;
    bool m_picking = false;
    bool m_cancelled = false;
    bool m_reviewBusy = false;
    bool m_editingEpub = false;
    FilePicker::Kind m_pickKind = FilePicker::PdfFiles;
    int m_current = 0, m_total = 0;
    int m_succeeded = 0, m_skipped = 0, m_failed = 0;
    QString m_stage, m_currentBook, m_outcome, m_problem;
    QVariantMap m_review;
    QString m_reviewError;
    QString m_reviewEpub, m_reviewPdf, m_savedReview;
};
