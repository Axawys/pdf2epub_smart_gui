#include "../src/backend.h"
#include "../src/filepicker.h"
#include "../src/theme.h"
#include "../src/translator.h"

#include <QDir>
#include <QDragEnterEvent>
#include <QDropEvent>
#include <QFile>
#include <QImage>
#include <QMimeData>
#include <QPainter>
#include <QPdfWriter>
#include <QProcess>
#include <QQmlApplicationEngine>
#include <QQmlContext>
#include <QQmlProperty>
#include <QQuickItem>
#include <QQuickStyle>
#include <QQuickWindow>
#include <QSaveFile>
#include <QSignalSpy>
#include <QStandardPaths>
#include <QTemporaryDir>
#include <QTest>
#include <cmath>

class TestPicker final : public FilePicker {
public:
    QList<QUrl> files;
    QList<QUrl> folders;
    QList<QUrl> epubs;
    QList<QUrl> references;

    void open(Kind kind, const QString &, const QString &) override
    {
        switch (kind) {
        case Folder: emit selected(folders); break;
        case ReviewEpub: emit selected(epubs); break;
        case ReviewPdf: emit selected(references); break;
        case PdfFiles: emit selected(files); break;
        }
    }
};

class BookConvertTests : public QObject {
    Q_OBJECT

private slots:
    void initTestCase() { QQuickStyle::setStyle("Material"); }
    void interactiveBatch();
    void manualReview();

private:
    static void makePdf(const QString &path, const QString &title, int pages, const QList<int> &illustratedPages = {});
    static QQuickItem *findItem(QQuickItem *parent, const QString &name);
    static void click(QQuickWindow *window, const QString &name);
    static void drawPdfArea(QQuickWindow *window, QPointF topLeft, QPointF bottomRight);
    static void verifyVisible(QQuickWindow *window, const QStringList &names);
};

void BookConvertTests::makePdf(const QString &path, const QString &title, int pages, const QList<int> &illustratedPages)
{
    QPdfWriter pdf(path);
    pdf.setTitle(title);
    pdf.setResolution(72);
    QPainter painter(&pdf);
    painter.setFont(QFont("DejaVu Sans", 13));
    QImage illustration(120, 80, QImage::Format_RGB32);
    illustration.fill(QColor("#3a67a8"));
    for (int index = 0; index < pages; ++index) {
        if (index > 0)
            pdf.newPage();
        painter.drawText(54, 100, index == 0 ? title : QString("%1 (%2)").arg(title).arg(index + 1));
        painter.drawText(54, 135, QString("A small sample chapter, page %1.").arg(index + 1));
        if (illustratedPages.contains(index + 1))
            painter.drawImage(54, 185, illustration);
    }
}

void BookConvertTests::click(QQuickWindow *window, const QString &name)
{
    auto *item = window->findChild<QQuickItem *>(name);
    if (!item)
        item = findItem(window->contentItem(), name);
    QVERIFY2(item, qPrintable(name));
    QVERIFY2(item->isEnabled() && item->isVisible(), qPrintable(name));
    const auto center = item->mapToScene(QPointF(item->width() / 2, item->height() / 2)).toPoint();
    QTest::mouseClick(window, Qt::LeftButton, Qt::NoModifier, center);
}

QQuickItem *BookConvertTests::findItem(QQuickItem *parent, const QString &name)
{
    if (parent->objectName() == name)
        return parent;
    for (auto *child : parent->childItems())
        if (auto *match = findItem(child, name))
            return match;
    return nullptr;
}

void BookConvertTests::drawPdfArea(QQuickWindow *window, QPointF topLeft, QPointF bottomRight)
{
    auto *area = window->findChild<QQuickItem *>("reviewDrawCrop");
    QVERIFY(area);
    QTRY_VERIFY(area->isVisible());
    const auto position = [area](QPointF point) {
        return area->mapToScene({area->width() * point.x(), area->height() * point.y()}).toPoint();
    };
    QTest::mousePress(window, Qt::LeftButton, Qt::NoModifier, position(topLeft));
    QTest::mouseMove(window, position(bottomRight));
    QTest::mouseRelease(window, Qt::LeftButton, Qt::NoModifier, position(bottomRight));
}

void BookConvertTests::verifyVisible(QQuickWindow *window, const QStringList &names)
{
    const QRectF view(0, 0, window->width(), window->height());
    for (const auto &name : names) {
        auto *item = window->findChild<QQuickItem *>(name);
        if (!item)
            item = findItem(window->contentItem(), name);
        QVERIFY2(item && item->isVisible(), qPrintable(name));
        const auto bounds = item->mapRectToScene(QRectF(0, 0, item->width(), item->height()));
        QVERIFY2(view.contains(bounds), qPrintable(QString("%1 at %2,%3 %4×%5 in %6×%7")
            .arg(name).arg(bounds.x()).arg(bounds.y()).arg(bounds.width()).arg(bounds.height())
            .arg(view.width()).arg(view.height())));
    }
}

