pragma ComponentBehavior: Bound
import QtQuick
import QtQml.Models
import QtQuick.Controls
import QtQuick.Controls.Material
import QtQuick.Layouts

Popup {
    id: editor
    objectName: "reviewEditor"

    required property var controller
    required property color surface
    required property color borderColor
    required property color foreground
    required property color secondary
    required property color danger
    required property color accent
    required property int radius

    readonly property var pageData: controller.review
    readonly property int pageNumber: pageData.page || 0
    readonly property int pageCount: pageData.pages || 0
    readonly property int pdfPage: pageData.pdfPage || 0
    readonly property int pdfPages: pageData.pdfPages || 0
    readonly property int previousIllustrated: pageData.previousIllustrated || 0
    readonly property int nextIllustrated: pageData.nextIllustrated || 0
    readonly property var sectionTitles: Array.from(pageData.sections || [])
    readonly property var contents: Array.from(pageData.contents || [])
    readonly property bool bySection: sectionTitles.length > 0
    readonly property bool busy: controller.reviewBusy
    readonly property bool narrow: width < 670
    readonly property var selectedFigure: draftFigures[selectedFigureIndex] || null
    readonly property var figureFrames: draftFigures.map(figure => figureBounds(figure))
    readonly property int removedFigureIndex: draftFigures.findIndex(figure => figure.removed)
    property var figureNumbers: []
    readonly property int visibleBlockCount: blockDraft.count - draftFigures.filter(figure => figure.removed).length
    property var textBlocks: []
    ListModel { id: blockDraft }
    property int nextAddedId: 0
    property int nextRowId: 0
    property int activeBlockId: -1
    property int selectionAnchorId: -1
    property var selectedBlockIds: []
    property int insertionAnchorId: -1
    property var draftFigures: []
    property int blockDropIndex: -1
    property int selectedFigureIndex: -1
    property var pendingCrop: null
    property bool inserting: false
    property int loadedPage: 0
    property string loadedSource: ""
    property var contentsTarget: null
    property bool loadingPage: false
    property bool selectingText: false
    property bool recognizingText: false
    property var recognitionBox: null
    property string recognitionFormat: ""
    property var recognitionTarget: null
    property int recognitionStart: 0
    property int recognitionEnd: 0
    readonly property var formatChoices: [
        {label: qsTr("Paragraph"), type: "p"},
        ...[1, 2, 3, 4, 5, 6].map(level => ({label: qsTr("Heading %1").arg(level), type: "h" + level})),
        {label: qsTr("Bulleted list"), shortLabel: qsTr("Bullet list"), type: "ul"},
        {label: qsTr("Numbered list"), shortLabel: qsTr("Num. list"), type: "ol"},
        {label: qsTr("Code"), type: "pre"},
        {label: qsTr("Definition"), type: "definition"},
        {label: qsTr("Photo caption"), type: "caption"}
    ]

    function loadPage() {
        loadingPage = true
        const samePage = loadedPage === pageNumber && loadedSource === (pageData.source || "")
        const selected = samePage ? selectedFigureIndex : -1
        loadedPage = pageNumber
        loadedSource = pageData.source || ""
        textBlocks = Array.from(pageData.texts || [])
        const added = Array.from(pageData.addedBlocks || [])
        const formats = Array.from(pageData.formats || [])
        activateBlock(-1)
        blockDraft.clear()
        for (const [kind, slot] of pageData.blockOrder || []) {
            if (kind === "figure") {
                insertFigureRow(slot)
            } else if (slot < textBlocks.length) {
                blockDraft.append({rowId: nextRowId++, entryKind: "text", sourceSlot: slot, addedId: -1, figureIndex: -1,
                                   blockText: textBlocks[slot], blockType: formats[slot] || ""})
            } else {
                const index = slot - textBlocks.length
                blockDraft.append({rowId: nextRowId++, entryKind: "text", sourceSlot: -1, addedId: index, figureIndex: -1,
                                   blockText: added[index].text, blockType: added[index].format})
            }
        }
        nextAddedId = added.length
        draftFigures = Array.from(pageData.figures || [], figure => ({
            label: figure.label || "", original: figure.original ? Array.from(figure.original) : null,
            originalPage: figure.originalPage || 0, thumbnail: String(figure.thumbnail || ""),
            cropThumbnail: String(figure.cropThumbnail || ""),
            crop: figure.crop ? Array.from(figure.crop) : null, cropPage: figure.cropPage || 0,
            added: !!figure.added, removed: !!figure.removed
        }))
        if (draftFigures[selected] && !draftFigures[selected].removed) {
            const row = findBlockRow("figureIndex", selected)
            if (row >= 0)
                activateBlock(blockDraft.get(row).rowId, selected)
        }
        sectionChoice.currentIndex = bySection ? pageNumber - 1 : -1
        inserting = false
        pendingCrop = null
        blockDropIndex = -1
        resetTextSelection()
        pageField.text = pageData.pdfPage ? String(pageData.pdfPage) : ""
        if (!samePage)
            blockScroll.contentY = 0
        if (contentsTarget) {
            if (contentsTarget.page === pageNumber)
                showTopic(contentsTarget.block)
            contentsTarget = null
        }
        loadingPage = false
    }

    function cropEdits() {
        return draftFigures.map(figure => figure.crop
            ? {box: figure.crop, pdfPage: figure.cropPage, remove: figure.removed}
            : figure.removed ? {remove: true} : null)
    }

    function pageEdits() {
        const texts = textBlocks.map(() => null)
        const formats = Array.from(pageData.formats || [])
        const added = []
        const order = []
        for (let index = 0; index < blockDraft.count; ++index) {
            const block = blockDraft.get(index)
            if (block.entryKind === "figure") {
                order.push(["figure", block.figureIndex])
            } else if (block.sourceSlot >= 0) {
                texts[block.sourceSlot] = block.blockText
                formats[block.sourceSlot] = block.blockType
                order.push(["text", block.sourceSlot])
            } else {
                order.push(["text", texts.length + added.length])
                added.push({text: block.blockText, format: block.blockType})
            }
        }
        return {texts: texts, formats: formats, addedBlocks: added, blockOrder: order, crops: cropEdits()}
    }

    function moveBlock(from, to) {
        if (to >= 0 && from !== to) {
            blockDraft.move(from, to, 1)
            refreshFigureNumbers()
        }
    }

    function refreshFigureNumbers() {
        const numbers = draftFigures.map(() => 0)
        let number = 0
        for (let row = 0; row < blockDraft.count; ++row) {
            const index = blockDraft.get(row).figureIndex
            if (index >= 0 && draftFigures[index] && !draftFigures[index].removed)
                numbers[index] = ++number
        }
        figureNumbers = numbers
    }

    function nearestDrop(position) {
        let target = -1
        let distance = Infinity
        for (let index = 0; index < blockItems.count; ++index) {
            const item = blockItems.itemAt(index)
            if (!item || !item.visible)
                continue
            const dy = Math.abs(position.y - item.y - item.height / 2)
            if (dy < distance) {
                distance = dy
                target = index
            }
        }
        return target
    }

    function revealBlock(item) {
        if (!item?.visible)
            return
        if (item.y < blockScroll.contentY)
            blockScroll.contentY = item.y
        else if (item.y + item.height > blockScroll.contentY + blockScroll.height)
            blockScroll.contentY = item.y + Math.min(item.height, blockScroll.height) - blockScroll.height
    }

    function findBlockRow(role, value) {
        for (let row = 0; value >= 0 && row < blockDraft.count; ++row) {
            if (blockDraft.get(row)[role] === value)
                return row
        }
        return -1
    }

    function activateBlock(id, figureIndex = -1) {
        activeBlockId = id
        selectionAnchorId = id
        selectedBlockIds = []
        selectedFigureIndex = figureIndex
    }

    function toggleBlock(id) {
        const selected = !selectedBlockIds.length && activeBlockId >= 0 ? [activeBlockId] : selectedBlockIds
        const next = selected.includes(id) ? selected.filter(value => value !== id) : [...selected, id]
        selectionAnchorId = next[next.length - 1] ?? -1
        selectBlocks(next, selectionAnchorId)
    }

    function selectBlockRange(id) {
        const target = findBlockRow("rowId", id)
        const anchor = findBlockRow("rowId", selectionAnchorId)
        const start = anchor >= 0 ? anchor : target
        if (anchor < 0)
            selectionAnchorId = id

        const selected = []
        for (let row = Math.min(start, target); row <= Math.max(start, target); ++row) {
            const block = blockDraft.get(row)
            if (!draftFigures[block.figureIndex]?.removed)
                selected.push(block.rowId)
        }
        selectBlocks(selected, id)
    }

    function selectBlocks(ids, activeId) {
        selectedBlockIds = ids
        activeBlockId = activeId
        selectedFigureIndex = -1
        blockSelectionKeys.forceActiveFocus()
    }

    function insertionRow(anchor) {
        const row = findBlockRow("rowId", anchor)
        return row < 0 ? blockDraft.count : row + 1
    }

    function removeSelectedBlocks() {
        const selected = selectedBlockIds
        for (let row = blockDraft.count - 1; row >= 0; --row) {
            if (selected.includes(blockDraft.get(row).rowId))
                removeBlock(row)
        }
    }

    function openPdfPage(number) {
        if (number >= 1 && number <= pdfPages && number !== pdfPage)
            controller.goToReviewPage(bySection ? pageNumber : number, pageEdits(), number)
        else
            pageField.text = String(pdfPage)
    }

    function openSection(number) {
        if (number >= 1 && number <= pageCount && number !== pageNumber)
            controller.goToReviewPage(number, pageEdits(), 0)
    }

    function openTopic(topic) {
        contentsDialog.close()
        if (topic.page === pageNumber) {
            showTopic(topic.block)
        } else {
            contentsTarget = topic
            openSection(topic.page)
        }
    }

    function showTopic(index) {
        Qt.callLater(() => {
            let field = null
            for (let row = 0; index >= 0 && row < blockDraft.count; ++row) {
                if (blockDraft.get(row).sourceSlot === index) {
                    field = blockItems.itemAt(row)
                    break
                }
            }
            blockScroll.contentY = field?.visible
                ? Math.min(field.y, Math.max(0, blockScroll.contentHeight - blockScroll.height))
                : 0
            if (field?.visible) {
                activateBlock(field.rowId)
                field.forceActiveFocus()
            }
        })
    }

    function setTextFormat(field, format) {
        blockDraft.setProperty(field.blockIndex, "blockType", format)
    }

    function removeBlock(row) {
        if (row < 0)
            return
        const {rowId, figureIndex} = blockDraft.get(row)
        selectedBlockIds = selectedBlockIds.filter(id => id !== rowId)
        if (activeBlockId === rowId)
            activeBlockId = selectedBlockIds[selectedBlockIds.length - 1] ?? -1
        if (selectionAnchorId === rowId)
            selectionAnchorId = activeBlockId
        if (figureIndex >= 0) {
            removeFigure(figureIndex, row)
        } else {
            if (recognitionTarget && recognitionTarget === blockItems.itemAt(row))
                resetTextSelection()
            blockDraft.remove(row)
        }
    }

    function addTextBlock(format, text, anchor = activeBlockId) {
        const id = nextRowId++
        blockDraft.insert(insertionRow(anchor), {rowId: id, entryKind: "text", sourceSlot: -1,
                           addedId: nextAddedId++, figureIndex: -1,
                           blockText: text, blockType: format})
        activateBlock(id)
        if (addBlockMenu.visible)
            addBlockMenu.newBlockId = id
        else
            focusTextBlock(id)
    }

    function focusTextBlock(id) {
        Qt.callLater(() => {
            const field = blockItems.itemAt(findBlockRow("rowId", id))
            if (field) {
                revealBlock(field)
                field.forceActiveFocus()
                field.cursorPosition = field.length
            }
        })
    }

    function figureBounds(figure) {
        if (!figure || figure.removed)
            return null
        if (figure.crop)
            return figure.cropPage === pdfPage ? figure.crop : null
        return figure.originalPage === pdfPage ? figure.original : null
    }

    function selectFigureAt(point) {
        const index = figureFrames.findIndex(box => {
            return box && point[0] >= box[0] && point[0] <= box[2] &&
                          point[1] >= box[1] && point[1] <= box[3]
        })
        if (index >= 0)
            selectFigure(index)
    }

    function selectFigure(index) {
        const row = findBlockRow("figureIndex", index)
        if (row < 0)
            return
        const id = blockDraft.get(row).rowId
        activateBlock(id, index)
        Qt.callLater(() => revealBlock(blockItems.itemAt(findBlockRow("rowId", id))))
    }

    function changeFigure(change, index = selectedFigureIndex) {
        const figures = draftFigures.slice()
        figures[index] = Object.assign({}, figures[index], change)
        draftFigures = figures
    }

    function changeCrop(crop) {
        if (inserting) {
            pendingCrop = crop
        } else if (selectedFigure) {
            changeFigure({crop: crop, cropPage: crop ? pdfPage : 0})
        }
    }

    function insertFigure() {
        draftFigures = [...draftFigures, {added: true, crop: pendingCrop,
                                         cropPage: pdfPage}]
        const index = draftFigures.length - 1
        insertFigureRow(index, insertionRow(insertionAnchorId))
        refreshFigureNumbers()
        inserting = false
        pendingCrop = null
        selectFigure(index)
    }

    function insertFigureRow(index, row = blockDraft.count) {
        blockDraft.insert(row, {rowId: nextRowId++, entryKind: "figure", sourceSlot: -1,
                          addedId: -1, figureIndex: index, blockText: "", blockType: ""})
    }

    function removeFigure(index, row) {
        if (selectedFigureIndex === index)
            selectedFigureIndex = -1
        else if (draftFigures[index].added && selectedFigureIndex > index)
            --selectedFigureIndex

        if (draftFigures[index].added) {
            blockDraft.remove(row)
            draftFigures = draftFigures.filter((_, position) => position !== index)
            for (let position = 0; position < blockDraft.count; ++position) {
                const figure = blockDraft.get(position).figureIndex
                if (figure > index)
                    blockDraft.setProperty(position, "figureIndex", figure - 1)
            }
        } else {
            changeFigure({removed: true}, index)
        }
        refreshFigureNumbers()
    }

    function restoreFigure() {
        const index = removedFigureIndex
        changeFigure({removed: false}, index)
        selectFigure(index)
    }

    function imageClip(box) {
        if (!box || !pageData.previewWidth || !pageData.previewHeight)
            return Qt.rect(0, 0, 0, 0)
        const x = Math.floor(box[0] * pageData.previewWidth)
        const y = Math.floor(box[1] * pageData.previewHeight)
        return Qt.rect(x, y, Math.ceil(box[2] * pageData.previewWidth) - x,
                      Math.ceil(box[3] * pageData.previewHeight) - y)
    }

    function startTextSelection(format, field = null) {
        insertionAnchorId = activeBlockId
        recognitionFormat = format
        recognitionTarget = field
        recognitionStart = recognitionTarget?.selectionStart || 0
        recognitionEnd = recognitionTarget?.selectionEnd || 0
        selectingText = true
        recognitionBox = null
        if (narrow)
            preview.forceActiveFocus()
    }

    function resetTextSelection() {
        selectingText = false
        recognizingText = false
        recognitionBox = null
        recognitionFormat = ""
        recognitionTarget = null
    }

    function applyRecognizedText(text) {
        if (recognitionTarget) {
            const field = recognitionTarget
            field.text = field.text.slice(0, recognitionStart) + text + field.text.slice(recognitionEnd)
            field.forceActiveFocus()
            field.select(recognitionStart, recognitionStart + text.length)
        } else {
            addTextBlock(recognitionFormat, text, insertionAnchorId)
        }
        resetTextSelection()
    }

    onPageDataChanged: loadPage()
    onDraftFiguresChanged: refreshFigureNumbers()
    onOpened: {
        pageField.forceActiveFocus()
    }
    onClosed: {
        contentsDialog.close()
        readerDialog.close()
    }

    anchors.centerIn: parent
    width: parent ? parent.width - (parent.width < 670 ? 12 : 32) : 0
    height: parent ? parent.height - (parent.height < 500 ? 12 : 32) : 0
    padding: narrow ? 9 : 15
    modal: true
    focus: true
    closePolicy: Popup.NoAutoClose
    visible: controller.reviewing
    z: 1
    Material.theme: Material.Dark
    Material.accent: accent

    Connections {
        target: editor.controller
        function onReviewTextReady(text) { editor.applyRecognizedText(text) }
        function onReviewPreviewReady(html) {
            readerDocument.text = html
            readerView.contentY = 0
            readerDialog.open()
        }
        function onReviewErrorChanged() {
            if (editor.controller.reviewError) {
                editor.contentsTarget = null
                pageField.text = String(editor.pdfPage)
                if (editor.recognizingText)
                    editor.resetTextSelection()
            }
        }
    }

    background: Rectangle {
        color: editor.surface
        border.color: editor.borderColor
        radius: editor.radius
    }

    Dialog {
        id: contentsDialog
        objectName: "reviewContentsDialog"
        parent: editor.contentItem
        anchors.centerIn: parent
        width: Math.min(540, Math.max(0, parent.width - 16))
        height: Math.min(480, Math.max(0, parent.height - 16))
        title: qsTr("Contents")
        modal: true

        contentItem: ListView {
            id: contentsList
            focus: true
            clip: true
            model: editor.contents
            ScrollBar.vertical: ScrollBar { id: contentsBar }

            delegate: ItemDelegate {
                id: topic
                required property int index
                required property var modelData
                objectName: "reviewContentsEntry" + index
                width: Math.max(0, contentsList.width - contentsBar.width)
                leftPadding: 10 + Math.min(modelData.depth, 6) * 14
                text: modelData.title
                enabled: modelData.page > 0
                Accessible.name: modelData.pageLabel ? qsTr("%1, page %2").arg(text).arg(modelData.pageLabel) : text
                contentItem: RowLayout {
                    spacing: 10
                    Label {
                        Layout.fillWidth: true
                        Layout.minimumWidth: 0
                        text: topic.text
                        textFormat: Text.PlainText
                        wrapMode: Text.Wrap
                        color: topic.enabled ? editor.foreground : editor.secondary
                        font: topic.font
                    }
                    Label {
                        objectName: "reviewContentsPage" + topic.index
                        Layout.alignment: Qt.AlignTop
                        Layout.maximumWidth: 100
                        horizontalAlignment: Text.AlignRight
                        text: topic.modelData.pageLabel
                        visible: text.length > 0
                        textFormat: Text.PlainText
                        elide: Text.ElideRight
                        color: editor.secondary
                        font: topic.font
                    }
                }
                onClicked: editor.openTopic(modelData)
            }

            Label {
                anchors.centerIn: parent
                visible: contentsList.count === 0
                text: qsTr("This book has no contents.")
                color: editor.secondary
            }
        }

        footer: DialogButtonBox {
            Button {
                text: qsTr("Close")
                DialogButtonBox.buttonRole: DialogButtonBox.RejectRole
            }
        }
        onRejected: close()
    }

    Dialog {
        id: readerDialog
        objectName: "reviewReaderDialog"
        parent: editor.contentItem
        anchors.centerIn: parent
        width: Math.min(760, Math.max(0, parent.width - 16))
        height: Math.min(820, Math.max(0, parent.height - 16))
        title: qsTr("EPUB preview")
        modal: true

        contentItem: Rectangle {
            color: "#fcfaf6"
            Flickable {
                id: readerView
                anchors.fill: parent
                anchors.margins: 12
                contentWidth: width
                contentHeight: readerDocument.y + readerDocument.height + 16
                boundsBehavior: Flickable.StopAtBounds
                clip: true
                ScrollBar.vertical: ScrollBar {}

                TextEdit {
                    id: readerDocument
                    objectName: "reviewReaderDocument"
                    x: 12
                    y: 12
                    width: Math.max(0, readerView.width - 34)
                    height: contentHeight
                    wrapMode: TextEdit.Wrap
                    textFormat: TextEdit.RichText
                    font.pixelSize: 17
                    color: "#222222"
                    readOnly: true
                    selectByMouse: true
                }
            }
        }
        footer: DialogButtonBox {
            Button {
                text: qsTr("Close")
                DialogButtonBox.buttonRole: DialogButtonBox.RejectRole
            }
        }
    }

    component TextFormatMenu: Menu {
        id: formatMenu
        property string activeFormat: ""
        signal formatChosen(string format)

        Instantiator {
            model: editor.formatChoices
            delegate: MenuItem {
                required property var modelData
                required property int index
                objectName: formatMenu.objectName + "_" + modelData.type
                text: modelData.label
                checkable: !!formatMenu.activeFormat
                checked: formatMenu.activeFormat === modelData.type
                onTriggered: formatMenu.formatChosen(modelData.type)
            }
            onObjectAdded: (index, item) => formatMenu.insertItem(index, item)
            onObjectRemoved: (index, item) => formatMenu.removeItem(item)
        }
    }

    Menu {
        id: blockMenu
        objectName: "reviewBlockMenu"
        parent: editor.contentItem
        property var field: null
        readonly property bool hasSelection: !!field?.selectedText

        TextFormatMenu {
            objectName: "reviewBlockFormatMenu"
            title: qsTr("Block format")
            activeFormat: blockMenu.field?.blockFormat || ""
            enabled: !!activeFormat
            onFormatChosen: format => editor.setTextFormat(blockMenu.field, format)
        }
        MenuItem {
            objectName: "reviewRemoveTextBlock"
            text: qsTr("Delete block")
            enabled: !!blockMenu.field
            onTriggered: {
                editor.removeBlock(blockMenu.field.blockIndex)
                blockMenu.field = null
            }
        }
        MenuItem {
            objectName: "reviewReplaceWithOcr"
            text: qsTr("Replace selection with OCR")
            visible: blockMenu.hasSelection
            height: visible ? implicitHeight : 0
            enabled: preview.status === Image.Ready
            onTriggered: editor.startTextSelection(blockMenu.field.blockFormat || "p", blockMenu.field)
        }
    }

    Menu {
        id: addBlockMenu
        objectName: "reviewAddBlockMenu"
        parent: editor.contentItem
        property int newBlockId: -1

        onClosed: {
            if (newBlockId >= 0) {
                editor.focusTextBlock(newBlockId)
                newBlockId = -1
            }
        }

        TextFormatMenu {
            objectName: "reviewAddBlockType"
            title: qsTr("Add element")
            onFormatChosen: format => editor.addTextBlock(format, "")
        }
    }

    TextFormatMenu {
        id: recognizeBlockMenu
        objectName: "reviewOcrBlockType"
        parent: addBlockButton
        onFormatChosen: format => editor.startTextSelection(format)
    }

    component ReviewTextField: TextArea {
        id: field
        required property int rowId
        required property int blockIndex
        required property string blockFormat
        readonly property bool blockSelected: editor.selectedBlockIds.includes(rowId)
        Layout.fillWidth: true
        Layout.preferredHeight: Math.max(38, Math.ceil(contentHeight) + topPadding + bottomPadding)
        Layout.minimumHeight: Layout.preferredHeight
        topPadding: 10
        bottomPadding: 10
        leftPadding: 31
        rightPadding: 10
        topInset: 0
        bottomInset: 0
        leftInset: 0
        rightInset: 0
        clip: true
        color: editor.foreground
        font.family: blockFormat === "pre" ? "monospace" : editor.font.family
        font.bold: /^h[1-6]$/.test(blockFormat)
        font.italic: blockFormat === "caption"
        Binding {
            target: field
            property: "horizontalAlignment"
            value: Text.AlignHCenter
            when: field.blockFormat === "caption"
        }
        textFormat: TextEdit.PlainText
        wrapMode: TextEdit.Wrap
        verticalAlignment: TextEdit.AlignTop
        selectByMouse: true
        persistentSelection: true
        background: Rectangle {
            id: fieldFrame
            color: field.blockSelected ? Qt.tint("#15171a", Qt.alpha(editor.accent, 0.17)) : "#15171a"
            border.width: field.blockSelected ? 2 : 1
            border.color: field.blockSelected || editor.activeBlockId === field.rowId ||
                          field.activeFocus || editor.blockDropIndex === field.blockIndex
                          ? editor.accent : editor.borderColor
            radius: editor.radius
            Rectangle {
                anchors.fill: parent
                anchors.margins: 3
                visible: field.blockFormat === "definition"
                color: "transparent"
                border.color: fieldFrame.border.color
                radius: Math.max(0, editor.radius - 3)
            }
        }
        TapHandler {
            acceptedModifiers: Qt.NoModifier
            enabled: !editor.inserting && !editor.selectingText
            onTapped: editor.activateBlock(field.rowId)
        }
        MouseArea {
            anchors.fill: parent
            acceptedButtons: Qt.RightButton
            onClicked: mouse => {
                blockMenu.field = field
                blockMenu.popup(mapToItem(editor.contentItem, mouse.x, mouse.y))
            }
        }
    }

    component BlockSelectionArea: MouseArea {
        required property int rowId
        anchors.fill: parent
        z: 1
        enabled: !editor.inserting && !editor.selectingText
        onPressed: mouse => {
            if (mouse.modifiers & Qt.ControlModifier)
                editor.toggleBlock(rowId)
            else if (mouse.modifiers & Qt.ShiftModifier)
                editor.selectBlockRange(rowId)
            else
                mouse.accepted = false
        }
    }

    component ReorderHandle: MouseArea {
        id: handle
        required property Item targetArea
        required property var viewport
        required property string description
        property point origin
        property point pointer
        property bool dragging: false
        signal dragged(point position)
        signal dropped()
        signal aborted()

        width: 26
        height: 28
        hoverEnabled: true
        preventStealing: true
        cursorShape: pressed ? Qt.ClosedHandCursor : Qt.OpenHandCursor
        Accessible.name: description
        ToolTip.visible: containsMouse && !pressed
        ToolTip.text: description

        function reportPosition() {
            dragged(viewport.mapToItem(targetArea, pointer.x, pointer.y))
        }

        onPressed: mouse => {
            origin = mapToItem(viewport, mouse.x, mouse.y)
            pointer = origin
        }
        onPositionChanged: mouse => {
            if (!pressed)
                return
            pointer = mapToItem(viewport, mouse.x, mouse.y)
            if (Math.hypot(pointer.x - origin.x, pointer.y - origin.y) >= 5)
                dragging = true
            if (dragging)
                reportPosition()
        }
        onReleased: mouse => {
            if (dragging) {
                pointer = mapToItem(viewport, mouse.x, mouse.y)
                reportPosition()
                dropped()
            }
            dragging = false
        }
        onCanceled: {
            dragging = false
            aborted()
        }

        Timer {
            interval: 30
            repeat: true
            running: handle.dragging
            onTriggered: {
                const view = handle.viewport
                const direction = handle.pointer.y < 24 ? -1 : handle.pointer.y > view.height - 24 ? 1 : 0
                if (direction) {
                    const top = view.originY
                    view.contentY = Math.max(top, Math.min(top + Math.max(0, view.contentHeight - view.height),
                                                          view.contentY + direction * 13))
                    handle.reportPosition()
                }
            }
        }

        Label {
            anchors.centerIn: parent
            text: "⠿"
            color: handle.containsMouse || handle.pressed ? editor.accent : editor.secondary
            font.pixelSize: 17
        }
    }

    component BlockDragHandle: ReorderHandle {
        required property int rowIndex
        visible: editor.visibleBlockCount > 1
        targetArea: blockColumn
        viewport: blockScroll
        onDragged: position => editor.blockDropIndex = editor.nearestDrop(position)
        onDropped: {
            const target = editor.blockDropIndex
            editor.blockDropIndex = -1
            editor.moveBlock(rowIndex, target)
        }
        onAborted: editor.blockDropIndex = -1
    }

    component CropHandles: Repeater {
        id: handles
        required property Item canvas
        required property var bounds
        signal activated()
        signal resized(var bounds)

        model: 4
        delegate: MouseArea {
            id: corner
            required property int index
            readonly property bool rightEdge: index % 2 === 1
            readonly property bool bottomEdge: index >= 2
            readonly property point cropPoint: handles.bounds
                ? Qt.point(handles.bounds[rightEdge ? 2 : 0], handles.bounds[bottomEdge ? 3 : 1])
                : Qt.point(0, 0)
            property point grabOffset
            objectName: handles.parent.objectName + "Corner" + index
            width: 20
            height: 20
            x: (rightEdge ? handles.parent.width : 0) - width / 2
            y: (bottomEdge ? handles.parent.height : 0) - height / 2
            cursorShape: rightEdge === bottomEdge ? Qt.SizeFDiagCursor : Qt.SizeBDiagCursor
            preventStealing: true

            Rectangle {
                anchors.centerIn: parent
                width: 10
                height: 10
                radius: 2
                color: editor.accent
                border.color: "#111316"
            }

            onPressed: mouse => {
                grabOffset = Qt.point(mouse.x - width / 2, mouse.y - height / 2)
                handles.activated()
            }
            onPressedChanged: {
                if (pressed)
                    handles.canvas.activeCropCorner = corner
                else if (handles.canvas.activeCropCorner === corner)
                    handles.canvas.activeCropCorner = null
            }
            onPositionChanged: mouse => {
                if (!pressed)
                    return
                const canvas = handles.canvas
                const position = mapToItem(canvas, mouse.x - grabOffset.x, mouse.y - grabOffset.y)
                const point = canvas.point(position.x, position.y)
                const bounds = handles.bounds.slice()
                const gapX = Math.min(0.1, 3 / canvas.width)
                const gapY = Math.min(0.1, 3 / canvas.height)
                if (rightEdge)
                    bounds[2] = Math.min(1, Math.max(bounds[0] + gapX, point[0]))
                else
                    bounds[0] = Math.max(0, Math.min(bounds[2] - gapX, point[0]))
                if (bottomEdge)
                    bounds[3] = Math.min(1, Math.max(bounds[1] + gapY, point[1]))
                else
                    bounds[1] = Math.max(0, Math.min(bounds[3] - gapY, point[1]))
                handles.resized(bounds)
            }
        }
    }

    component NavigationArrow: ToolButton {
        font.pixelSize: 22
        Layout.preferredHeight: 34
        Layout.preferredWidth: editor.narrow ? 28 : 38
        Layout.minimumWidth: Layout.preferredWidth
        padding: 0
        ToolTip.visible: hovered
        ToolTip.text: Accessible.name
    }

    contentItem: ColumnLayout {
        spacing: editor.narrow ? 5 : 9

        RowLayout {
            Layout.fillWidth: true
            spacing: 12

            Label {
                text: qsTr("Manual editor")
                color: editor.foreground
                font.pixelSize: editor.narrow ? 16 : 20
                font.weight: Font.DemiBold
            }
            Button {
                objectName: "reviewOpenReader"
                text: qsTr("EPUB preview")
                flat: true
                enabled: !editor.busy && !editor.inserting
                onClicked: editor.controller.previewReview(editor.pageEdits(),
                                                            Math.max(120, Math.floor(readerDocument.width)))
            }
            Label {
                Layout.fillWidth: true
                text: String(editor.pageData.source || "").split("/").pop()
                color: editor.secondary
                textFormat: Text.PlainText
                elide: Text.ElideMiddle
                horizontalAlignment: Text.AlignRight
            }
            BusyIndicator {
                running: editor.busy
                visible: running
                Layout.preferredWidth: 30
                Layout.preferredHeight: 30
            }
        }

        RowLayout {
            visible: editor.bySection
            Layout.fillWidth: true
            spacing: 5
            Label { text: qsTr("EPUB section"); color: editor.secondary }
            ComboBox {
                id: sectionChoice
                objectName: "reviewEpubSection"
                Layout.fillWidth: true
                Layout.minimumWidth: 0
                Layout.preferredHeight: 35
                model: editor.sectionTitles
                enabled: !editor.busy
                onActivated: editor.openSection(currentIndex + 1)
            }
        }

        GridLayout {
            columns: editor.narrow ? 1 : 2
            columnSpacing: 12
            rowSpacing: 5
            Layout.fillWidth: true
            Layout.fillHeight: true

            Rectangle {
                Layout.fillWidth: true
                Layout.fillHeight: !editor.narrow
                Layout.preferredWidth: editor.narrow ? -1 : 420
                Layout.preferredHeight: editor.narrow
                                        ? editor.availableHeight * (editor.inserting || editor.selectingText ? 0.43 : 0.35)
                                        : -1
                Layout.minimumWidth: 0
                Layout.minimumHeight: 0
                color: "#111316"
                border.color: editor.borderColor
                radius: editor.radius
                clip: true

                Image {
                    id: preview
                    objectName: "reviewPdfPreview"
                    anchors.fill: parent
                    anchors.margins: editor.narrow ? 7 : 12
                    asynchronous: true
                    fillMode: Image.PreserveAspectFit
                    source: editor.pageData.preview || ""
                    Accessible.name: qsTr("Original PDF page")

                    Item {
                        id: pageCanvas
                        property MouseArea activeCropCorner: null
                        x: (preview.width - preview.paintedWidth) / 2
                        y: (preview.height - preview.paintedHeight) / 2
                        width: preview.paintedWidth
                        height: preview.paintedHeight
                        visible: preview.status === Image.Ready
                        enabled: !editor.busy

                        function point(x, y) {
                            return [Math.max(0, Math.min(1, x / width)), Math.max(0, Math.min(1, y / height))]
                        }

                        MouseArea {
                            id: drawCrop
                            objectName: "reviewDrawCrop"
                            anchors.fill: parent
                            visible: !editor.recognizingText
                            cursorShape: editor.inserting || editor.selectingText || !!editor.selectedFigure
                                         ? Qt.CrossCursor : Qt.ArrowCursor
                            preventStealing: true
                            property var origin: null

                            function areaAt(x, y) {
                                if (!origin)
                                    return null
                                const point = pageCanvas.point(x, y)
                                if (Math.abs(origin[0] - point[0]) * width < 3 ||
                                        Math.abs(origin[1] - point[1]) * height < 3)
                                    return null
                                return [Math.min(origin[0], point[0]), Math.min(origin[1], point[1]),
                                        Math.max(origin[0], point[0]), Math.max(origin[1], point[1])]
                            }

                            onPressed: function (mouse) { origin = pageCanvas.point(mouse.x, mouse.y) }
                            onPositionChanged: function (mouse) {
                                if (!pressed)
                                    return
                                const bounds = areaAt(mouse.x, mouse.y)
                                if (editor.selectingText)
                                    editor.recognitionBox = bounds
                                else if (bounds)
                                    editor.changeCrop(bounds)
                            }
                            onReleased: function (mouse) {
                                const bounds = areaAt(mouse.x, mouse.y)
                                origin = null
                                if (!editor.selectingText) {
                                    if (!bounds && !editor.inserting)
                                        editor.selectFigureAt(pageCanvas.point(mouse.x, mouse.y))
                                    return
                                }
                                editor.recognitionBox = bounds
                                if (!bounds)
                                    return
                                editor.recognizingText = true
                                editor.selectingText = false
                                editor.controller.recognizeReviewArea(bounds, ocrLanguage.currentValue,
                                                                      editor.recognitionFormat)
                            }
                            onCanceled: {
                                origin = null
                                if (editor.selectingText)
                                    editor.recognitionBox = null
                            }
                        }

                        Repeater {
                            model: editor.figureFrames.length
                            Rectangle {
                                id: frame
                                required property int index
                                readonly property var bounds: editor.figureFrames[index]
                                readonly property bool editable: !editor.inserting && !editor.selectingText &&
                                                                 !editor.recognizingText
                                objectName: "reviewPdfIllustrationFrame" + index
                                visible: !!bounds && !editor.selectingText && !editor.recognizingText
                                x: bounds ? bounds[0] * pageCanvas.width : 0
                                y: bounds ? bounds[1] * pageCanvas.height : 0
                                width: bounds ? (bounds[2] - bounds[0]) * pageCanvas.width : 0
                                height: bounds ? (bounds[3] - bounds[1]) * pageCanvas.height : 0
                                color: "transparent"
                                border.color: editor.accent
                                border.width: 2

                                Rectangle {
                                    width: marker.implicitWidth + 12
                                    height: marker.implicitHeight + 4
                                    x: Math.min(7, pageCanvas.width - frame.x - width)
                                    y: frame.y >= height + 3 ? -height - 3 : 3
                                    radius: 3
                                    color: editor.accent
                                    Label {
                                        id: marker
                                        objectName: "reviewPdfIllustrationNumber" + frame.index
                                        anchors.centerIn: parent
                                        text: qsTr("#%1").arg(editor.figureNumbers[frame.index] || 0)
                                        color: "#16191c"
                                        font.pixelSize: 12
                                        font.bold: true
                                    }
                                    MouseArea {
                                        anchors.fill: parent
                                        enabled: frame.editable
                                        cursorShape: Qt.PointingHandCursor
                                        onClicked: editor.selectFigure(frame.index)
                                    }
                                }

                                CropHandles {
                                    model: frame.editable && frame.visible ? 4 : 0
                                    canvas: pageCanvas
                                    bounds: frame.bounds
                                    onActivated: editor.selectFigure(frame.index)
                                    onResized: bounds => editor.changeFigure({crop: bounds, cropPage: editor.pdfPage},
                                                                               frame.index)
                                }
                            }
                        }

                        Item {
                            id: crop
                            readonly property var bounds: editor.inserting ? editor.pendingCrop : editor.recognitionBox
                            objectName: "reviewPendingCrop"
                            visible: !!bounds
                            x: bounds ? bounds[0] * pageCanvas.width : 0
                            y: bounds ? bounds[1] * pageCanvas.height : 0
                            width: bounds ? (bounds[2] - bounds[0]) * pageCanvas.width : 0
                            height: bounds ? (bounds[3] - bounds[1]) * pageCanvas.height : 0

                            Rectangle { x: -crop.x; y: -crop.y; width: pageCanvas.width; height: crop.y; color: "#660b1018" }
                            Rectangle { x: -crop.x; y: crop.height; width: pageCanvas.width; height: pageCanvas.height - crop.y - crop.height; color: "#660b1018" }
                            Rectangle { x: -crop.x; width: crop.x; height: crop.height; color: "#660b1018" }
                            Rectangle { x: crop.width; width: pageCanvas.width - crop.x - crop.width; height: crop.height; color: "#660b1018" }
                            Rectangle { anchors.fill: parent; color: "transparent"; border.width: 2; border.color: editor.accent }

                            CropHandles {
                                model: editor.inserting && crop.visible ? 4 : 0
                                canvas: pageCanvas
                                bounds: crop.bounds
                                onResized: bounds => editor.pendingCrop = bounds
                            }
                        }
                    }

                    Rectangle {
                        id: magnifier
                        objectName: "reviewCropMagnifier"
                        readonly property real zoom: 3
                        readonly property real gap: 18
                        readonly property point samplePoint: pageCanvas.activeCropCorner?.cropPoint ?? Qt.point(0, 0)
                        readonly property real pointX: pageCanvas.x + samplePoint.x * pageCanvas.width
                        readonly property real pointY: pageCanvas.y + samplePoint.y * pageCanvas.height
                        width: Math.min(156, preview.width)
                        height: Math.min(124, preview.height)
                        x: Math.max(0, Math.min(preview.width - width, pointX + gap + width <= preview.width
                                                   ? pointX + gap : pointX - gap - width))
                        y: Math.max(0, Math.min(preview.height - height, pointY >= gap + height
                                                    ? pointY - gap - height : pointY + gap))
                        visible: pageCanvas.visible && pageCanvas.enabled && !!pageCanvas.activeCropCorner?.pressed
                        enabled: false
                        color: editor.accent

                        Rectangle {
                            anchors.fill: parent
                            anchors.margins: 2
                            color: "#111316"
                            clip: true

                            Image {
                                objectName: "reviewCropMagnifierImage"
                                source: preview.source
                                asynchronous: true
                                width: pageCanvas.width * magnifier.zoom
                                height: pageCanvas.height * magnifier.zoom
                                x: parent.width / 2 - magnifier.samplePoint.x * width
                                y: parent.height / 2 - magnifier.samplePoint.y * height
                            }

                            Rectangle {
                                anchors.centerIn: parent
                                width: parent.width
                                height: 3
                                color: "#b0111316"
                                Rectangle {
                                    anchors.centerIn: parent
                                    width: parent.width
                                    height: 1
                                    color: editor.accent
                                }
                            }
                            Rectangle {
                                anchors.centerIn: parent
                                width: 3
                                height: parent.height
                                color: "#b0111316"
                                Rectangle {
                                    anchors.centerIn: parent
                                    width: 1
                                    height: parent.height
                                    color: editor.accent
                                }
                            }
                        }
                    }
                }

                Label {
                    anchors.centerIn: parent
                    visible: preview.status === Image.Error || !!editor.pageData.previewError
                    color: editor.danger
                    text: qsTr("PDF preview unavailable")
                    ToolTip.visible: previewHover.hovered && !!editor.pageData.previewError
                    ToolTip.text: editor.pageData.previewError || ""
                    HoverHandler { id: previewHover }
                }
            }

            ColumnLayout {
                Layout.fillWidth: true
                Layout.fillHeight: true
                Layout.preferredWidth: 320
                Layout.minimumWidth: 0
                Layout.minimumHeight: 0
                spacing: 5
                enabled: !editor.busy

                Flow {
                    Layout.fillWidth: true
                    Layout.preferredHeight: childrenRect.height
                    visible: !editor.inserting && !editor.selectingText && !editor.recognizingText &&
                             (!!editor.selectedFigure || editor.removedFigureIndex >= 0)
                    spacing: 4

                    Button {
                        objectName: "reviewRemoveIllustration"
                        visible: !!editor.selectedFigure
                        text: qsTr("Remove")
                        Accessible.name: qsTr("Remove illustration")
                        flat: true
                        onClicked: editor.removeBlock(editor.findBlockRow("figureIndex", editor.selectedFigureIndex))
                    }
                    Button {
                        objectName: "reviewResetCrop"
                        visible: !!editor.selectedFigure?.crop && !editor.selectedFigure.added
                        text: qsTr("Reset crop")
                        flat: true
                        onClicked: editor.changeCrop(null)
                    }
                    Button {
                        objectName: "reviewRestoreIllustration"
                        visible: editor.removedFigureIndex >= 0
                        text: qsTr("Restore")
                        Accessible.name: qsTr("Restore illustration")
                        flat: true
                        onClicked: editor.restoreFigure()
                    }
                    Button {
                        visible: editor.bySection && !!editor.selectedFigure?.cropPage &&
                                 editor.selectedFigure.cropPage !== editor.pdfPage
                        text: qsTr("Go to PDF page %1").arg(editor.selectedFigure?.cropPage || 0)
                        flat: true
                        onClicked: editor.openPdfPage(editor.selectedFigure.cropPage)
                    }
                }

                Flickable {
                    id: blockScroll
                    objectName: "reviewBlockScroll"
                    Layout.fillWidth: true
                    Layout.fillHeight: true
                    Layout.minimumHeight: 0
                    clip: true
                    contentWidth: width
                    contentHeight: Math.max(height, blockColumn.implicitHeight + 44)
                    boundsBehavior: Flickable.StopAtBounds
                    ScrollBar.vertical: ScrollBar {
                        id: blockBar
                        objectName: "reviewBlockScrollBar"
                        policy: blockScroll.contentHeight > blockScroll.height
                                ? ScrollBar.AlwaysOn : ScrollBar.AlwaysOff
                    }

                    MouseArea {
                        width: blockColumn.width
                        height: blockScroll.contentHeight
                        acceptedButtons: Qt.LeftButton | Qt.RightButton
                        enabled: !editor.inserting && !editor.selectingText
                        onClicked: mouse => {
                            if (mouse.button === Qt.RightButton)
                                addBlockMenu.popup(mapToItem(editor.contentItem, mouse.x, mouse.y))
                            else {
                                editor.activateBlock(-1)
                                blockSelectionKeys.forceActiveFocus()
                            }
                        }
                    }

                    Item {
                        id: blockSelectionKeys
                        Keys.onDeletePressed: {
                            if (editor.selectedBlockIds.length && !editor.inserting && !editor.selectingText)
                                editor.removeSelectedBlocks()
                        }
                    }

                    ColumnLayout {
                        id: blockColumn
                        width: Math.max(0, blockScroll.width - blockBar.width)
                        spacing: 6

                        Repeater {
                            id: blockItems
                            model: blockDraft

                            delegate: DelegateChooser {
                                role: "entryKind"

                                DelegateChoice {
                                    roleValue: "text"
                                    ReviewTextField {
                                        id: block
                                        required property int index
                                        required property int sourceSlot
                                        required property int addedId
                                        required property string blockText
                                        required property string blockType
                                        blockIndex: index
                                        blockFormat: blockType
                                        objectName: sourceSlot >= 0 ? "reviewTextBlock" + sourceSlot
                                                                   : "reviewAddedText" + addedId
                                        text: blockText
                                        Accessible.name: qsTr("Text block %1").arg(index + 1)
                                        onTextChanged: {
                                            if (!editor.loadingPage && text !== blockText)
                                                blockDraft.setProperty(index, "blockText", text)
                                        }
                                        BlockDragHandle {
                                            rowIndex: block.index
                                            objectName: block.objectName + "Drag"
                                            anchors.left: parent.left
                                            anchors.top: parent.top
                                            anchors.topMargin: 5
                                            description: qsTr("Drag to move the text block")
                                        }
                                        BlockSelectionArea { rowId: block.rowId }
                                    }
                                }

                                DelegateChoice {
                                    roleValue: "figure"
                                    Button {
                                        id: picture
                                        required property int index
                                        required property int rowId
                                        required property int figureIndex
                                        readonly property bool blockSelected: editor.selectedBlockIds.includes(rowId)
                                        readonly property var figure: editor.draftFigures[figureIndex] || ({})
                                        readonly property int number: editor.figureNumbers[figureIndex] || 0
                                        readonly property string label: figure.label
                                            ? qsTr("Illustration %1 · %2").arg(number).arg(figure.label)
                                            : qsTr("Illustration %1").arg(number)
                                        objectName: "reviewIllustration" + figureIndex
                                        visible: !!editor.draftFigures[figureIndex] && !figure.removed
                                        enabled: !editor.inserting && !editor.selectingText
                                        Layout.fillWidth: true
                                        Layout.preferredHeight: 118
                                        padding: 8
                                        leftPadding: 32
                                        topInset: 0
                                        bottomInset: 0
                                        Accessible.name: label
                                        ToolTip.visible: hovered && !!figure.label
                                        ToolTip.text: label
                                        onClicked: editor.activateBlock(rowId, figureIndex)

                                        background: Rectangle {
                                            color: picture.blockSelected ? Qt.tint("#15171a", Qt.alpha(editor.accent, 0.17)) :
                                                   picture.hovered ? "#25292f" : "#15171a"
                                            radius: editor.radius
                                            border.width: picture.blockSelected ? 2 : 1
                                            border.color: picture.blockSelected || editor.activeBlockId === picture.rowId ||
                                                          editor.blockDropIndex === picture.index || picture.visualFocus
                                                          ? editor.accent : editor.borderColor
                                        }

                                        contentItem: ColumnLayout {
                                            spacing: 4
                                            Label {
                                                Layout.fillWidth: true
                                                text: qsTr("#%1").arg(picture.number) +
                                                      (picture.figure.label ? " · " + picture.figure.label : "")
                                                color: editor.foreground
                                                textFormat: Text.PlainText
                                                elide: Text.ElideRight
                                            }
                                            Image {
                                                objectName: "reviewIllustrationPreview" + picture.figureIndex
                                                readonly property var figure: picture.figure
                                                readonly property var liveBox: preview.status !== Image.Ready ? null :
                                                    figure.cropPage === editor.pdfPage ? figure.crop :
                                                    !figure.thumbnail && figure.originalPage === editor.pdfPage ? figure.original : null
                                                Layout.fillWidth: true
                                                Layout.fillHeight: true
                                                fillMode: Image.PreserveAspectFit
                                                horizontalAlignment: Image.AlignLeft
                                                source: !picture.visible ? "" :
                                                        liveBox ? preview.source : figure.cropThumbnail || figure.thumbnail || ""
                                                sourceClipRect: editor.imageClip(liveBox)
                                                sourceSize: liveBox ? Qt.size(-1, -1) : Qt.size(380, 240)
                                                asynchronous: true
                                                cache: !liveBox
                                            }
                                        }

                                        BlockDragHandle {
                                            rowIndex: picture.index
                                            objectName: picture.objectName + "Drag"
                                            anchors.left: parent.left
                                            anchors.top: parent.top
                                            anchors.topMargin: 5
                                            description: qsTr("Drag to move the illustration")
                                        }
                                        BlockSelectionArea { rowId: picture.rowId }
                                    }
                                }
                            }
                        }
                    }
                }

                Label {
                    Layout.fillWidth: true
                    visible: editor.selectingText || editor.recognizingText || editor.inserting
                    color: editor.secondary
                    wrapMode: Text.Wrap
                    text: editor.inserting ? qsTr("Drag the corners or draw a new rectangle on the PDF page.") :
                          editor.recognizingText ? qsTr("Recognizing text…") :
                          editor.recognitionTarget ? qsTr("Draw a rectangle on the PDF to replace the selected text.")
                                                   : qsTr("Draw a rectangle on the PDF to add a text block.")
                }

                Flow {
                    Layout.fillWidth: true
                    Layout.preferredHeight: childrenRect.height
                    spacing: 4
                    visible: !editor.inserting && !editor.selectingText && !editor.recognizingText
                    enabled: preview.status === Image.Ready

                    Repeater {
                        model: ["p", "h1", "h2", "ol", "ul"].map(type =>
                            editor.formatChoices.find(format => format.type === type))

                        Button {
                            required property var modelData
                            objectName: "reviewQuickAdd_" + modelData.type
                            text: modelData.shortLabel || modelData.label
                            height: 32
                            padding: 0
                            leftPadding: 8
                            rightPadding: 8
                            topInset: 2
                            bottomInset: 2
                            Accessible.name: modelData.label
                            ToolTip.visible: hovered && !!modelData.shortLabel
                            ToolTip.text: modelData.label
                            onClicked: editor.startTextSelection(modelData.type)
                        }
                    }
                }

                RowLayout {
                    Layout.fillWidth: true
                    spacing: 5

                    Button {
                        id: addBlockButton
                        objectName: "reviewAddTextBlock"
                        text: editor.selectingText ? qsTr("Cancel") : qsTr("Add block")
                        enabled: preview.status === Image.Ready
                        visible: !editor.inserting
                        onClicked: {
                            if (editor.selectingText)
                                editor.resetTextSelection()
                            else
                                recognizeBlockMenu.popup(Qt.point(0, -recognizeBlockMenu.height))
                        }
                    }
                    Button {
                        objectName: "reviewAddIllustration"
                        text: qsTr("Add illustration")
                        enabled: preview.status === Image.Ready
                        visible: !editor.inserting && !editor.selectingText
                        onClicked: {
                            editor.insertionAnchorId = editor.activeBlockId
                            editor.inserting = true
                        }
                    }
                    ComboBox {
                        id: ocrLanguage
                        visible: editor.selectingText
                        Layout.minimumWidth: 0
                        Accessible.name: qsTr("Recognition language")
                        textRole: "label"
                        valueRole: "code"
                        model: [{label: qsTr("Automatic language"), code: ""},
                                {label: qsTr("Russian"), code: "ru"},
                                {label: qsTr("English"), code: "en"}]
                    }
                    Button {
                        text: qsTr("Cancel")
                        visible: editor.inserting
                        flat: true
                        onClicked: {
                            editor.inserting = false
                            editor.pendingCrop = null
                        }
                    }
                    Button {
                        objectName: "reviewInsertIllustration"
                        text: qsTr("Insert selection")
                        visible: editor.inserting
                        highlighted: true
                        enabled: !!editor.pendingCrop
                        onClicked: editor.insertFigure()
                    }
                    Item { Layout.fillWidth: true }
                }
            }
        }

        Label {
            id: reviewProblem
            Layout.fillWidth: true
            visible: !!editor.controller.reviewError
            text: editor.controller.reviewError
            textFormat: Text.PlainText
            color: editor.danger
            elide: Text.ElideRight
            Accessible.role: Accessible.AlertMessage
            HoverHandler { id: problemHover }
            ToolTip.visible: problemHover.hovered
            ToolTip.text: reviewProblem.text
        }

        RowLayout {
            Layout.fillWidth: true
            spacing: editor.narrow ? 3 : 6

            Label {
                text: editor.narrow ? "PDF" : qsTr("PDF page")
                color: editor.secondary
            }
            NavigationArrow {
                objectName: "reviewPreviousPage"
                text: "‹"
                enabled: !editor.busy && editor.pdfPage > 1
                Accessible.name: qsTr("Previous page")
                onClicked: editor.openPdfPage(editor.pdfPage - 1)
            }
            TextField {
                id: pageField
                objectName: "reviewPageNumber"
                Layout.preferredWidth: editor.narrow ? 44 : 62
                Layout.preferredHeight: 34
                enabled: !editor.busy
                topPadding: 2
                bottomPadding: 2
                horizontalAlignment: Text.AlignHCenter
                selectByMouse: true
                inputMethodHints: Qt.ImhDigitsOnly
                validator: IntValidator { bottom: 1; top: Math.max(1, editor.pdfPages) }
                Accessible.name: qsTr("Go to PDF page")
                onAccepted: editor.openPdfPage(Number(text))
            }
            Label {
                text: qsTr("of %1").arg(editor.pdfPages)
                color: editor.secondary
            }
            NavigationArrow {
                objectName: "reviewNextPage"
                text: "›"
                enabled: !editor.busy && editor.pdfPage < editor.pdfPages
                Accessible.name: qsTr("Next page")
                onClicked: editor.openPdfPage(editor.pdfPage + 1)
            }
            Item { Layout.fillWidth: true }
            Label {
                text: editor.narrow ? qsTr("Figures") :
                      editor.bySection ? qsTr("Sections with illustrations") : qsTr("Pages with illustrations")
                color: editor.secondary
            }
            NavigationArrow {
                objectName: "reviewPreviousIllustrated"
                text: "‹"
                enabled: !editor.busy && editor.previousIllustrated > 0
                Accessible.name: editor.bySection ? qsTr("Previous section with illustrations")
                                                 : qsTr("Previous page with illustrations")
                onClicked: editor.openSection(editor.previousIllustrated)
            }
            NavigationArrow {
                objectName: "reviewNextIllustrated"
                text: "›"
                enabled: !editor.busy && editor.nextIllustrated > 0
                Accessible.name: editor.bySection ? qsTr("Next section with illustrations")
                                                 : qsTr("Next page with illustrations")
                onClicked: editor.openSection(editor.nextIllustrated)
            }
        }

        RowLayout {
            Layout.fillWidth: true

            Button {
                objectName: "reviewSkipBook"
                text: editor.pageData.existing ? qsTr("Close editor") : qsTr("Skip book")
                flat: true
                enabled: !editor.busy
                onClicked: editor.controller.skipReview()
            }
            Button {
                objectName: "reviewOpenContents"
                text: qsTr("Contents")
                flat: true
                enabled: !editor.busy
                onClicked: contentsDialog.open()
            }
            Item { Layout.fillWidth: true }
            Button {
                objectName: "reviewSaveEpub"
                text: qsTr("Save EPUB")
                highlighted: true
                enabled: !editor.busy && !editor.inserting
                onClicked: editor.controller.saveReview(editor.pageEdits())
            }
        }
    }
}
