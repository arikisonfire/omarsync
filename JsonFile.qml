import QtQuick
import Quickshell
import Quickshell.Io

// A JSON file with things the user has saved. If it can't be read or makes no
// sense, it is not taken for an empty one: it is read once more, then it gets
// another name, and nothing is written until that is done.
Item {
  id: root

  required property string path
  // take(data): use what the file holds, false if that is not possible
  // give(): what to write
  required property var take
  required property var give
  property bool ready: false           // read, new or set aside: may be written
  signal problem(string message)

  property bool _wanted: false         // save() was called before that
  property bool _again: false          // the second try to read it

  function save() {
    if (ready) file.setText(JSON.stringify(give(), null, 1) + "\n")
    else _wanted = true
  }

  function _unusable() {
    if (_again) { aside.running = true; return }
    _again = true
    retry.start()
  }
  Timer { id: retry; interval: 1000; onTriggered: file.reload() }

  function _settle() {
    ready = true
    if (_wanted) { _wanted = false; save() }
  }

  // FileView replaces the file by a new one with the default mode (0644). Paths
  // and host names are private; until then the 0700 folder protects them.
  function _tighten() { Quickshell.execDetached(["chmod", "600", "--", root.path]) }

  FileView {
    id: file
    path: root.path
    atomicWrites: true
    printErrors: false
    onLoaded: {
      var fine = false
      try { fine = text().trim() === "" || root.take(JSON.parse(text())) !== false }
      catch (e) { console.warn("omaRSYNC: " + root.path + ": " + e) }
      if (!fine) return root._unusable()
      root._tighten()
      root._settle()
    }
    onLoadFailed: function(error) {
      if (error === FileViewError.FileNotFound) root._settle()
      else root._unusable()
    }
    onSaved: root._tighten()
    onSaveFailed: root.problem("Could not write " + root.path + ". The last changes are not saved.")
  }

  Process {
    id: aside
    // it is gone already if the widget on another monitor was faster
    command: ["sh", "-c", '[ -e "$1" ] || exit 0; to=$1.unreadable-$(date +%Y-%m-%d_%H%M%S); '
      + 'mv -n -- "$1" "$to" && [ ! -e "$1" ] && printf %s "$to"', "aside", root.path]
    stdout: StdioCollector { id: asideOut; waitForEnd: true }
    onExited: function(code) {
      if (code !== 0) return root.problem("Could not read " + root.path + ", and could not set it aside either. Nothing is saved until that is fixed.")
      if (asideOut.text) root.problem("Could not read " + root.path + ". It was kept as " + asideOut.text + ", and omaRSYNC started with an empty one.")
      root._settle()
    }
  }
}
