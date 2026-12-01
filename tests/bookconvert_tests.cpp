#include "../src/backend.h"
#include "../src/filepicker.h"
#include "../src/theme.h"
#include "../src/translator.h"

#include <QDir>
#include <QDragEnterEvent>
#include <QDropEvent>
#include <QFile>
#include <QMimeData>
#include <QPainter>
#include <QPdfWriter>
#include <QQmlApplicationEngine>
#include <QQmlContext>
#include <QQuickItem>
#include <QQuickStyle>
#include <QQuickWindow>
#include <QSaveFile>
#include <QTemporaryDir>
#include <QTest>

class TestPicker final : public FilePicker {
public:
    QList<QUrl> files;
    QList<QUrl> folders;

    void open(bool directory, const QString &, const QString &) override
    {
        emit selected(directory, directory ? folders : files);
    }
};

class BookConvertTests : public QObject {
    Q_OBJECT

private slots:
    void interactiveBatch();

private:
    static void makePdf(const QString &path, const QString &title, int pages);
    static void click(QQuickWindow *window, const QString &name);
    static void verifyVisible(QQuickWindow *window, const QStringList &names);
};

void BookConvertTests::makePdf(const QString &path, const QString &title, int pages)
{
    QPdfWriter pdf(path);
    pdf.setTitle(title);
    pdf.setResolution(72);
    QPainter painter(&pdf);
    painter.setFont(QFont("DejaVu Sans", 13));
    for (int index = 0; index < pages; ++index) {
        if (index > 0)
            pdf.newPage();
        painter.drawText(54, 100, title);
        painter.drawText(54, 135, QString("A small sample chapter, page %1.").arg(index + 1));
    }
}

void BookConvertTests::click(QQuickWindow *window, const QString &name)
{
    auto *item = window->findChild<QQuickItem *>(name);
    QVERIFY2(item, qPrintable(name));
    QVERIFY(item->isEnabled());
    const auto center = item->mapToScene(QPointF(item->width() / 2, item->height() / 2)).toPoint();
    QTest::mouseClick(window, Qt::LeftButton, Qt::NoModifier, center);
}

void BookConvertTests::verifyVisible(QQuickWindow *window, const QStringList &names)
{
    const QRectF view(0, 0, window->width(), window->height());
    for (const auto &name : names) {
        auto *item = window->findChild<QQuickItem *>(name);
        QVERIFY2(item && item->isVisible(), qPrintable(name));
        const auto bounds = item->mapRectToScene(QRectF(0, 0, item->width(), item->height()));
        QVERIFY2(view.contains(bounds), qPrintable(name));
    }
}

