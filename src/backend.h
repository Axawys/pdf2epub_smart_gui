#pragma once

#include <QAbstractListModel>
#include <QByteArray>
#include <QProcess>
#include <QTemporaryDir>
#include <QUrl>

class FilePicker;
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

    Q_INVOKABLE void chooseFiles();
    Q_INVOKABLE void chooseOutput();
    Q_INVOKABLE void addUrls(const QList<QUrl> &urls);
    Q_INVOKABLE void remove(int row);
    Q_INVOKABLE void clear();
    Q_INVOKABLE void convert(bool overwrite);
    Q_INVOKABLE void cancel();
    Q_INVOKABLE void openOutput() const;

signals:
    void queueChanged();
    void outputDirectoryChanged();
    void activityChanged();
    void progressChanged();

private:
    enum Role { NameRole = Qt::UserRole + 1, PathRole, StatusRole, DetailRole };
    struct File {
        QString path;
        QString status;
        QString detail;
    };

    void pick(bool directory);
    void collectOutput();
    void collectErrors();
    void handleEvent(const QJsonObject &event);
    void finish(int exitCode);
    void stopProcess();
    void setStatus(int row, const QString &status, const QString &detail = {});
    void reportProblem(const QString &problem);
    void resetProgress();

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
    int m_current = 0, m_total = 0;
    int m_succeeded = 0, m_skipped = 0, m_failed = 0;
    QString m_stage, m_currentBook, m_outcome, m_problem;
};
