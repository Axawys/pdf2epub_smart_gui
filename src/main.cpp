#include "backend.h"
#include "portalfilepicker.h"
#include "theme.h"
#include "translator.h"
#include "worker.h"

#include <QCoreApplication>
#include <QDir>
#include <QGuiApplication>
#include <QIcon>
#include <QProcess>
#include <QProcessEnvironment>
#include <QQmlApplicationEngine>
#include <QQmlContext>
#include <QQuickStyle>
#include <QStandardPaths>
#include <QTemporaryDir>
#include <cstdio>

namespace {
int convertFromTerminal(int argc, char **argv)
{
    QCoreApplication app(argc, argv);
    app.setApplicationName("bookconvert");
    QTemporaryDir temporary;
    const auto worker = extractWorker(temporary);
    const auto python = QStandardPaths::findExecutable("python3");
    if (worker.isEmpty() || python.isEmpty()) {
        std::fputs("Python 3 or the conversion scripts are unavailable.\n", stderr);
        return 1;
    }
    QProcess process;
    auto environment = QProcessEnvironment::systemEnvironment();
    environment.insert("BOOKCONVERT_HOME", booksDirectory());
    process.setProcessEnvironment(environment);
    process.setProcessChannelMode(QProcess::ForwardedChannels);
    process.setInputChannelMode(QProcess::ForwardedInputChannel);
    const auto arguments = app.arguments().value(1) == "--help" ? QStringList{"--help"} : app.arguments().mid(2);
    process.start(python, QStringList{"-B", worker} + arguments);
    if (!process.waitForStarted() || !process.waitForFinished(-1))
        return 1;
    return process.exitStatus() == QProcess::NormalExit ? process.exitCode() : 1;
}
}

int main(int argc, char **argv)
{
    if (argc > 1 && (QByteArray(argv[1]) == "convert" || QByteArray(argv[1]) == "--help"))
        return convertFromTerminal(argc, argv);

    QGuiApplication app(argc, argv);
    app.setApplicationName("bookconvert");
    app.setApplicationDisplayName("PDF2EPUB");
    app.setApplicationVersion("1.0.22");
    app.setDesktopFileName("bookconvert");
    app.setWindowIcon(QIcon(":/bookconvert.svg"));
    QQuickStyle::setStyle("Material");

    Translator translator;
    app.installTranslator(&translator);
    Theme theme;
    PortalFilePicker picker;
    Backend backend(&picker, booksDirectory());

    const auto inputs = app.arguments().mid(app.arguments().value(1) == "open" ? 2 : 1);
    QList<QUrl> urls;
    for (const auto &input : inputs)
        urls.append(QUrl::fromUserInput(input, QDir::currentPath(), QUrl::AssumeLocalFile));
    backend.addUrls(urls);

    QQmlApplicationEngine engine;
    QObject::connect(&translator, &Translator::changed, &engine, &QQmlEngine::retranslate);
    engine.rootContext()->setContextProperty("translator", &translator);
    engine.rootContext()->setContextProperty("theme", &theme);
    engine.rootContext()->setContextProperty("backend", &backend);
    engine.load(QUrl("qrc:/Main.qml"));
    if (engine.rootObjects().isEmpty())
        return 1;
    return app.exec();
}
