import QtQuick
import QtQuick.Controls
import QtQuick.Controls.Material
import QtQuick.Layouts

ApplicationWindow {
    id: window
    objectName: "bookconvertWindow"
    width: 930
    height: 644
    minimumWidth: 360
    minimumHeight: 420
    visible: true
    title: "PDF2EPUB"
    color: "#111316"
    Material.theme: Material.Dark
    Material.accent: theme.accent
    Material.roundedScale: theme.radius

    readonly property color surface: "#1a1d21"
    readonly property color borderColor: "#33373e"
    readonly property color foreground: "#f0f1f3"
    readonly property color secondary: "#adb1b9"
    readonly property color success: "#a8d6b4"
    readonly property color danger: "#ffb3aa"
    readonly property bool editable: !backend.running && !backend.picking
    readonly property bool compact: width < 760
    readonly property bool compactColumns: compact && width >= 520
    readonly property int panelMargin: compact ? 12 : 16
    property bool closeConfirmed: false
    property bool closeAfterStop: false

    function startConversion() {
        if (editable && backend.count > 0)
            backend.convert(overwrite.checked, reviewBeforeSave.checked)
    }

    function statusLabel(status) {
        switch (status) {
        case "working": return qsTr("Converting")
        case "complete": return qsTr("Saved")
        case "skipped": return qsTr("Already exists")
        case "review-skipped": return qsTr("Skipped")
        case "failed": return qsTr("Error")
        default: return qsTr("Waiting")
        }
    }

    function stageLabel(stage) {
        switch (stage) {
        case "start": return qsTr("Preparing file")
        case "extract": return qsTr("Reading PDF pages")
        case "images": return qsTr("Extracting images")
        case "ocr-model": return qsTr("Downloading the Russian OCR model")
        case "ocr": return qsTr("Recognizing scanned pages")
        case "optimize": return qsTr("Compressing illustrations")
        case "assemble": return qsTr("Assembling pages")
        case "package": return qsTr("Packaging EPUB")
        case "toc": return qsTr("Checking the table of contents")
        case "review": return qsTr("Preparing review")
        case "write": return qsTr("Saving EPUB")
        case "stopping": return qsTr("Stopping")
        }
        return qsTr("Ready to convert")
    }

    function localCount(value) {
        return Number(value).toLocaleString(Qt.locale(translator.language), "f", 0)
    }

    onClosing: function (event) {
        if (!closeConfirmed && (backend.running || backend.pending)) {
            event.accepted = false
            exitDialog.open()
        }
    }

    Connections {
        target: backend
        function onActivityChanged() {
            if (window.closeAfterStop && !backend.running)
                window.close()
        }
    }

    Shortcut { sequence: "Ctrl+O"; context: Qt.ApplicationShortcut; enabled: window.editable && !editDialog.opened; onActivated: backend.chooseFiles() }
    Shortcut { sequence: "Ctrl+Shift+O"; context: Qt.ApplicationShortcut; enabled: window.editable && !editDialog.opened; onActivated: backend.chooseOutput() }
    Shortcut { sequence: "Space"; context: Qt.ApplicationShortcut; enabled: window.editable && !helpDialog.opened && !exitDialog.opened && !editDialog.opened; onActivated: window.startConversion() }
    Shortcut { sequence: "Q"; context: Qt.ApplicationShortcut; enabled: !backend.picking && !backend.reviewing && !editDialog.opened; onActivated: window.close() }
    Shortcut { sequence: "?"; context: Qt.ApplicationShortcut; enabled: !backend.reviewing && !editDialog.opened; onActivated: helpDialog.open() }

    ReviewEditor {
        parent: Overlay.overlay
        controller: backend
        surface: window.surface
        borderColor: window.borderColor
        foreground: window.foreground
        secondary: window.secondary
        danger: window.danger
        accent: theme.accent
        radius: theme.radius
    }

    Dialog {
        id: editDialog
        objectName: "editEpubDialog"
        parent: Overlay.overlay
        anchors.centerIn: parent
        width: Math.min(490, window.width - 30)
        modal: true
        title: qsTr("Edit an existing EPUB")
        closePolicy: Popup.CloseOnEscape

        ColumnLayout {
            width: parent.width
            spacing: 10
            Button {
                objectName: "pickEditingEpub"
                text: qsTr("Choose EPUB")
                enabled: !backend.picking
                onClicked: backend.chooseReviewEpub()
            }
            Label {
                Layout.fillWidth: true
                elide: Text.ElideMiddle
                text: backend.reviewEpub || qsTr("EPUB to edit")
                textFormat: Text.PlainText
                ToolTip.visible: epubPathHover.hovered && !!backend.reviewEpub
                ToolTip.text: backend.reviewEpub
                HoverHandler { id: epubPathHover }
            }
            Button {
                objectName: "pickEditingPdf"
                text: qsTr("Choose reference PDF")
                enabled: !backend.picking
                onClicked: backend.chooseReviewPdf()
            }
            Label {
                Layout.fillWidth: true
                elide: Text.ElideMiddle
                text: backend.reviewPdf || qsTr("Original PDF")
                textFormat: Text.PlainText
                ToolTip.visible: pdfPathHover.hovered && !!backend.reviewPdf
                ToolTip.text: backend.reviewPdf
                HoverHandler { id: pdfPathHover }
            }
            Label {
                Layout.fillWidth: true
                wrapMode: Text.Wrap
                color: window.secondary
                text: qsTr("The edited copy will be saved in the export folder.")
            }
            Label {
                Layout.fillWidth: true
                visible: !!backend.problem
                color: window.danger
                text: backend.problem
                textFormat: Text.PlainText
                wrapMode: Text.Wrap
            }
            RowLayout {
                Layout.fillWidth: true
                Item { Layout.fillWidth: true }
                Button {
                    text: qsTr("Cancel")
                    flat: true
                    onClicked: editDialog.close()
                }
                Button {
                    objectName: "startEditingEpub"
                    text: qsTr("Open editor")
                    highlighted: true
                    enabled: !backend.picking && !!backend.reviewEpub && !!backend.reviewPdf
                    onClicked: if (backend.editEpub()) editDialog.close()
                }
            }
        }
    }

    Dialog {
        id: helpDialog
        anchors.centerIn: parent
        width: Math.min(440, window.width - 48)
        modal: true
        title: qsTr("Keyboard shortcuts")
        standardButtons: Dialog.Ok
        Label {
            padding: 4
            text: qsTr("Space · convert\nCtrl+O · choose PDF\nCtrl+Shift+O · choose destination\nQ · close")
        }
    }

    Dialog {
        id: exitDialog
        anchors.centerIn: parent
        width: Math.min(440, window.width - 48)
        modal: true
        z: 2
        title: qsTr("Exit PDF2EPUB?")
        standardButtons: Dialog.Yes | Dialog.No
        onAccepted: {
            window.closeConfirmed = true
            if (backend.running) {
                window.closeAfterStop = true
                backend.cancel()
            } else {
                window.close()
            }
        }
        Label { text: backend.running ? qsTr("The active conversion will stop.") : qsTr("The current queue will be cleared.") }
    }

    ColumnLayout {
        anchors.fill: parent
        anchors.margins: window.compact ? 14 : 26
        spacing: window.compact ? 10 : 18
        LayoutMirroring.enabled: translator.mirrored
        LayoutMirroring.childrenInherit: true

        RowLayout {
            Layout.fillWidth: true
            Layout.preferredHeight: 47
            spacing: window.compact ? 6 : 12
            Image {
                source: "qrc:/bookconvert.svg"
                sourceSize.width: 42
                sourceSize.height: 42
                Layout.preferredWidth: window.compact ? 34 : 42
                Layout.preferredHeight: Layout.preferredWidth
                fillMode: Image.PreserveAspectFit
            }
            Label {
                text: "PDF2EPUB"
                color: window.foreground
                font.pixelSize: 24
                font.weight: Font.DemiBold
            }
            Item { Layout.fillWidth: true }
            Button {
                objectName: "editExistingEpub"
                text: qsTr("Edit EPUB")
                flat: true
                enabled: window.editable
                leftPadding: window.compact ? 8 : 16
                rightPadding: leftPadding
                onClicked: editDialog.open()
            }
            ToolButton {
                text: "?"
                Layout.preferredWidth: window.compact ? 32 : implicitWidth
                font.pixelSize: 20
                Accessible.name: qsTr("Keyboard shortcuts")
                ToolTip.visible: hovered
                ToolTip.text: Accessible.name
                onClicked: helpDialog.open()
            }
        }

        Flickable {
            id: contentScroll
            objectName: "contentScroll"
            Layout.fillWidth: true
            Layout.fillHeight: true
            clip: true
            contentWidth: width
            contentHeight: Math.max(height, panels.implicitHeight)
            interactive: contentHeight > height
            onInteractiveChanged: if (!interactive) contentY = 0
            boundsBehavior: Flickable.StopAtBounds
            ScrollBar.vertical: ScrollBar { policy: ScrollBar.AsNeeded }

            GridLayout {
                id: panels
                width: contentScroll.width
                height: contentScroll.contentHeight
                columns: window.compact ? 1 : 2
                columnSpacing: 16
                rowSpacing: 10

                Rectangle {
                    objectName: "queuePanel"
                    Layout.fillWidth: true
                    Layout.fillHeight: true
                    Layout.minimumWidth: window.compact ? 0 : 355
                    Layout.minimumHeight: window.compact ? 206 : 300
                    Layout.preferredHeight: window.compact ? 238 : 300
                    color: window.surface
                    border.color: window.borderColor
                    radius: theme.radius

                    DropArea {
                        id: dropArea
                        objectName: "pdfDropArea"
                        anchors.fill: parent
                        enabled: window.editable
                        onEntered: function (drag) { drag.accepted = drag.hasUrls }
                        onDropped: function (drop) {
                            if (drop.hasUrls) {
                                backend.addUrls(drop.urls)
                                drop.acceptProposedAction()
                            }
                        }
                    }

                    ColumnLayout {
                        anchors.fill: parent
                        anchors.margins: window.panelMargin
                        spacing: window.compact ? 6 : 10

                        Rectangle {
                            Layout.fillWidth: true
                            Layout.preferredHeight: window.compactColumns ? 66 : window.compact ? 100 : 146
                            color: dropArea.containsDrag ? Qt.tint(window.surface, Qt.rgba(theme.accent.r, theme.accent.g, theme.accent.b, 0.16)) : "#22262b"
                            border.color: dropArea.containsDrag ? theme.accent : "#424850"
                            border.width: 1
                            radius: theme.radius
                            GridLayout {
                                anchors.centerIn: parent
                                width: window.compactColumns ? parent.width - 24 : implicitWidth
                                columns: window.compactColumns ? 2 : 1
                                rowSpacing: 7
                                columnSpacing: 12
                                ColumnLayout {
                                    Layout.fillWidth: window.compactColumns
                                    Layout.alignment: Qt.AlignVCenter | Qt.AlignHCenter
                                    spacing: 2
                                    Label {
                                        Layout.alignment: window.compactColumns ? Qt.AlignLeading : Qt.AlignHCenter
                                        text: qsTr("Drop PDF files here")
                                        color: window.foreground
                                        font.pixelSize: 19
                                        font.weight: Font.DemiBold
                                    }
                                    Label {
                                        Layout.alignment: window.compactColumns ? Qt.AlignLeading : Qt.AlignHCenter
                                        text: qsTr("or choose them from a folder")
                                        color: window.secondary
                                        font.pixelSize: 13
                                    }
                                }
                                Button {
                                    id: chooseButton
                                    objectName: "chooseFilesButton"
                                    Layout.alignment: Qt.AlignVCenter | (window.compactColumns ? Qt.AlignTrailing : Qt.AlignHCenter)
                                    Layout.minimumWidth: 136
                                    text: qsTr("Choose PDF files")
                                    enabled: window.editable
                                    background: Rectangle {
                                        implicitHeight: 38
                                        radius: theme.radius
                                        color: chooseButton.down ? "#3d444c" : chooseButton.hovered ? "#343a42" : "#2a3037"
                                        border.color: chooseButton.visualFocus ? theme.accent : "#4a515a"
                                    }
                                    onClicked: backend.chooseFiles()
                                }
                            }
                        }

                        RowLayout {
                            Layout.fillWidth: true
                            Layout.topMargin: window.compact ? 0 : 4
                            Label {
                                text: qsTr("Queue")
                                color: window.foreground
                                font.pixelSize: 16
                                font.weight: Font.DemiBold
                            }
                            Label {
                                text: localCount(backend.count)
                                color: window.secondary
                                font.pixelSize: 13
                                visible: backend.count > 0
                            }
                            Item { Layout.fillWidth: true }
                            Button {
                                text: qsTr("Clear")
                                flat: true
                                enabled: window.editable && backend.count > 0
                                onClicked: backend.clear()
                            }
                        }

                        Rectangle {
                            Layout.fillWidth: true
                            Layout.fillHeight: true
                            color: "#15171a"
                            border.color: window.borderColor
                            radius: theme.radius
                            Label {
                                anchors.centerIn: parent
                                text: qsTr("Selected files will appear here")
                                color: window.secondary
                                visible: backend.count === 0
                                font.pixelSize: 13
                            }
                            ListView {
                                id: list
                                objectName: "queueList"
                                anchors.fill: parent
                                anchors.margins: 1
                                model: backend
                                clip: true
                                ScrollBar.vertical: ScrollBar {}
                                delegate: Rectangle {
                                    id: entry
                                    required property int index
                                    required property string fileName
                                    required property string filePath
                                    required property string fileStatus
                                    required property string fileDetail
                                    width: ListView.view.width
                                    height: window.compact ? 42 : 54
                                    color: fileStatus === "working" ? "#292820" : index % 2 ? "#1a1d20" : "#15171a"

                                    RowLayout {
                                        anchors.fill: parent
                                        anchors.leftMargin: 12
                                        anchors.rightMargin: 5
                                        spacing: 8
                                        Label {
                                            Layout.fillWidth: true
                                            text: entry.fileName
                                            color: window.foreground
                                            font.pixelSize: 14
                                            elide: Text.ElideMiddle
                                            HoverHandler { id: fileHover }
                                            ToolTip.visible: fileHover.hovered
                                            ToolTip.delay: 400
                                            ToolTip.text: entry.filePath
                                        }
                                        Label {
                                            text: window.statusLabel(entry.fileStatus)
                                            color: entry.fileStatus === "failed" ? window.danger :
                                                   entry.fileStatus === "complete" ? window.success :
                                                   entry.fileStatus === "working" ? theme.accent : window.secondary
                                            font.pixelSize: 12
                                            HoverHandler { id: statusHover }
                                            ToolTip.visible: statusHover.hovered && entry.fileDetail.length > 0
                                            ToolTip.text: entry.fileDetail
                                        }
                                        ToolButton {
                                            text: "×"
                                            font.pixelSize: 18
                                            Layout.preferredWidth: 34
                                            enabled: window.editable
                                            Accessible.name: qsTr("Remove from queue")
                                            onClicked: backend.remove(entry.index)
                                        }
                                    }
                                }
                            }
                        }
                    }
                }

                Rectangle {
                    objectName: "exportPanel"
                    Layout.fillWidth: window.compact
                    Layout.preferredWidth: window.compact ? -1 : 325
                    Layout.minimumWidth: window.compact ? 0 : 285
                    Layout.fillHeight: true
                    Layout.minimumHeight: exportLayout.implicitHeight + window.panelMargin * 2
                    color: window.surface
                    border.color: window.borderColor
                    radius: theme.radius

                    ColumnLayout {
                        id: exportLayout
                        anchors.fill: parent
                        anchors.margins: window.panelMargin
                        spacing: window.compact ? 6 : 8

                        Label {
                            text: qsTr("Export")
                            color: window.foreground
                            font.pixelSize: 19
                            font.weight: Font.DemiBold
                            Layout.bottomMargin: 4
                        }
                        GridLayout {
                            Layout.fillWidth: true
                            columns: window.compactColumns ? 2 : 1
                            uniformCellWidths: window.compactColumns
                            columnSpacing: 16
                            rowSpacing: window.compact ? 6 : 8

                            ColumnLayout {
                                Layout.fillWidth: true
                                Layout.minimumWidth: 0
                                Layout.alignment: Qt.AlignTop
                                spacing: window.compact ? 3 : 8
                                Label { text: qsTr("Destination"); color: window.secondary; font.pixelSize: 13 }
                                RowLayout {
                                    Layout.fillWidth: true
                                    spacing: 7
                                    Label {
                                        objectName: "destinationPath"
                                        Layout.fillWidth: true
                                        text: backend.displayOutputDirectory
                                        color: window.foreground
                                        elide: Text.ElideMiddle
                                        font.pixelSize: 13
                                        HoverHandler { id: pathHover }
                                        ToolTip.visible: pathHover.hovered
                                        ToolTip.text: backend.displayOutputDirectory
                                    }
                                    Button {
                                        id: chooseOutputButton
                                        objectName: "chooseOutputButton"
                                        Layout.preferredHeight: 34
                                        leftPadding: 12
                                        rightPadding: 12
                                        topInset: 0
                                        bottomInset: 0
                                        leftInset: 0
                                        rightInset: 0
                                        text: qsTr("Change")
                                        enabled: window.editable
                                        background: Rectangle {
                                            color: chooseOutputButton.down ? "#3d444c" :
                                                   chooseOutputButton.hovered ? "#343a42" : "#2a3037"
                                            border.color: chooseOutputButton.visualFocus ? theme.accent : "#4a515a"
                                        }
                                        onClicked: backend.chooseOutput()
                                    }
                                }
                                CheckBox {
                                    id: overwrite
                                    objectName: "overwriteExisting"
                                    Layout.fillWidth: true
                                    enabled: window.editable
                                    text: qsTr("Replace existing EPUB files")
                                }
                                CheckBox {
                                    id: reviewBeforeSave
                                    objectName: "reviewBeforeSave"
                                    Layout.fillWidth: true
                                    enabled: window.editable
                                    text: qsTr("Review before saving")
                                }
                            }

                            Rectangle {
                                visible: !window.compactColumns
                                Layout.fillWidth: true
                                Layout.preferredHeight: 1
                                color: window.borderColor
                            }

                            ColumnLayout {
                                Layout.fillWidth: true
                                Layout.minimumWidth: 0
                                Layout.alignment: Qt.AlignTop
                                spacing: window.compact ? 6 : 8
                                RowLayout {
                                    Layout.fillWidth: true
                                    Label {
                                        text: qsTr("Progress")
                                        color: window.foreground
                                        font.pixelSize: 16
                                        font.weight: Font.DemiBold
                                    }
                                    Item { Layout.fillWidth: true }
                                    Label {
                                        color: window.secondary
                                        font.pixelSize: 12
                                        text: qsTr("%1 of %2 files").arg(localCount(backend.completed)).arg(localCount(backend.count))
                                    }
                                }
                                ProgressBar {
                                    objectName: "batchProgress"
                                    Layout.fillWidth: true
                                    from: 0
                                    to: Math.max(1, backend.count)
                                    value: backend.completed
                                }
                                Label {
                                    Layout.fillWidth: true
                                    color: window.foreground
                                    font.pixelSize: 13
                                    elide: Text.ElideMiddle
                                    text: backend.running && backend.currentBook.length > 0 ? backend.currentBook :
                                          backend.outcome === "cancelled" ? qsTr("Conversion stopped") :
                                          backend.outcome === "review-complete" ? (backend.savedReview
                                              ? qsTr("Edited copy saved") : qsTr("Editor closed")) :
                                          backend.outcome === "review-failed" ? qsTr("Could not open EPUB") :
                                          backend.outcome.length > 0 ?
                                              qsTr("Saved %1 · skipped %2 · errors %3").arg(localCount(backend.succeeded))
                                                  .arg(localCount(backend.skipped)).arg(localCount(backend.failed)) :
                                              window.stageLabel(backend.stage)
                                }
                                Label {
                                    Layout.fillWidth: true
                                    visible: !!backend.savedReview
                                    text: backend.savedReview
                                    textFormat: Text.PlainText
                                    elide: Text.ElideMiddle
                                    color: window.secondary
                                    font.pixelSize: 12
                                    HoverHandler { id: savedHover }
                                    ToolTip.visible: savedHover.hovered
                                    ToolTip.text: backend.savedReview
                                }
                                Label {
                                    Layout.fillWidth: true
                                    visible: backend.running && backend.currentBook.length > 0
                                    color: window.secondary
                                    font.pixelSize: 12
                                    elide: Text.ElideRight
                                    text: backend.stageTotal > 0 ? window.stageLabel(backend.stage) + " · " +
                                              qsTr("%1 of %2 pages").arg(localCount(backend.stageCurrent)).arg(localCount(backend.stageTotal)) :
                                              window.stageLabel(backend.stage)
                                }
                                ProgressBar {
                                    Layout.fillWidth: true
                                    visible: backend.running
                                    indeterminate: backend.stageTotal === 0
                                    from: 0
                                    to: Math.max(1, backend.stageTotal)
                                    value: backend.stageCurrent
                                }
                                Label {
                                    Layout.fillWidth: true
                                    visible: backend.problem.length > 0
                                    text: backend.problem
                                    color: window.danger
                                    textFormat: Text.PlainText
                                    wrapMode: Text.Wrap
                                    maximumLineCount: 3
                                    elide: Text.ElideRight
                                    font.pixelSize: 12
                                    HoverHandler { id: errorHover }
                                    ToolTip.visible: errorHover.hovered
                                    ToolTip.text: backend.problem
                                }
                            }
                        }
                        Item { Layout.fillHeight: true }
                        GridLayout {
                            Layout.fillWidth: true
                            columns: window.compact && window.width >= 430 ? 2 : 1
                            columnSpacing: 8
                            rowSpacing: 4
                            Button {
                                objectName: "openFolderButton"
                                Layout.fillWidth: true
                                Layout.preferredHeight: 32
                                text: qsTr("Open folder")
                                flat: true
                                enabled: !backend.running
                                onClicked: backend.openOutput()
                            }
                            Button {
                                id: convertButton
                                objectName: "convertButton"
                                Layout.fillWidth: true
                                Layout.maximumWidth: 220
                                Layout.preferredHeight: window.compact ? 42 : 46
                                Layout.alignment: window.compact && window.width >= 430 ?
                                                  Qt.AlignTrailing | Qt.AlignVCenter : Qt.AlignHCenter
                                topInset: 0
                                bottomInset: 0
                                leftInset: 0
                                rightInset: 0
                                text: backend.running ? qsTr("Stop") : qsTr("Convert")
                                enabled: backend.running ? backend.stage !== "stopping" : window.editable && backend.count > 0
                                font.weight: Font.DemiBold
                                contentItem: Text {
                                    text: convertButton.text
                                    font: convertButton.font
                                    horizontalAlignment: Text.AlignHCenter
                                    verticalAlignment: Text.AlignVCenter
                                    color: !convertButton.enabled ? window.secondary : backend.running ? window.foreground : theme.accentText
                                }
                                background: Rectangle {
                                    radius: theme.radius
                                    color: !convertButton.enabled ? "#2a2e34" : backend.running ? "#34383f" :
                                           convertButton.down ? Qt.darker(theme.accent, 1.12) :
                                           convertButton.hovered ? Qt.lighter(theme.accent, 1.10) : theme.accent
                                    border.color: convertButton.visualFocus ? window.foreground : "transparent"
                                }
                                onClicked: backend.running ? backend.cancel() : window.startConversion()
                            }
                        }
                    }
                }
            }
        }
    }
}