void BookConvertTests::interactiveBatch()
{
    QQuickStyle::setStyle("Material");
    QTemporaryDir home;
    QVERIFY(home.isValid());
    QDir directory(home.path());
    QVERIFY(directory.mkdir("PDF"));
    QVERIFY(directory.mkdir("EPUB"));
    QVERIFY(directory.mkdir("Экспорт"));
    const auto text = directory.filePath("PDF/Садовые заметки.pdf");
    const auto photograph = directory.filePath("PDF/Полевой справочник.PDF");
    makePdf(text, "Garden notes", 4);
    makePdf(photograph, "Field guide", 2);

    const auto languageFile = directory.filePath("language");
    Translator translator(nullptr, languageFile);
    QCoreApplication::installTranslator(&translator);
    Theme theme(nullptr, directory.filePath("appearance"));
    TestPicker picker;
    picker.files = {QUrl::fromLocalFile(text)};
    picker.folders = {QUrl::fromLocalFile(directory.filePath("Экспорт"))};
    Backend backend(&picker, home.path());

    QQmlApplicationEngine engine;
    connect(&translator, &Translator::changed, &engine, &QQmlEngine::retranslate);
    engine.rootContext()->setContextProperty("translator", &translator);
    engine.rootContext()->setContextProperty("theme", &theme);
    engine.rootContext()->setContextProperty("backend", &backend);
    engine.load(QUrl("qrc:/Main.qml"));
    QCOMPARE(engine.rootObjects().size(), 1);
    auto *window = qobject_cast<QQuickWindow *>(engine.rootObjects().first());
    QVERIFY(window);
    QVERIFY(QTest::qWaitForWindowExposed(window));
    QVERIFY(!window->findChild<QQuickItem *>("engineBox"));
    const QStringList controls{"chooseFilesButton", "queueList", "chooseOutputButton",
                               "overwriteExisting", "batchProgress", "openFolderButton", "convertButton"};
    auto *scroller = window->findChild<QQuickItem *>("contentScroll");
    QVERIFY(scroller);
    window->resize(600, 640);
    QTest::qWait(120);
    QCOMPARE(window->width(), 600);
    QVERIFY(scroller->property("contentHeight").toReal() <= scroller->height() + 1);
    verifyVisible(window, controls);
    auto *convertButton = window->findChild<QQuickItem *>("convertButton");
    auto *pathLabel = window->findChild<QQuickItem *>("destinationPath");
    QVERIFY(convertButton && pathLabel);
    QVERIFY(convertButton->width() <= 220);
    QVERIFY(convertButton->height() >= 42);

    click(window, "chooseFilesButton");
    QCOMPARE(backend.count(), 1);
    const auto outputFolder = picker.folders;
    picker.folders = {QUrl::fromLocalFile(QDir::homePath())};
    click(window, "chooseOutputButton");
    QCOMPARE(backend.outputDirectory(), QDir::homePath());
    QCOMPARE(pathLabel->property("text").toString(), QString("~/"));

    const auto applicationPath = QCoreApplication::applicationDirPath();
    const auto relative = QDir::home().relativeFilePath(applicationPath);
    if (relative != "." && relative != ".." && !relative.startsWith("../") && !QDir::isAbsolutePath(relative)) {
        picker.folders = {QUrl::fromLocalFile(applicationPath)};
        click(window, "chooseOutputButton");
        QCOMPARE(backend.outputDirectory(), applicationPath);
        QCOMPARE(pathLabel->property("text").toString(), "~/" + relative);
    }

    picker.folders = outputFolder;
    click(window, "chooseOutputButton");
    QCOMPARE(backend.outputDirectory(), directory.filePath("Экспорт"));

    auto *dropArea = window->findChild<QQuickItem *>("pdfDropArea");
    QVERIFY(dropArea);
    const auto point = dropArea->mapToScene(QPointF(60, 60)).toPoint();
    QMimeData mime;
    mime.setUrls({QUrl::fromLocalFile(text), QUrl::fromLocalFile(photograph)});
    QDragEnterEvent enter(QPointF(point), Qt::CopyAction, &mime, Qt::LeftButton, Qt::NoModifier);
    QCoreApplication::sendEvent(window, &enter);
    QVERIFY(enter.isAccepted());
    QDropEvent drop(point, Qt::CopyAction, &mime, Qt::LeftButton, Qt::NoModifier);
    QCoreApplication::sendEvent(window, &drop);
    QVERIFY(drop.isAccepted());
    QCOMPARE(backend.count(), 2);

    bool reportedPages = false;
    connect(&backend, &Backend::progressChanged, this, [&] {
        if (backend.stageTotal() == 4 && backend.stageCurrent() > 0)
            reportedPages = true;
    });

    click(window, "convertButton");
    QTRY_VERIFY_WITH_TIMEOUT(!backend.running(), 15000);
    QVERIFY2(backend.problem().isEmpty(), qPrintable(backend.problem()));
    QCOMPARE(backend.succeeded(), 2);
    QCOMPARE(backend.failed(), 0);
    QVERIFY(reportedPages);
    for (const auto &base : {"Садовые заметки", "Полевой справочник"}) {
        QFile epub(directory.filePath(QString("Экспорт/%1.epub").arg(base)));
        QVERIFY(epub.open(QIODevice::ReadOnly));
        QCOMPARE(epub.read(2), QByteArray("PK"));
    }
    QVERIFY(QDir(directory.filePath("EPUB")).entryList(QDir::Files).isEmpty());

    const auto screenshot = qEnvironmentVariable("BOOKCONVERT_SCREENSHOT");
    verifyVisible(window, controls);
    if (!screenshot.isEmpty())
        QVERIFY(window->grabWindow().save(screenshot + ".small.png"));

    window->resize(window->minimumWidth(), window->minimumHeight());
    QTest::qWait(120);
    const qreal scrollExtent = scroller->property("contentHeight").toReal() - scroller->height();
    QVERIFY(scrollExtent > 0);
    verifyVisible(window, {"chooseFilesButton"});
    QVERIFY(scroller->setProperty("contentY", scrollExtent));
    verifyVisible(window, {"openFolderButton", "convertButton"});

    window->resize(930, 644);
    QTest::qWait(120);
    verifyVisible(window, controls);
    QVERIFY(convertButton->width() <= 220);
    QVERIFY(convertButton->height() >= 46);
    if (!screenshot.isEmpty())
        QVERIFY(window->grabWindow().save(screenshot));

    click(window, "convertButton");
    QTRY_VERIFY_WITH_TIMEOUT(!backend.running(), 10000);
    QCOMPARE(backend.skipped(), 2);

    backend.convert(true);
    backend.cancel();
    QTRY_VERIFY_WITH_TIMEOUT(!backend.running(), 10000);
    QCOMPARE(backend.outcome(), QString("cancelled"));

    QSaveFile language(languageFile);
    QVERIFY(language.open(QIODevice::WriteOnly));
    QCOMPARE(language.write("en\n"), 3);
    QVERIFY(language.commit());
    QTRY_COMPARE(translator.language(), QString("en"));
    QCOMPARE(window->findChild<QQuickItem *>("convertButton")->property("text").toString(), QString("Convert"));
    QCoreApplication::removeTranslator(&translator);
}

QTEST_MAIN(BookConvertTests)
#include "bookconvert_tests.moc"
