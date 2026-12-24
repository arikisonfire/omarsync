.pragma library

// The bar builds this widget once per monitor. The variables of this file exist
// only once for all of them, so this is where they find each other: they keep
// the same profiles and history, run one job at a time and all show it.
var panels = []

function tell() {
  panels.forEach(function(p) {
    p.peers = panels.filter(function(q) { return q !== p })
    p.first = p === panels[0]
  })
}

function join(panel) { panels = panels.concat([panel]); tell() }
function leave(panel) { panels = panels.filter(function(p) { return p !== panel }); tell() }
