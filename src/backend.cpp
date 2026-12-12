#include "backend.h"

#include "filepicker.h"
#include "worker.h"

#include <QDesktopServices>
#include <QDir>
#include <QFileInfo>
#include <QJsonArray>
#include <QJsonDocument>
#include <QJsonObject>
#include <QProcessEnvironment>
#include <QStandardPaths>
#include <QTimer>
#include <algorithm>
#include <csignal>

Backend::Backend(FilePicker *picker, const QString &books, QObject *parent)
    : QAbstractListModel(parent), m_picker(picker), m_books(books),
      m_output(exportDirectory(books)), m_worker(extractWorker(m_workerDirectory))
{
    connect(m_picker, &FilePicker::selected, this, [this](const QList<QUrl> &urls) {
        m_picking = false;
        emit activityChanged();
        if (m_pickKind == FilePicker::PdfFiles) {
            addUrls(urls);
            return;
        }
        const auto url = urls.value(0);
        const QFileInfo info(url.toLocalFile());
        const bool local = url.isLocalFile() && url.host().isEmpty();
        if (m_pickKind == FilePicker::Folder) {
            if (local && info.isDir()) {
                m_output = info.absoluteFilePath();
                m_problem.clear();
                emit outputDirectoryChanged();
                emit progressChanged();
            } else {
                reportProblem(tr("Choose a local export folder."));
            }
            return;
        }
        const bool epub = m_pickKind == FilePicker::ReviewEpub;
        if (!local || !info.isFile() || !info.isReadable() ||
            info.suffix().compare(epub ? "epub" : "pdf", Qt::CaseInsensitive) != 0) {
            reportProblem(epub ? tr("Choose a readable EPUB file.") : tr("Choose a readable reference PDF."));
            return;
        }
        (epub ? m_reviewEpub : m_reviewPdf) = info.canonicalFilePath();
        m_problem.clear();
        emit progressChanged();
        emit reviewFilesChanged();
    });
    connect(m_picker, &FilePicker::failed, this, [this](const QString &message) {
        m_picking = false;
        emit activityChanged();
        reportProblem(message);
    });
    connect(m_picker, &FilePicker::cancelled, this, [this] {
        m_picking = false;
        emit activityChanged();
    });

#ifdef Q_OS_UNIX
    QProcess::UnixProcessParameters processOptions;
    processOptions.flags = QProcess::UnixProcessFlag::CreateNewSession;
    m_process.setUnixProcessParameters(processOptions);
#endif
    connect(&m_process, &QProcess::readyReadStandardOutput, this, &Backend::collectOutput);
    connect(&m_process, &QProcess::readyReadStandardError, this, &Backend::collectErrors);
    connect(&m_process, &QProcess::started, this, [this] {
        if (m_cancelled)
            stopProcess();
    });
    connect(&m_process, &QProcess::finished, this, [this](int code, auto status) {
        collectOutput();
        collectErrors();
        finish(status == QProcess::CrashExit ? 1 : code);
    });
    connect(&m_process, &QProcess::errorOccurred, this, [this](QProcess::ProcessError error) {
        if (error == QProcess::FailedToStart) {
            m_problem = m_process.errorString();
            finish(1);
        }
    });
}

Backend::~Backend()
{
    if (m_process.state() == QProcess::NotRunning)
        return;
#ifdef Q_OS_UNIX
    if (m_process.processId() > 0)
        ::kill(-m_process.processId(), SIGTERM);
#endif
    m_process.terminate();
    if (!m_process.waitForFinished(1500)) {
        m_process.kill();
        m_process.waitForFinished(1000);
    }
}

int Backend::rowCount(const QModelIndex &parent) const
{
    return parent.isValid() ? 0 : m_files.size();
}

QVariant Backend::data(const QModelIndex &index, int role) const
{
    if (!index.isValid() || index.row() < 0 || index.row() >= m_files.size())
        return {};
    const auto &file = m_files.at(index.row());
    switch (role) {
    case NameRole: return QFileInfo(file.path).fileName();
    case PathRole: return file.path;
    case StatusRole: return file.status;
    case DetailRole: return file.detail;
    default: return {};
    }
}

QHash<int, QByteArray> Backend::roleNames() const
{
    return {{NameRole, "fileName"}, {PathRole, "filePath"}, {StatusRole, "fileStatus"}, {DetailRole, "fileDetail"}};
}

QString Backend::displayOutputDirectory() const
{
    const auto home = QDir::homePath();
    if (m_output == home)
        return "~/";
    const auto prefix = home.endsWith('/') ? home : home + '/';
    return m_output.startsWith(prefix) ? "~/" + m_output.mid(prefix.size()) : m_output;
}

