import QtQuick
import QtQuick.Controls as QQC
import Quickshell
import qs.Commons
import qs.Commons as Commons
import qs.Ui

import "Options.js" as Options

// Log tab: live progress of the running job, the itemised changes filtered by
// kind, and rsync's own messages. The two models belong to the widget with the
// run, which fills them while output streams in.

Item {
  id: logPage

  required property var panel
  // the widget whose run this is about, perhaps the one on another monitor
  readonly property var run: panel.view
  readonly property var itemModel: run.changedItems
  readonly property var logModel: run.messages
  // rsync counts the bytes it copies, so a run that finds most files in place
  // ends far below 100
  readonly property int percent: !run.running && run.lastStatus === "ok" ? 100 : run.shownPercent
  anchors.fill: parent
  property string kindFilter: ""

  Column {
    id: logHead
    width: parent.width
    spacing: Style.spacing.lg

    Text {
      textFormat: Text.PlainText
      visible: !run.current
      width: parent.width
      wrapMode: Text.WordWrap
      text: "Nothing has run yet in this session. Start a dry run from the Job tab to preview what would change."
      color: panel.dim
      font.family: panel.ff
      font.pixelSize: Style.font.body
    }

    Item {
      visible: !!run.current
      width: parent.width
      implicitHeight: Math.max(logTitle.implicitHeight, stopButton.height)
      Column {
        id: logTitle
        width: parent.width - stopButton.width - Style.spacing.lg
        spacing: Style.spacing.xxs
        Text {
          textFormat: Text.PlainText
          width: parent.width
          elide: Text.ElideMiddle
          text: run.current ? panel.historyTitle(run.current) : ""
          color: panel.fg
          font.family: panel.ff
          font.pixelSize: Style.font.body
          font.bold: true
        }
        Text {
          textFormat: Text.PlainText
          width: parent.width
          elide: Text.ElideRight
          text: {
            if (run.running) {
              var head = run.current.dry ? "Dry run · nothing is changed" : "Running"
              return head + " · " + run.runDetail("rate")
            }
            if (!run.lastStatus) return ""
            var parts = [(run.lastStatus === "ok" ? panel.icons.check + "  " : "") + Options.resultText(run.lastStatus, run.lastExit, run.current.dry)]
            if (run.lastStatus === "stopped" && run.stuckAfterStop) parts.push("rsync is still waiting for the drive")
            if (run.lastStatus === "ok" || run.lastStatus === "partial")
              parts.push(run.itemTotal === 1 ? "1 change" : run.itemTotal + " changes")
            if (run.runEnd) parts.push(panel.duration(run.runEnd - run.current.start))
            return parts.join(" · ")
          }
          color: run.lastStatus === "failed" ? Commons.Color.urgent : run.lastStatus === "ok" ? panel.fg : panel.dim
          font.bold: run.lastStatus === "ok"
          font.family: panel.ff
          font.pixelSize: Style.font.caption
        }
      }
      Button {
        id: stopButton
        anchors.right: parent.right
        anchors.verticalCenter: parent.verticalCenter
        text: run.running ? "Stop" : "Back to job"
        iconText: run.running ? panel.icons.stop : ""
        bordered: true
        foreground: run.running ? Commons.Color.urgent : panel.fg
        fontFamily: panel.ff
        onClicked: run.running ? run.stopRun() : (panel.tab = "job")
      }
    }

    // progress bar
    Item {
      visible: !!run.current
      width: parent.width
      height: Style.space(8)
      Rectangle {
        anchors.fill: parent
        radius: height / 2
        color: Style.selectedFillFor(panel.fg, Commons.Color.accent)
      }
      Rectangle {
        height: parent.height
        radius: height / 2
        width: parent.width * logPage.percent / 100
        color: run.lastStatus === "failed" ? Commons.Color.urgent : panel.fg
        Behavior on width { NumberAnimation { duration: 200 } }
      }
    }

    Text {
      visible: !!run.current && (run.progress !== null || run.stats.files !== undefined)
      width: parent.width
      wrapMode: Text.WordWrap
      textFormat: Text.PlainText
      text: {
        var parts = []
        // A dry run copies nothing: no rate, and what rsync calls transferred
        // is what there would be to copy.
        var dry = run.current && run.current.dry
        if (run.progress && (run.running || !dry)) parts.push(logPage.percent + "%")
        if (run.progress && !dry) parts.push(run.progress.bytes + " bytes")
        if (run.progress && run.progress.total > 0) parts.push((run.progress.total - run.progress.toCheck) + " / " + run.progress.total + " files checked")
        if (run.scan && run.scan.rate) parts.push(run.scan.rate + " files/s")
        if (run.stats.files !== undefined) parts.push(run.stats.files + " files in source")
        if (run.stats.transferredSize) parts.push(run.stats.transferredSize + (dry ? " bytes to copy" : " bytes transferred"))
        if (run.stats.rate && !dry) parts.push(run.stats.rate + " bytes/s")
        if (run.notDeleted) parts.push(run.notDeleted + (run.notDeleted === 1 ? " folder" : " folders") + " not removed")
        return parts.join(" · ")
      }
      color: panel.dim
      font.family: panel.ff
      font.pixelSize: Style.font.caption
    }

    ButtonGroup {
      visible: !!run.current
      focusable: false
      foreground: panel.fg
      fontFamily: panel.ff
      fontSize: Style.font.caption
      value: logPage.kindFilter
      options: [
        { value: "", label: "All " + run.itemTotal },
        { value: "new", label: "New " + (run.counts["new"] || 0) },
        { value: "update", label: "Updated " + (run.counts.update || 0) },
        { value: "delete", label: "Deleted " + (run.counts["delete"] || 0) },
        { value: "attr", label: "Attributes " + (run.counts.attr || 0) },
        { value: "messages", label: "Messages " + logModel.count }
      ]
      onChanged: function(v) { logPage.kindFilter = v }
    }

    Text {
      readonly property int total: logPage.kindFilter === "" ? run.itemTotal : (run.counts[logPage.kindFilter] || 0)
      readonly property int shown: logPage.kindFilter === "" ? itemModel.count : Math.min(total, run.itemsPerKind)
      visible: !!run.current && logPage.kindFilter !== "messages" && total > shown
      width: parent.width
      wrapMode: Text.WordWrap
      textFormat: Text.PlainText
      text: "Showing " + shown + " of " + total + (logPage.kindFilter === "" ? " (up to " + run.itemsPerKind + " per kind)" : "")
      color: panel.dim
      font.family: panel.ff
      font.pixelSize: Style.font.caption
    }
  }

  ListView {
    id: itemList
    anchors.top: logHead.bottom
    anchors.topMargin: Style.spacing.lg
    anchors.left: parent.left
    anchors.right: parent.right
    anchors.bottom: parent.bottom
    clip: true
    visible: !!run.current
    boundsBehavior: Flickable.StopAtBounds
    model: logPage.kindFilter === "messages" ? logModel : itemModel
    QQC.ScrollBar.vertical: QQC.ScrollBar {}
    onCountChanged: if (run.running && logPage.kindFilter === "messages") positionViewAtEnd()

    delegate: Item {
      required property var model
      width: itemList.width - Style.spacing.xl
      readonly property bool shown: logPage.kindFilter === "messages" || logPage.kindFilter === "" || model.kind === logPage.kindFilter
      height: shown ? lineText.implicitHeight + Style.spacing.xxs : 0
      visible: shown
      Text {
        id: lineText
        width: parent.width
        textFormat: Text.PlainText
        wrapMode: logPage.kindFilter === "messages" ? Text.WrapAnywhere : Text.NoWrap
        elide: logPage.kindFilter === "messages" ? Text.ElideNone : Text.ElideMiddle
        text: logPage.kindFilter === "messages" ? model.text
          : (model.kind === "new" ? "+ " : model.kind === "delete" ? "− " : model.kind === "update" ? "~ " : "  ") + model.path
        color: logPage.kindFilter === "messages" ? (model.error ? Commons.Color.urgent : panel.fg)
          : model.kind === "delete" ? Commons.Color.urgent : model.kind === "attr" ? panel.dim : panel.fg
        font.family: "monospace"
        font.pixelSize: Style.font.caption
      }
    }

    Text {
      textFormat: Text.PlainText
      anchors.centerIn: parent
      visible: itemList.count === 0 && !run.running && run.lastStatus !== ""
      text: logPage.kindFilter === "messages" ? "No messages"
        : run.lastStatus === "ok" ? "No changes: source and destination are in sync" : "No changes were made"
      color: panel.dim
      font.family: panel.ff
      font.pixelSize: Style.font.body
    }
  }
}