void BookConvertTests::interactiveBatch()
{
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
    QCOMPARE(convertButton->property("text").toString(), QString("Конвертировать"));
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

    const auto *reviewToggle = window->findChild<QQuickItem *>("reviewBeforeSave");
    QVERIFY(reviewToggle);
    QVERIFY(!reviewToggle->property("checked").toBool());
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

    QVERIFY(!reviewToggle->property("checked").toBool());
    click(window, "convertButton");
    QTRY_VERIFY_WITH_TIMEOUT(!backend.running() || backend.reviewing(), 10000);
    QVERIFY(!backend.reviewing());
    QTRY_COMPARE_WITH_TIMEOUT(backend.skipped(), 2, 10000);
    QTRY_VERIFY_WITH_TIMEOUT(!backend.running(), 10000);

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

void BookConvertTests::manualReview()
{
    QTemporaryDir home;
    QVERIFY(home.isValid());
    QDir directory(home.path());
    QVERIFY(directory.mkdir("EPUB"));
    const auto source = directory.filePath("Illustrated guide.pdf");
    const auto skipped = directory.filePath("Second guide.pdf");
    const auto output = directory.filePath("EPUB/Illustrated guide.epub");
    makePdf(source, "Illustrated guide", 3, {1, 3});
    makePdf(skipped, "Second guide", 1);

    Translator translator(nullptr, directory.filePath("language"));
    Theme theme(nullptr, directory.filePath("appearance"));
    TestPicker picker;
    Backend backend(&picker, home.path());
    backend.addUrls({QUrl::fromLocalFile(source), QUrl::fromLocalFile(skipped)});
    QQmlApplicationEngine engine;
    engine.rootContext()->setContextProperty("translator", &translator);
    engine.rootContext()->setContextProperty("theme", &theme);
    engine.rootContext()->setContextProperty("backend", &backend);
    engine.load(QUrl("qrc:/Main.qml"));
    QCOMPARE(engine.rootObjects().size(), 1);
    auto *window = qobject_cast<QQuickWindow *>(engine.rootObjects().first());
    QVERIFY(window);
    QVERIFY(QTest::qWaitForWindowExposed(window));

    click(window, "reviewBeforeSave");
    click(window, "convertButton");
    QTRY_VERIFY_WITH_TIMEOUT(backend.reviewing() && !backend.reviewBusy(), 15000);
    QCOMPARE(backend.review().value("page").toInt(), 1);
    const auto figures = backend.review().value("figures").toList();
    QCOMPARE(figures.size(), 1);
    const auto crop = figures.first().toMap().value("original").toList();
    QCOMPARE(crop.size(), 4);
    QVERIFY(crop[2].toDouble() - crop[0].toDouble() > 0.1);
    QVERIFY(crop[3].toDouble() - crop[1].toDouble() > 0.05);
    const QImage preview(backend.review().value("preview").toUrl().toLocalFile());
    QVERIFY(!preview.isNull());
    QVERIFY(!QFile::exists(output));

    auto *pageField = window->findChild<QQuickItem *>("reviewPageNumber");
    QVERIFY(pageField);
    auto enterPage = [&](Qt::Key digit, Qt::Key enter) {
        click(window, "reviewPageNumber");
        QTest::keyClick(window, Qt::Key_A, Qt::ControlModifier);
        QTest::keyClick(window, digit);
        QTest::keyClick(window, enter);
    };
    QCOMPARE(pageField->property("text").toString(), QString("1"));
    enterPage(Qt::Key_3, Qt::Key_Return);
    QCOMPARE(pageField->property("text").toString(), QString("3"));
    QTRY_COMPARE_WITH_TIMEOUT(backend.review().value("pdfPage").toInt(), 3, 10000);
    QCOMPARE(pageField->property("text").toString(), QString("3"));
    enterPage(Qt::Key_1, Qt::Key_Enter);
    QTRY_COMPARE_WITH_TIMEOUT(backend.review().value("pdfPage").toInt(), 1, 10000);
    QCOMPARE(pageField->property("text").toString(), QString("1"));

    click(window, "reviewNextPage");
    QTRY_COMPARE_WITH_TIMEOUT(backend.review().value("page").toInt(), 2, 10000);
    QCOMPARE(pageField->property("text").toString(), QString("2"));
    QVERIFY(backend.review().value("figures").toList().isEmpty());
    QCOMPARE(backend.review().value("nextIllustrated").toInt(), 3);
    click(window, "reviewNextIllustrated");
    QTRY_COMPARE_WITH_TIMEOUT(backend.review().value("pdfPage").toInt(), 3, 10000);
    QCOMPARE(pageField->property("text").toString(), QString("3"));
    click(window, "reviewOpenContents");
    auto *contents = window->findChild<QObject *>("reviewContentsDialog");
    QVERIFY(contents);
    QTRY_VERIFY(contents->property("opened").toBool());
    auto *topic = findItem(window->contentItem(), "reviewContentsEntry0");
    QVERIFY(topic && topic->isVisible() && topic->isEnabled());
    QCOMPARE(topic->property("text").toString(), QString("Illustrated guide"));
    const auto *topicPage = findItem(topic, "reviewContentsPage0");
    QVERIFY(topicPage && topicPage->isVisible());
    QCOMPARE(topicPage->property("text").toString(), QString("1"));
    QVERIFY(topicPage->mapToItem(topic, {0, 0}).x() > topic->width() / 2);
    QTest::mouseClick(window, Qt::LeftButton, Qt::NoModifier,
                      topic->mapToScene({topic->width() / 2, topic->height() / 2}).toPoint());
    QTRY_VERIFY(!contents->property("visible").toBool());
    QTRY_COMPARE_WITH_TIMEOUT(backend.review().value("page").toInt(), 1, 10000);
    QCOMPARE(pageField->property("text").toString(), QString("1"));
    window->resize(window->minimumWidth(), window->minimumHeight());
    QTest::qWait(120);
    verifyVisible(window, {"reviewPreviousPage", "reviewNextPage", "reviewPreviousIllustrated", "reviewNextIllustrated"});
    verifyVisible(window, {"reviewQuickAdd_p", "reviewQuickAdd_h1", "reviewQuickAdd_h2",
                           "reviewQuickAdd_ol", "reviewQuickAdd_ul"});
    window->resize(930, 644);
    QTest::qWait(120);

    auto *blockBar = findItem(window->contentItem(), "reviewBlockScrollBar");
    QVERIFY(blockBar);
    QTRY_VERIFY(!blockBar->isVisible());
    auto *textEditor = findItem(window->contentItem(), "reviewTextBlock0");
    QVERIFY(textEditor);
    auto *nextTextEditor = findItem(window->contentItem(), "reviewTextBlock1");
    QVERIFY(nextTextEditor);
    const auto longText = QString("Long editable text with line wrapping. ").repeated(16);
    QVERIFY(textEditor->setProperty("text", longText));
    QCOMPARE(textEditor->property("topPadding").toReal(), 10);
    QCOMPARE(textEditor->property("bottomPadding").toReal(), 10);
    QTRY_VERIFY2(textEditor->height() >= textEditor->property("contentHeight").toReal() + 20,
                 qPrintable(QString("Text block size %1×%2, text height %3, layout height %4")
                     .arg(textEditor->width()).arg(textEditor->height())
                     .arg(textEditor->property("contentHeight").toReal()).arg(textEditor->parentItem()->height())));
    QTRY_VERIFY(blockBar->isVisible());
    QTRY_COMPARE(QQmlProperty::read(blockBar, "contentItem.opacity").toReal(), 1.0);
    QRectF firstLine;
    QVERIFY(QMetaObject::invokeMethod(textEditor, "positionToRectangle", Qt::DirectConnection,
                                     Q_RETURN_ARG(QRectF, firstLine), Q_ARG(int, 0)));
    QVERIFY(firstLine.top() >= 10);
    QTRY_VERIFY(nextTextEditor->y() >= textEditor->y() + textEditor->height());
    textEditor->forceActiveFocus();
    QTest::keyClick(window, Qt::Key_A, Qt::ControlModifier);
    for (char key : QByteArray("q <&"))
        QTest::keyClick(window, key);
    QCOMPARE(textEditor->property("text").toString(), QString("q <&"));
    QCOMPARE(textEditor->property("blockFormat").toString(), QString("p"));
    QTest::mouseClick(window, Qt::RightButton, Qt::NoModifier, textEditor->mapToScene({20, 15}).toPoint());
    const auto *formatMenu = window->findChild<QObject *>("reviewBlockMenu");
    QVERIFY(formatMenu);
    QTRY_VERIFY(formatMenu->property("opened").toBool());
    QTest::keyClick(window, Qt::Key_Down);
    QTest::keyClick(window, Qt::Key_Right);
    QTRY_VERIFY(findItem(window->contentItem(), "reviewBlockFormatMenu_h1"));
    auto *headingAction = findItem(window->contentItem(), "reviewBlockFormatMenu_h1");
    QTest::mouseClick(window, Qt::LeftButton, Qt::NoModifier,
                      headingAction->mapToScene({30, headingAction->height() / 2}).toPoint());
    QTRY_COMPARE(textEditor->property("blockFormat").toString(), QString("h1"));
    QTRY_VERIFY(!formatMenu->property("visible").toBool());

    auto removeBlock = [&](QQuickItem *field) {
        QTest::mouseClick(window, Qt::RightButton, Qt::NoModifier, field->mapToScene({20, 15}).toPoint());
        QTRY_VERIFY(formatMenu->property("opened").toBool());
        auto *action = findItem(window->contentItem(), "reviewRemoveTextBlock");
        QVERIFY(action && action->isEnabled());
        QTest::mouseClick(window, Qt::LeftButton, Qt::NoModifier,
                          action->mapToScene({30, action->height() / 2}).toPoint());
        QTRY_VERIFY(!formatMenu->property("visible").toBool());
    };
    const auto removedText = nextTextEditor->property("text").toString();
    QVERIFY(!removedText.isEmpty());
    removeBlock(nextTextEditor);
    QTRY_VERIFY(!findItem(window->contentItem(), "reviewTextBlock1"));
    QTRY_VERIFY(!blockBar->isVisible());

    auto *textScroll = window->findChild<QQuickItem *>("reviewBlockScroll");
    QVERIFY(textScroll);
    auto clickFreeArea = [&](Qt::MouseButton button) {
        const auto bottom = textScroll->property("contentHeight").toReal() - textScroll->height();
        QVERIFY(textScroll->setProperty("contentY", bottom));
        QTest::mouseClick(window, button, Qt::NoModifier,
                          textScroll->mapToScene({textScroll->width() / 2, textScroll->height() - 10}).toPoint());
    };
    auto addBlock = [&](const QString &format) {
        clickFreeArea(Qt::RightButton);
        auto *menu = window->findChild<QObject *>("reviewAddBlockMenu");
        QVERIFY(menu);
        QTRY_VERIFY(menu->property("opened").toBool());
        QTest::keyClick(window, Qt::Key_Down);
        QTest::keyClick(window, Qt::Key_Right);
        const auto action = QString("reviewAddBlockType_%1").arg(format);
        QTRY_VERIFY(findItem(window->contentItem(), action));
        auto *entry = findItem(window->contentItem(), action);
        QTest::mouseClick(window, Qt::LeftButton, Qt::NoModifier,
                          entry->mapToScene({30, entry->height() / 2}).toPoint());
        QTRY_VERIFY(!menu->property("visible").toBool());
    };
    clickFreeArea(Qt::LeftButton);
    addBlock("definition");
    auto *paragraphEditor = findItem(window->contentItem(), "reviewAddedText0");
    QVERIFY(paragraphEditor);
    QCOMPARE(paragraphEditor->property("blockFormat").toString(), QString("definition"));
    QVERIFY(paragraphEditor->setProperty("text", QString("An added paragraph.")));
    addBlock("ol");
    auto *listEditor = findItem(window->contentItem(), "reviewAddedText1");
    QVERIFY(listEditor);
    QCOMPARE(listEditor->property("blockFormat").toString(), QString("ol"));
    QVERIFY(listEditor->setProperty("text", QString("First item\nSecond item")));
    addBlock("caption");
    auto *emptyBlock = findItem(window->contentItem(), "reviewAddedText2");
    QVERIFY(emptyBlock && emptyBlock->property("text").toString().isEmpty());
    QCOMPARE(emptyBlock->property("blockFormat").toString(), QString("caption"));
    removeBlock(emptyBlock);
    QTRY_VERIFY(!findItem(window->contentItem(), "reviewAddedText2"));
    auto scrollTo = [&](QQuickItem *item) {
        QVERIFY(item && item->isVisible());
        const auto center = item->mapToItem(textScroll, {item->width() / 2, item->height() / 2}).y();
        const auto current = textScroll->property("contentY").toReal();
        const auto limit = textScroll->property("contentHeight").toReal() - textScroll->height();
        QVERIFY(textScroll->setProperty("contentY", qBound(0.0, current + center - textScroll->height() / 2, limit)));
    };
    auto clickBlock = [&](QQuickItem *item, Qt::KeyboardModifiers modifiers = Qt::NoModifier) {
        scrollTo(item);
        QTest::mouseClick(window, Qt::LeftButton, modifiers,
                          item->mapToScene({item->width() / 2, item->height() / 2}).toPoint());
    };
    auto dragTo = [&](QQuickItem *handle, QQuickItem *target) {
        QVERIFY(handle && handle->isVisible() && target && target->isVisible());
        const auto current = textScroll->property("contentY").toReal();
        const auto sourceY = handle->mapToItem(textScroll, {0, handle->height() / 2}).y() + current;
        const auto targetY = target->mapToItem(textScroll, {0, target->height() / 2}).y() + current;
        const auto limit = textScroll->property("contentHeight").toReal() - textScroll->height();
        const auto lower = qMax(0.0, qMax(sourceY, targetY) - textScroll->height() + 6);
        const auto upper = qMin(limit, qMin(sourceY, targetY) - 6);
        QVERIFY(lower <= upper);
        QVERIFY(textScroll->setProperty("contentY", qBound(lower, current, upper)));
        const auto start = handle->mapToScene({handle->width() / 2, handle->height() / 2}).toPoint();
        const auto end = target->mapToScene({target->width() / 2, target->height() / 2}).toPoint();
        QTest::mousePress(window, Qt::LeftButton, Qt::NoModifier, start);
        QTest::mouseMove(window, end);
        QTest::mouseRelease(window, Qt::LeftButton, Qt::NoModifier, end);
    };
    dragTo(findItem(listEditor, "reviewAddedText1Drag"), paragraphEditor);
    QTRY_VERIFY(listEditor->y() < paragraphEditor->y());
    auto *mixedCard = findItem(window->contentItem(), "reviewIllustration0");
    QVERIFY(mixedCard && mixedCard->isVisible());
    QCOMPARE(mixedCard->parentItem(), listEditor->parentItem());
    dragTo(findItem(mixedCard, "reviewIllustration0Drag"), listEditor);
    QTRY_VERIFY(listEditor->y() < mixedCard->y() && mixedCard->y() < paragraphEditor->y());

    clickBlock(listEditor);
    addBlock("caption");
    auto *caption = findItem(window->contentItem(), "reviewAddedText3");
    QVERIFY(caption);
    QTRY_VERIFY(listEditor->y() < caption->y() && caption->y() < mixedCard->y());
    QTRY_VERIFY(caption->hasActiveFocus());
    QVERIFY(caption->setProperty("text", QString("abc")));
    QVERIFY(caption->setProperty("cursorPosition", 1));
    QTest::keyClick(window, Qt::Key_Delete);
    QCOMPARE(caption->property("text").toString(), QString("ac"));
    clickBlock(mixedCard, Qt::ControlModifier);
    QTRY_VERIFY(caption->property("blockSelected").toBool() && mixedCard->property("blockSelected").toBool());
    clickBlock(paragraphEditor, Qt::ControlModifier);
    QTRY_VERIFY(paragraphEditor->property("blockSelected").toBool());
    clickBlock(paragraphEditor, Qt::ControlModifier);
    QTRY_VERIFY(!paragraphEditor->property("blockSelected").toBool());

    clickBlock(caption);
    addBlock("p");
    auto *intermediate = findItem(window->contentItem(), "reviewAddedText4");
    QVERIFY(intermediate);
    QTRY_VERIFY(caption->y() < intermediate->y() && intermediate->y() < mixedCard->y());
    clickBlock(caption);
    clickBlock(mixedCard, Qt::ShiftModifier);
    QTRY_VERIFY(caption->property("blockSelected").toBool()
                && intermediate->property("blockSelected").toBool()
                && mixedCard->property("blockSelected").toBool());
    QVERIFY(!listEditor->property("blockSelected").toBool());
    QVERIFY(!paragraphEditor->property("blockSelected").toBool());
    clickBlock(intermediate, Qt::ShiftModifier);
    QTRY_VERIFY(!mixedCard->property("blockSelected").toBool());
    QVERIFY(caption->property("blockSelected").toBool());
    QVERIFY(intermediate->property("blockSelected").toBool());
    clickBlock(mixedCard);
    clickBlock(caption, Qt::ShiftModifier);
    QTRY_VERIFY(mixedCard->property("blockSelected").toBool()
                && intermediate->property("blockSelected").toBool()
                && caption->property("blockSelected").toBool());
    QTest::keyClick(window, Qt::Key_Delete);
    QTRY_VERIFY(!findItem(window->contentItem(), "reviewAddedText3"));
    QTRY_VERIFY(!findItem(window->contentItem(), "reviewAddedText4"));
    QTRY_VERIFY(!mixedCard->isVisible());
    QVERIFY(paragraphEditor->isVisible());
    QTest::qWait(50);
    click(window, "reviewRestoreIllustration");
    QTRY_VERIFY(mixedCard->isVisible());

    auto *frame = findItem(window->contentItem(), "reviewPdfIllustrationFrame0");
    auto *drawArea = window->findChild<QQuickItem *>("reviewDrawCrop");
    QVERIFY(frame && drawArea);
    QTRY_VERIFY(frame->isVisible());
    QVERIFY(qAbs(frame->width() / drawArea->width() - (crop[2].toDouble() - crop[0].toDouble())) < 0.001);
    QVERIFY(qAbs(frame->height() / drawArea->height() - (crop[3].toDouble() - crop[1].toDouble())) < 0.001);
    clickBlock(mixedCard);
    drawPdfArea(window, {0.4, 0.4}, {0.7, 0.65});

    click(window, "reviewNextPage");
    QTRY_COMPARE_WITH_TIMEOUT(backend.review().value("page").toInt(), 2, 10000);
    click(window, "reviewPreviousPage");
    QTRY_COMPARE_WITH_TIMEOUT(backend.review().value("page").toInt(), 1, 10000);
    QCOMPARE(backend.review().value("texts").toList().first().toString(), QString("q <&"));
    QVERIFY(backend.review().value("texts").toList().at(1).isNull());
    QCOMPARE(backend.review().value("formats").toList().first().toString(), QString("h1"));
    const auto addedBlocks = backend.review().value("addedBlocks").toList();
    QCOMPARE(addedBlocks.size(), 2);
    QCOMPARE(addedBlocks[0].toMap().value("text").toString(), QString("First item\nSecond item"));
    QCOMPARE(addedBlocks[0].toMap().value("format").toString(), QString("ol"));
    QCOMPARE(addedBlocks[1].toMap().value("text").toString(), QString("An added paragraph."));
    QCOMPARE(addedBlocks[1].toMap().value("format").toString(), QString("definition"));
    const auto mixedOrder = backend.review().value("blockOrder").toList();
    QCOMPARE(mixedOrder.size(), 4);
    QCOMPARE(mixedOrder[2].toList().first().toString(), QString("figure"));
    const auto editedCrop = backend.review().value("figures").toList().first().toMap().value("crop").toList();
    QCOMPARE(editedCrop.size(), 4);
    QVERIFY(qAbs(editedCrop[0].toDouble() - 0.4) < 0.02);
    QVERIFY(qAbs(editedCrop[2].toDouble() - 0.7) < 0.02);
    click(window, "reviewSaveEpub");
    QTRY_VERIFY_WITH_TIMEOUT(QFile::exists(output) && backend.reviewing() && !backend.reviewBusy() &&
                             backend.review().value("source").toString() == skipped, 15000);
    click(window, "reviewSkipBook");
    QTRY_VERIFY_WITH_TIMEOUT(!backend.running(), 10000);
    QCOMPARE(backend.succeeded(), 1);
    QCOMPARE(backend.skipped(), 1);
    QVERIFY(!QFile::exists(directory.filePath("EPUB/Second guide.epub")));

    const auto croppedWidth = std::ceil(preview.width() * editedCrop[2].toDouble())
                              - std::floor(preview.width() * editedCrop[0].toDouble());
    const auto croppedHeight = std::ceil(preview.height() * editedCrop[3].toDouble())
                               - std::floor(preview.height() * editedCrop[1].toDouble());
    QProcess inspect;
    inspect.start(QStandardPaths::findExecutable("python3"), {"-c", R"PY(
import struct
import sys
from xml.etree import ElementTree as ET
from zipfile import ZipFile

with ZipFile(sys.argv[1]) as epub:
    section = ET.fromstring(epub.read("EPUB/section-0001.xhtml"))
    content = list(section.itertext())
    assert "q <&" in content
    assert sys.argv[4] not in content
    assert section.find(".//{*}h1").text == "q <&"
    assert "An added paragraph." in content
    assert [item.text for item in section.findall(".//{*}ol/{*}li")] == ["First item", "Second item"]
    assert content.index("First item") < content.index("An added paragraph.")
    body = section.find("{*}body")
    assert list(body).index(body.find("{*}ol")) < list(body).index(body.find("{*}figure"))
    assert list(body).index(body.find("{*}figure")) < list(body).index(body.find("{*}div[@class='definition']"))
    assert any("page 2." in text for text in content)
    edited, original = [el.attrib["src"] for el in section.findall(".//{*}img")]
    assert edited != original
    assert struct.unpack(">II", epub.read("EPUB/" + edited)[16:24]) == tuple(map(int, sys.argv[2:4]))
    assert epub.read("EPUB/" + original)
    manifest = ET.fromstring(epub.read("EPUB/book.opf")).find("{*}manifest")
    assert {edited, original} <= {item.get("href") for item in manifest}
)PY", output, QString::number(int(croppedWidth)), QString::number(int(croppedHeight)), removedText});
    QVERIFY(inspect.waitForFinished());
    QVERIFY2(inspect.exitCode() == 0, inspect.readAllStandardError().constData());

    QFile saved(output);
    QVERIFY(saved.open(QIODevice::ReadOnly));
    const auto original = saved.readAll();
    saved.close();
    backend.convert(true, true);
    QTRY_VERIFY_WITH_TIMEOUT(backend.reviewing(), 15000);
    auto *reviewEditor = window->findChild<QObject *>("reviewEditor");
    QVERIFY(reviewEditor);
    const QSignalSpy closed(reviewEditor, SIGNAL(closed()));
    backend.cancel();
    QTRY_VERIFY_WITH_TIMEOUT(!backend.running(), 10000);
    QVERIFY(!backend.reviewing());
    QTRY_COMPARE(closed.size(), 1);
    QCOMPARE(backend.outcome(), QString("cancelled"));
    QVERIFY(saved.open(QIODevice::ReadOnly));
    QCOMPARE(saved.readAll(), original);
    saved.close();

    picker.epubs = {QUrl::fromLocalFile(output)};
    picker.references = {QUrl::fromLocalFile(source)};
    click(window, "editExistingEpub");
    auto *editDialog = window->findChild<QObject *>("editEpubDialog");
    QVERIFY(editDialog);
    QTRY_VERIFY(editDialog->property("opened").toBool());
    click(window, "pickEditingEpub");
    QCOMPARE(backend.reviewEpub(), output);
    click(window, "pickEditingPdf");
    QCOMPARE(backend.reviewPdf(), source);
    click(window, "startEditingEpub");
    QTRY_VERIFY_WITH_TIMEOUT(backend.reviewing() && !backend.reviewBusy(), 10000);
    QVERIFY(backend.review().value("existing").toBool());
    QCOMPARE(backend.review().value("source").toString(), output);
    QTRY_VERIFY(reviewEditor->property("opened").toBool());
    const auto *pdfPreview = window->findChild<QQuickItem *>("reviewPdfPreview");
    const auto *nextPage = window->findChild<QQuickItem *>("reviewNextPage");
    QVERIFY(pdfPreview && nextPage);
    QVERIFY(nextPage->mapToScene({0, 0}).y() >= pdfPreview->mapToScene({0, pdfPreview->height()}).y());

    auto *addTextButton = window->findChild<QQuickItem *>("reviewAddTextBlock");
    auto *ocrMenu = window->findChild<QObject *>("reviewOcrBlockType");
    QVERIFY(addTextButton && ocrMenu);
    QVERIFY(!window->findChild<QQuickItem *>("reviewRecognizeText"));
    QTRY_VERIFY(addTextButton->isEnabled());
    QVERIFY(addTextButton->mapToScene({0, 0}).y() >=
            textScroll->mapToScene({0, textScroll->height()}).y());
    const auto selectOcrFormat = [&](const QString &format) {
        click(window, "reviewAddTextBlock");
        QTRY_VERIFY(ocrMenu->property("opened").toBool());
        const auto name = QString("reviewOcrBlockType_%1").arg(format);
        auto *choice = findItem(window->contentItem(), name);
        QVERIFY(choice && choice->isVisible());
        QTest::mouseClick(window, Qt::LeftButton, Qt::NoModifier,
                          choice->mapToScene({30, choice->height() / 2}).toPoint());
        QTRY_VERIFY(!ocrMenu->property("visible").toBool());
        QVERIFY(reviewEditor->property("selectingText").toBool());
        QCOMPARE(reviewEditor->property("recognitionFormat").toString(), format);
    };
    selectOcrFormat("caption");
    click(window, "reviewAddTextBlock");
    QVERIFY(!reviewEditor->property("selectingText").toBool());
    QVERIFY(!findItem(window->contentItem(), "reviewAddedText0"));

    const auto startQuickOcr = [&](const QString &format) {
        click(window, "reviewQuickAdd_" + format);
        QVERIFY(reviewEditor->property("selectingText").toBool());
        QCOMPARE(reviewEditor->property("recognitionFormat").toString(), format);
        QVERIFY(!ocrMenu->property("visible").toBool());
    };
    for (const auto &format : QStringList{"p", "h1", "h2", "ol", "ul"}) {
        startQuickOcr(format);
        QVERIFY(!findItem(window->contentItem(), "reviewAddedText0"));
        click(window, "reviewAddTextBlock");
        QVERIFY(!reviewEditor->property("selectingText").toBool());
    }

    QProcess models;
    models.start("tesseract", {"--list-langs"});
    const bool englishOcr = models.waitForFinished() && models.exitCode() == 0 &&
                            models.readAllStandardOutput().split('\n').contains("eng");
    if (englishOcr) {
        auto *firstBlock = findItem(window->contentItem(), "reviewTextBlock0");
        QVERIFY(firstBlock);
        firstBlock->forceActiveFocus();
        QTest::keyClick(window, Qt::Key_A, Qt::ControlModifier);
        QTest::mouseClick(window, Qt::RightButton, Qt::NoModifier, firstBlock->mapToScene({20, 15}).toPoint());
        QTRY_VERIFY(formatMenu->property("opened").toBool());
        auto *replace = findItem(window->contentItem(), "reviewReplaceWithOcr");
        QVERIFY(replace && replace->isVisible() && replace->isEnabled());
        QTest::mouseClick(window, Qt::LeftButton, Qt::NoModifier,
                          replace->mapToScene({30, replace->height() / 2}).toPoint());
        QTRY_VERIFY(!formatMenu->property("visible").toBool());
        QSignalSpy ocr(&backend, &Backend::reviewTextReady);
        drawPdfArea(window, {0.075, 0.085}, {0.58, 0.15});
        QTRY_COMPARE_WITH_TIMEOUT(ocr.size(), 1, 15000);
        QVERIFY(backend.reviewError().isEmpty());
        const auto text = ocr.first().first().toString();
        QVERIFY2(text.contains("ustrated guide", Qt::CaseInsensitive), qPrintable(text));
        QVERIFY(!text.contains("sample chapter"));
        QCOMPARE(firstBlock->property("text").toString(), text);

        clickBlock(firstBlock);
        startQuickOcr("h2");
        drawPdfArea(window, {0.075, 0.145}, {0.65, 0.205});
        QTRY_COMPARE_WITH_TIMEOUT(ocr.size(), 2, 15000);
        auto *firstOcrBlock = findItem(window->contentItem(), "reviewAddedText0");
        QVERIFY(firstOcrBlock);
        QVERIFY2(firstOcrBlock->property("text").toString().contains("sample chapter"),
                 qPrintable(firstOcrBlock->property("text").toString()));
        QCOMPARE(firstOcrBlock->property("blockFormat").toString(), QString("h2"));
        QCOMPARE(firstBlock->property("text").toString(), text);
        const auto *illustration = findItem(window->contentItem(), "reviewIllustration0");
        QVERIFY(illustration);
        QTRY_VERIFY(firstBlock->y() < firstOcrBlock->y() && firstOcrBlock->y() < illustration->y());

        selectOcrFormat("pre");
        drawPdfArea(window, {0.075, 0.085}, {0.58, 0.15});
        QTRY_COMPARE_WITH_TIMEOUT(ocr.size(), 3, 15000);
        auto *secondOcrBlock = findItem(window->contentItem(), "reviewAddedText1");
        QVERIFY(secondOcrBlock);
        QCOMPARE(secondOcrBlock->property("text").toString(), text);
        QCOMPARE(secondOcrBlock->property("blockFormat").toString(), QString("pre"));
        QVERIFY(firstOcrBlock->property("text").toString().contains("sample chapter"));
        removeBlock(secondOcrBlock);
        QTRY_VERIFY(!findItem(window->contentItem(), "reviewAddedText1"));
        firstOcrBlock->forceActiveFocus();
        QTest::keyClick(window, Qt::Key_End);
        QTest::keyClick(window, Qt::Key_Exclam);
        QVERIFY(firstOcrBlock->property("text").toString().endsWith("!"));
    }

    auto *originalCard = findItem(window->contentItem(), "reviewIllustration0");
    QVERIFY(originalCard && originalCard->isVisible());
    clickBlock(originalCard);
    QTRY_COMPARE(reviewEditor->property("selectedFigureIndex").toInt(), 0);
    QTest::qWait(50);
    auto *addFigure = window->findChild<QQuickItem *>("reviewAddIllustration");
    QVERIFY(addFigure);
    QTRY_VERIFY(addFigure->isEnabled());
    click(window, "reviewAddIllustration");
    drawPdfArea(window, {0.3, 0.3}, {0.6, 0.5});
    auto *magnifier = window->findChild<QQuickItem *>("reviewCropMagnifier");
    auto *magnifiedImage = window->findChild<QQuickItem *>("reviewCropMagnifierImage");
    auto *pendingCorner = findItem(window->contentItem(), "reviewPendingCropCorner0");
    QVERIFY(magnifier && magnifiedImage && pendingCorner);
    QVERIFY(!magnifier->isVisible());
    const auto pendingPosition = pendingCorner->mapToScene({pendingCorner->width() / 2,
                                                            pendingCorner->height() / 2}).toPoint();
    QTest::mousePress(window, Qt::LeftButton, Qt::NoModifier, pendingPosition);
    QTRY_VERIFY(magnifier->isVisible());
    QTest::mouseRelease(window, Qt::LeftButton, Qt::NoModifier, pendingPosition);
    QTRY_VERIFY(!magnifier->isVisible());
    verifyVisible(window, {"reviewInsertIllustration"});
    click(window, "reviewInsertIllustration");
    QTRY_VERIFY(!reviewEditor->property("inserting").toBool());
    auto *addedCard = findItem(window->contentItem(), "reviewIllustration1");
    auto *definition = findItem(window->contentItem(), "reviewTextBlock3");
    QVERIFY(definition && addedCard);
    QCOMPARE(definition->property("blockFormat").toString(), QString("definition"));
    QTRY_VERIFY(originalCard->y() < addedCard->y() && addedCard->y() < definition->y());
    clickBlock(originalCard);
    QTest::qWait(50);
    click(window, "reviewRemoveIllustration");
    QVERIFY(!originalCard->isVisible());
    QTest::qWait(50);
    click(window, "reviewRestoreIllustration");
    originalCard = findItem(window->contentItem(), "reviewIllustration0");
    QVERIFY(originalCard && originalCard->isVisible() && addedCard && addedCard->isVisible());
    auto *originalPreview = findItem(window->contentItem(), "reviewIllustrationPreview0");
    auto *addedPreview = findItem(window->contentItem(), "reviewIllustrationPreview1");
    QVERIFY(originalPreview && addedPreview);
    QTRY_COMPARE(originalPreview->property("status").toInt(), 1);
    QTRY_COMPARE(addedPreview->property("status").toInt(), 1);
    auto *originalFrame = findItem(window->contentItem(), "reviewPdfIllustrationFrame0");
    auto *addedFrame = findItem(window->contentItem(), "reviewPdfIllustrationFrame1");
    QVERIFY(originalFrame && originalFrame->isVisible() && addedFrame && addedFrame->isVisible());
    QCOMPARE(QQmlProperty::read(originalFrame, "border.width").toInt(), 2);
    QCOMPARE(QQmlProperty::read(addedFrame, "border.width"), QQmlProperty::read(originalFrame, "border.width"));
    QCOMPARE(QQmlProperty::read(addedFrame, "border.color"), QQmlProperty::read(originalFrame, "border.color"));
    for (int corner = 0; corner < 4; ++corner) {
        const auto *originalHandle = findItem(originalFrame, QString("reviewPdfIllustrationFrame0Corner%1").arg(corner));
        const auto *addedHandle = findItem(addedFrame, QString("reviewPdfIllustrationFrame1Corner%1").arg(corner));
        QVERIFY(originalHandle && originalHandle->isVisible() && originalHandle->isEnabled());
        QVERIFY(addedHandle && addedHandle->isVisible() && addedHandle->isEnabled());
    }

    QCOMPARE(reviewEditor->property("selectedFigureIndex").toInt(), 0);
    auto *addedHandle = findItem(addedFrame, "reviewPdfIllustrationFrame1Corner0");
    const auto cornerPosition = addedHandle->mapToScene({addedHandle->width() / 2, addedHandle->height() / 2}).toPoint();
    const auto newPosition = cornerPosition + QPoint(10, 8);
    const auto originalWidth = originalFrame->width();
    const auto addedWidth = addedFrame->width();
    const auto addedHeight = addedFrame->height();
    QTest::mousePress(window, Qt::LeftButton, Qt::NoModifier, cornerPosition);
    QTRY_VERIFY(magnifier->isVisible());
    QTRY_COMPARE(magnifiedImage->property("status").toInt(), 1);
    QCOMPARE(magnifiedImage->property("source").toUrl(), backend.review().value("preview").toUrl());
    const auto initialSample = magnifier->property("samplePoint").toPointF();
    QTest::mouseMove(window, newPosition);
    const auto *canvas = addedFrame->parentItem();
    QTRY_VERIFY(magnifier->property("samplePoint").toPointF().x() > initialSample.x());
    const auto sample = magnifier->property("samplePoint").toPointF();
    QVERIFY(qAbs(sample.x() - addedFrame->x() / canvas->width()) < 0.001);
    QVERIFY(qAbs(sample.y() - addedFrame->y() / canvas->height()) < 0.001);
    QCOMPARE(magnifiedImage->width(), 3 * canvas->width());
    const QRectF previewBounds(0, 0, pdfPreview->width(), pdfPreview->height());
    QVERIFY(previewBounds.contains(QRectF(magnifier->x(), magnifier->y(), magnifier->width(), magnifier->height())));
    QTest::mouseRelease(window, Qt::LeftButton, Qt::NoModifier, newPosition);
    QTRY_VERIFY(!magnifier->isVisible());
    QTRY_COMPARE(reviewEditor->property("selectedFigureIndex").toInt(), 1);
    QCOMPARE(originalFrame->width(), originalWidth);
    QVERIFY(qAbs(addedFrame->width() - (addedWidth - 10)) < 1);
    QVERIFY(qAbs(addedFrame->height() - (addedHeight - 8)) < 1);
    QVERIFY(originalFrame->isVisible() && addedFrame->isVisible());
    const auto *firstNumber = findItem(window->contentItem(), "reviewPdfIllustrationNumber0");
    const auto *secondNumber = findItem(window->contentItem(), "reviewPdfIllustrationNumber1");
    QVERIFY(firstNumber && secondNumber);
    QCOMPARE(firstNumber->property("text").toString(), QString("#1"));
    QCOMPARE(secondNumber->property("text").toString(), QString("#2"));
    dragTo(findItem(originalCard, "reviewIllustration0Drag"), addedCard);
    QTRY_COMPARE(firstNumber->property("text").toString(), QString("#2"));
    QCOMPARE(secondNumber->property("text").toString(), QString("#1"));

    QSignalSpy epubPreview(&backend, &Backend::reviewPreviewReady);
    click(window, "reviewOpenReader");
    QTRY_COMPARE_WITH_TIMEOUT(epubPreview.size(), 1, 10000);
    const auto html = epubPreview.first().first().toString();
    QCOMPARE(html.count("<img "), 2);
    QVERIFY(html.contains("An added paragraph."));
    auto *reader = window->findChild<QObject *>("reviewReaderDialog");
    QVERIFY(reader);
    QTRY_VERIFY(reader->property("opened").toBool());
    const auto *readerDocument = findItem(window->contentItem(), "reviewReaderDocument");
    QVERIFY(readerDocument && readerDocument->isVisible());
    QVERIFY(readerDocument->property("contentHeight").toReal() > 200);
    QTest::keyClick(window, Qt::Key_Escape);
    QTRY_VERIFY(!reader->property("visible").toBool());

    originalCard = findItem(window->contentItem(), "reviewIllustration0");
    QVERIFY(originalCard);
    clickBlock(originalCard);
    QTRY_COMPARE(reviewEditor->property("selectedFigureIndex").toInt(), 0);
    click(window, "reviewNextIllustrated");
    QTRY_COMPARE_WITH_TIMEOUT(backend.review().value("page").toInt(), 3, 10000);
    click(window, "reviewPreviousIllustrated");
    QTRY_COMPARE_WITH_TIMEOUT(backend.review().value("page").toInt(), 1, 10000);
    const auto updated = backend.review().value("figures").toList();
    QCOMPARE(updated.size(), 2);
    QVERIFY(!updated[0].toMap().value("removed").toBool());
    QVERIFY(updated[1].toMap().value("added").toBool());
    QVariantList figureOrder;
    for (const auto &entry : backend.review().value("blockOrder").toList()) {
        const auto block = entry.toList();
        if (block.first().toString() == "figure")
            figureOrder.append(block.last());
    }
    QCOMPARE(figureOrder, QVariantList({1, 0}));
    const auto resizedCrop = updated[1].toMap().value("crop").toList();
    QCOMPARE(resizedCrop.size(), 4);
    QVERIFY(resizedCrop[0].toDouble() > 0.3);
    QVERIFY(resizedCrop[1].toDouble() > 0.3);
    click(window, "reviewSaveEpub");
    QTRY_VERIFY_WITH_TIMEOUT(!backend.running(), 10000);
    const auto editedPath = directory.filePath("EPUB/Illustrated guide-edited.epub");
    QCOMPARE(backend.savedReview(), editedPath);
    QVERIFY(QFile::exists(editedPath));
    QVERIFY(saved.open(QIODevice::ReadOnly));
    QCOMPARE(saved.readAll(), original);
    inspect.start(QStandardPaths::findExecutable("python3"), {"-c", R"PY(
import sys
from xml.etree import ElementTree as ET
from zipfile import ZipFile

with ZipFile(sys.argv[1]) as epub:
    section = ET.fromstring(epub.read("EPUB/section-0001.xhtml"))
    edited, first, second = [el.attrib["src"] for el in section.findall(".//{*}img")]
    assert edited == "manual-1-2.png"
    assert first.startswith("manual")
    assert not second.startswith("manual")
    assert epub.read("EPUB/" + edited).startswith(b"\x89PNG")
    if sys.argv[2] == "ocr":
        assert any("ustrated guide" in text.lower() for text in section.itertext())
        assert "q <&" not in list(section.itertext())
        assert any("sample chapter" in heading.text and heading.text.endswith("!")
                   for heading in section.findall(".//{*}h2"))
)PY", editedPath, englishOcr ? "ocr" : ""});
    QVERIFY(inspect.waitForFinished());
    QVERIFY2(inspect.exitCode() == 0, inspect.readAllStandardError().constData());
}

QTEST_MAIN(BookConvertTests)
#include "bookconvert_tests.moc"