bool Backend::pending() const
{
    return std::any_of(m_files.cbegin(), m_files.cend(), [](const File &file) {
        return file.status == "queued" || file.status == "working";
    });
}

void Backend::chooseFiles()
{
    pick(FilePicker::PdfFiles);
}

void Backend::chooseOutput()
{
    pick(FilePicker::Folder);
}

void Backend::chooseReviewEpub()
{
    pick(FilePicker::ReviewEpub);
}

void Backend::chooseReviewPdf()
{
    pick(FilePicker::ReviewPdf);
}

void Backend::pick(FilePicker::Kind kind)
{
    if (m_running || m_picking)
        return;
    m_picking = true;
    m_pickKind = kind;
    emit activityChanged();
    const auto pdf = QDir(m_books).filePath("PDF");
    const auto pdfFolder = QDir(pdf).exists() ? pdf : m_output;
    switch (kind) {
    case FilePicker::Folder:
        m_picker->open(kind, tr("Choose export folder"), m_output);
        break;
    case FilePicker::ReviewEpub:
        m_picker->open(kind, tr("Choose an EPUB to edit"), m_reviewEpub.isEmpty() ? m_output : QFileInfo(m_reviewEpub).path());
        break;
    case FilePicker::ReviewPdf:
        m_picker->open(kind, tr("Choose the reference PDF"), m_reviewPdf.isEmpty() ? pdfFolder : QFileInfo(m_reviewPdf).path());
        break;
    case FilePicker::PdfFiles:
        m_picker->open(kind, tr("Choose PDF files"), pdfFolder);
        break;
    }
}

void Backend::addUrls(const QList<QUrl> &urls)
{
    if (m_running)
        return;
    QStringList added;
    bool rejected = false;
    for (const auto &url : urls) {
        const QFileInfo info(url.toLocalFile());
        if (!url.isLocalFile() || !url.host().isEmpty() || !info.isFile() ||
            !info.isReadable() || info.suffix().compare("pdf", Qt::CaseInsensitive) != 0) {
            rejected = true;
            continue;
        }
        const auto path = info.canonicalFilePath();
        const bool known = std::any_of(m_files.cbegin(), m_files.cend(), [&](const File &file) {
            return path == file.path;
        });
        if (!path.isEmpty() && !known && !added.contains(path))
            added.append(path);
    }
    if (!added.isEmpty()) {
        resetProgress();
        const auto start = m_files.size();
        beginInsertRows({}, start, start + added.size() - 1);
        for (const auto &path : added)
            m_files.append({path, "queued", {}});
        endInsertRows();
        emit queueChanged();
        emit progressChanged();
    }
    if (rejected)
        reportProblem(tr("Choose readable PDF files from this computer."));
}

void Backend::remove(int row)
{
    if (m_running || row < 0 || row >= m_files.size())
        return;
    beginRemoveRows({}, row, row);
    m_files.removeAt(row);
    endRemoveRows();
    resetProgress();
    emit queueChanged();
    emit progressChanged();
}

void Backend::clear()
{
    if (m_running || m_files.isEmpty())
        return;
    beginResetModel();
    m_files.clear();
    endResetModel();
    resetProgress();
    emit queueChanged();
    emit progressChanged();
}

void Backend::convert(bool overwrite, bool review)
{
    if (m_running || m_picking || m_files.isEmpty())
        return;
    const auto python = converterProgram();
    if (python.isEmpty())
        return;

    QStringList arguments{"-B", m_worker, "--json", "--output-dir", m_output};
    if (overwrite)
        arguments.append("--overwrite");
    if (review)
        arguments.append("--review");
    arguments.append("--");
    for (int row = 0; row < m_files.size(); ++row) {
        setStatus(row, "queued");
        arguments.append(m_files.at(row).path);
    }
    startProcess(python, arguments);
}

bool Backend::editEpub()
{
    if (m_running || m_picking || m_reviewEpub.isEmpty() || m_reviewPdf.isEmpty())
        return false;
    const auto python = converterProgram();
    if (python.isEmpty())
        return false;
    m_editingEpub = true;
    startProcess(python, {"-B", m_worker, "--json", "--output-dir", m_output,
                          "--edit-epub", m_reviewEpub, "--", m_reviewPdf});
    return true;
}

QString Backend::converterProgram()
{
    const QFileInfo output(m_output);
    if (!output.isDir() || !output.isWritable()) {
        reportProblem(tr("Choose a writable export folder."));
        return {};
    }
    const auto python = QStandardPaths::findExecutable("python3");
    if (python.isEmpty() || m_worker.isEmpty()) {
        reportProblem(tr("Python 3 or the conversion scripts are unavailable."));
        return {};
    }
    return python;
}

