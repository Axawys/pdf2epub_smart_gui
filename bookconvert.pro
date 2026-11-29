QT += core gui qml quick quickcontrols2 dbus
CONFIG += c++17 release
TEMPLATE = app
TARGET = bookconvert

HEADERS += src/backend.h src/filepicker.h src/portalfilepicker.h src/theme.h src/translator.h src/worker.h
SOURCES += src/main.cpp src/backend.cpp src/portalfilepicker.cpp src/theme.cpp src/translator.cpp src/worker.cpp
RESOURCES += src/resources.qrc
