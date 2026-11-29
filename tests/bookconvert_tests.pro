QT += core gui qml quick quickcontrols2 testlib
CONFIG += c++17 release testcase
TEMPLATE = app
TARGET = bookconvert_tests

HEADERS += ../src/backend.h ../src/filepicker.h ../src/theme.h ../src/translator.h ../src/worker.h
SOURCES += bookconvert_tests.cpp ../src/backend.cpp ../src/theme.cpp ../src/translator.cpp ../src/worker.cpp
RESOURCES += ../src/resources.qrc