void Backend::startProcess(const QString &python, const QStringList &arguments)
{
    resetProgress();
    m_buffer.clear();
    m_errors.clear();
    m_cancelled = false;
    auto environment = QProcessEnvironment::systemEnvironment();
    environment.insert("BOOKCONVERT_HOME", m_books);
    m_process.setProcessEnvironment(environment);
    m_running = true;
    m_stage = "start";
    emit activityChanged();
    emit progressChanged();
    emit queueChanged();
    m_process.start(python, arguments);
}

void Backend::goToReviewPage(int page, const QVariantMap &edits, int pdfPage)
{
    if (page < 1 || page > m_review.value("pages").toInt() || pdfPage < 0 ||
        pdfPage > m_review.value("pdfPages").toInt())
        return;
    if (page == m_review.value("page").toInt() && (pdfPage == 0 || pdfPage == m_review.value("pdfPage").toInt()))
        return;
    auto action = QJsonObject::fromVariantMap(edits);
    action.insert("action", "page");
    action.insert("nextPage", page);
    action.insert("pdfPage", pdfPage);
    sendReviewAction(action);
}

void Backend::saveReview(const QVariantMap &edits)
{
    auto action = QJsonObject::fromVariantMap(edits);
    action.insert("action", "save");
    sendReviewAction(action);
}

void Backend::previewReview(const QVariantMap &edits, int width)
{
    auto action = QJsonObject::fromVariantMap(edits);
    action.insert("action", "preview");
    action.insert("width", width);
    sendReviewAction(action);
}

void Backend::recognizeReviewArea(const QVariantList &box, const QString &language, const QString &format)
{
    sendReviewAction({{"action", "ocr"}, {"box", QJsonArray::fromVariantList(box)},
                      {"language", language}, {"format", format}});
}

void Backend::skipReview()
{
    sendReviewAction({{"action", "skip"}});
}

void Backend::sendReviewAction(QJsonObject action)
{
    if (!reviewing() || m_reviewBusy || m_cancelled || m_process.state() != QProcess::Running)
        return;
    action.insert("page", m_review.value("page").toInt());
    const auto request = QJsonDocument(action).toJson(QJsonDocument::Compact) + '\n';
    if (m_process.write(request) != request.size()) {
        setReviewError(m_process.errorString());
        return;
    }
    setReviewError({});
    setReviewBusy(true);
}

void Backend::cancel()
{
    if (!m_running || m_cancelled)
        return;
    m_cancelled = true;
    m_stage = "stopping";
    m_total = 0;
    resetReview();
    emit progressChanged();
    if (m_process.state() == QProcess::Running)
        stopProcess();
}

void Backend::stopProcess()
{
    const auto pid = m_process.processId();
#ifdef Q_OS_UNIX
    if (pid <= 0 || ::kill(-pid, SIGTERM) != 0)
#endif
        m_process.terminate();
    QTimer::singleShot(2000, this, [this, pid] {
        if (!m_running || !m_cancelled || m_process.processId() != pid)
            return;
#ifdef Q_OS_UNIX
        if (pid > 0)
            ::kill(-pid, SIGKILL);
#endif
        m_process.kill();
    });
}

void Backend::openOutput() const
{
    QDesktopServices::openUrl(QUrl::fromLocalFile(m_output));
}

void Backend::collectOutput()
{
    m_buffer.append(m_process.readAllStandardOutput());
    qsizetype end;
    while ((end = m_buffer.indexOf('\n')) >= 0) {
        const auto line = m_buffer.left(end);
        m_buffer.remove(0, end + 1);
        const auto document = QJsonDocument::fromJson(line);
        if (document.isObject())
            handleEvent(document.object());
    }
}

void Backend::collectErrors()
{
    m_errors.append(m_process.readAllStandardError());
    if (m_errors.size() > 4096)
        m_errors = m_errors.right(4096);
}

void Backend::handleEvent(const QJsonObject &event)
{
    const auto type = event.value("event").toString();
    const auto source = event.value("source").toString();
    const auto found = std::find_if(m_files.cbegin(), m_files.cend(), [&](const File &file) {
        return file.path == source;
    });
    const auto row = int(found - m_files.cbegin());
    const bool edit = m_editingEpub && source == m_reviewEpub;
    if (type == "started" && (edit || found != m_files.cend())) {
        if (!edit)
            setStatus(row, "working");
        m_currentBook = QFileInfo(source).fileName();
        m_stage = "start";
        m_current = m_total = 0;
    } else if (type == "progress" && !m_cancelled) {
        m_stage = event.value("stage").toString();
        m_current = event.value("current").toInt();
        m_total = event.value("total").toInt();
    } else if (type == "review" && !m_cancelled && (edit || (found != m_files.cend() && found->status == "working"))) {
        m_review = event.toVariantMap();
        const auto preview = event.value("preview").toString();
        m_review.insert("preview", preview.isEmpty() ? QUrl() : QUrl::fromLocalFile(preview));
        auto figures = m_review.value("figures").toList();
        for (auto &value : figures) {
            auto figure = value.toMap();
            for (const auto &key : {QStringLiteral("thumbnail"), QStringLiteral("cropThumbnail")}) {
                const auto thumbnail = figure.value(key).toString();
                figure.insert(key, thumbnail.isEmpty() ? QUrl() : QUrl::fromLocalFile(thumbnail));
            }
            value = figure;
        }
        m_review.insert("figures", figures);
        m_stage = "review";
        setReviewError({});
        emit reviewChanged();
        setReviewBusy(false);
    } else if (type == "review-text" && reviewing() && source == m_review.value("source").toString()) {
        m_stage = "review";
        setReviewBusy(false);
        emit reviewTextReady(event.value("text").toString());
    } else if (type == "review-preview" && reviewing() && source == m_review.value("source").toString()) {
        setReviewBusy(false);
        emit reviewPreviewReady(event.value("html").toString());
    } else if (type == "review-error" && reviewing() && source == m_review.value("source").toString()) {
        m_stage = "review";
        setReviewError(event.value("detail").toString());
        setReviewBusy(false);
    } else if (type == "result" && edit) {
        m_savedReview = event.value("output").toString();
        m_problem = event.value("detail").toString();
        resetReview();
    } else if (type == "result" && found != m_files.cend()) {
        const auto status = event.value("status").toString();
        if (status == "complete")
            ++m_succeeded;
        else if (status == "skipped" || status == "review-skipped")
            ++m_skipped;
        else if (status == "failed")
            ++m_failed;
        setStatus(row, status, event.value("detail").toString());
        if (source == m_review.value("source").toString())
            resetReview();
    }
    emit progressChanged();
}

void Backend::finish(int exitCode)
{
    if (!m_running)
        return;
    m_running = false;
    resetReview();
    if (m_editingEpub) {
        m_editingEpub = false;
        m_outcome = m_cancelled ? "cancelled" : exitCode == 0 ? "review-complete" : "review-failed";
        if (exitCode != 0 && !m_cancelled && m_problem.isEmpty()) {
            const auto errors = QString::fromUtf8(m_errors).trimmed();
            m_problem = errors.isEmpty() ? tr("The conversion ended unexpectedly.") : errors.right(650);
        }
    } else if (m_cancelled) {
        m_outcome = "cancelled";
        for (int i = 0; i < m_files.size(); ++i)
            if (m_files.at(i).status == "working")
                setStatus(i, "queued");
    } else {
        m_outcome = exitCode == 0 ? "complete" : "failed";
        if (exitCode != 0 && completed() != count()) {
            if (m_problem.isEmpty()) {
                const auto errors = QString::fromUtf8(m_errors).trimmed();
                m_problem = errors.isEmpty() ? tr("The conversion ended unexpectedly.") : errors.right(650);
            }
            for (int i = 0; i < m_files.size(); ++i) {
                const auto status = m_files.at(i).status;
                if (status == "working" || status == "queued") {
                    setStatus(i, "failed", m_problem);
                    ++m_failed;
                }
            }
        }
    }
    m_stage.clear();
    m_currentBook.clear();
    m_current = m_total = 0;
    emit activityChanged();
    emit progressChanged();
    emit queueChanged();
}

void Backend::setStatus(int row, const QString &status, const QString &detail)
{
    auto &file = m_files[row];
    file.status = status;
    file.detail = detail;
    emit dataChanged(index(row), index(row), {StatusRole, DetailRole});
}

void Backend::reportProblem(const QString &problem)
{
    m_problem = problem;
    emit progressChanged();
}

void Backend::resetProgress()
{
    m_succeeded = m_skipped = m_failed = 0;
    m_current = m_total = 0;
    m_stage.clear();
    m_currentBook.clear();
    m_outcome.clear();
    m_problem.clear();
    m_savedReview.clear();
}

void Backend::setReviewBusy(bool busy)
{
    if (m_reviewBusy == busy)
        return;
    m_reviewBusy = busy;
    emit reviewBusyChanged();
}

void Backend::setReviewError(const QString &error)
{
    if (m_reviewError == error)
        return;
    m_reviewError = error;
    emit reviewErrorChanged();
}

void Backend::resetReview()
{
    if (reviewing()) {
        m_review.clear();
        emit reviewChanged();
    }
    setReviewBusy(false);
    setReviewError({});
}
