// The map: tracks, landing areas and the moving marker. It stays useful without internet: when no
// background tiles arrive, a latitude and longitude grid takes their place.

/* global L */
import {h, s} from './dom.js'

const TILES = 'https://tile.openstreetmap.org/{z}/{x}/{y}.png'
const STEPS = [0.01, 0.02, 0.05, 0.1, 0.2, 0.5, 1, 2, 5, 10, 20, 45]
const TOOLS = {background: 'Map background', offline: 'No map background (offline). The grid shows latitude and longitude.'}

let map,
  layers,
  grid,
  note,
  banner,
  cursor,
  picking = null,
  bounds = null

export function createMap(box) {
  map = L.map(box, {zoomSnap: 0.25, zoomControl: false, worldCopyJump: true}).setView([35, -106], 7)
  L.control.zoom({position: 'topright', zoomInTitle: 'Zoom in', zoomOutTitle: 'Zoom out'}).addTo(map)
  L.control.scale({position: 'bottomleft', maxWidth: 120}).addTo(map)
  map.attributionControl.setPrefix(false)
  grid = L.layerGroup()
  layers = L.layerGroup().addTo(map)
  for (const [name, z] of [
    ['areas', 410],
    ['tracks', 420],
    ['points', 430],
    ['cursor', 640],
  ])
    map.createPane(name).style.zIndex = z

  const fit = L.control({position: 'topright'})
  fit.onAdd = () => {
    const button = h('button', {type: 'button', class: 'map-button', onclick: () => fitView(), title: 'Show everything'}, 'Fit')
    L.DomEvent.disableClickPropagation(button)
    return button
  }
  fit.addTo(map)
  note = h('p', {class: 'map-note', hidden: true}, TOOLS.offline)
  banner = h('p', {class: 'map-banner', role: 'status', hidden: true})
  box.append(note, banner)
  box.after(key())

  L.tileLayer(TILES, {
    maxZoom: 17,
    className: 'background',
    attribution: '\u00a9 <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors',
  })
    .on('tileload', () => offline(false))
    .on('tileerror', () => offline(true))
    .addTo(map)
  map.on('moveend', () => {
    drawGrid()
    placeLabels()
  })
  map.on('click', (e) => {
    if (picking) finishPick(e.latlng)
  })
  document.addEventListener('keydown', (e) => {
    if (e.key === 'Escape' && picking) finishPick(null)
  })
  new ResizeObserver(() => map.invalidateSize()).observe(box)
}

let loaded = false

function offline(failed) {
  if (!failed) loaded = true
  else if (loaded) return // some tiles are there; a missing one is no reason for the grid
  note.hidden = !failed
  if (failed) grid.addTo(map)
  else grid.remove()
  drawGrid()
}

function drawGrid() {
  grid.clearLayers()
  if (!map.hasLayer(grid)) return
  const view = map.getBounds(),
    size = map.getSize()
  const step =
    STEPS.find(
      (d) => (d / (view.getEast() - view.getWest())) * size.x > 80 && (d / (view.getNorth() - view.getSouth())) * size.y > 55,
    ) || 90
  const digits = step < 0.1 ? 2 : step < 1 ? 1 : 0
  const line = (points) =>
    L.polyline(points, {className: 'graticule', weight: 1, interactive: false, pane: 'tilePane'}).addTo(grid)
  const label = (at, text, kind) =>
    L.marker(at, {
      interactive: false,
      keyboard: false,
      pane: 'overlayPane',
      icon: L.divIcon({className: `graticule-label ${kind}`, html: h('span', {}, text), iconSize: null}),
    }).addTo(grid)
  const edge = map.containerPointToLatLng([4, size.y - 34]),
    top = map.containerPointToLatLng([4, 2])
  for (let lat = Math.ceil(view.getSouth() / step) * step; lat < view.getNorth(); lat += step) {
    line([
      [lat, view.getWest()],
      [lat, view.getEast()],
    ])
    if (lat > edge.lat) label([lat, edge.lng], `${lat.toFixed(digits)}\u00b0`, 'lat')
  }
  for (let lon = Math.ceil(view.getWest() / step) * step; lon < view.getEast(); lon += step) {
    line([
      [view.getSouth(), lon],
      [view.getNorth(), lon],
    ])
    if (map.latLngToContainerPoint([top.lat, lon]).x < size.x - 65) label([top.lat, lon], `${lon.toFixed(digits)}\u00b0`, 'lon')
  }
}

function key() {
  const live = (shape, text) => {
    const box = item(shape, text)
    box.className = 'live-key'
    return box
  }
  const item = (shape, text) => h('span', {}, s('svg', {width: 16, height: 12, 'aria-hidden': true}, shape), text)
  return h(
    'p',
    {class: 'map-key'},
    item(s('circle', {cx: 8, cy: 6, r: 4, class: 'key-launch'}), 'launch'),
    item(s('circle', {cx: 8, cy: 6, r: 4.5, class: 'key-landing'}), 'predicted landing'),
    item(s('circle', {cx: 8, cy: 6, r: 4.5, class: 'key-now'}), 'balloon at the time in the charts'),
    item(s('circle', {cx: 8, cy: 6, r: 2, class: 'key-member'}), 'simulated landings'),
    item(
      s('g', {class: 'key-area'}, s('ellipse', {cx: 8, cy: 6, rx: 7.5, ry: 5.5}), s('ellipse', {cx: 8, cy: 6, rx: 4, ry: 3})),
      'where 50 % and 90 % of them land',
    ),
    live(s('path', {d: 'M0 6H16', class: 'key-flown'}), 'flown'),
    live(s('path', {d: 'M0 6H16', class: 'key-next'}), 'predicted now'),
    live(s('path', {d: 'M0 6H16', class: 'key-plan'}), 'forecast alone'),
    live(s('circle', {cx: 8, cy: 6, r: 2.5, class: 'key-trail'}), 'earlier predicted landings'),
  )
}

function fitView() {
  map.invalidateSize()
  if (bounds?.isValid()) map.fitBounds(bounds, {padding: [36, 36], maxZoom: 13, animate: false})
}

// --------------------------------------------------------------- content

let labels = [],
  marks = []

function clear() {
  layers.clearLayers()
  labels = []
  marks = []
  bounds = L.latLngBounds([])
  cursor = null
}

function dot(at, color, className, radius) {
  if (className !== 'member') marks.push(at)
  return L.circleMarker(at, {radius, color, className, pane: 'points', interactive: false})
}

function name(at, text, strong) {
  const box = h('span', {}, text)
  const marker = L.marker(at, {
    interactive: false,
    keyboard: false,
    icon: L.divIcon({className: `map-name${strong ? ' strong' : ''}`, html: box, iconSize: null}),
  })
  marker.text = box
  labels.push({at, text, strong, marker})
}

// Names are dropped where they would cover one another; the selected balloon's name always stays.
function placeLabels() {
  const taken = marks.map((at) => {
    const p = map.latLngToContainerPoint(at)
    return {x: p.x - 6, y: p.y, wide: 12}
  })
  const free = (box) => !taken.some((t) => box.x < t.x + t.wide && t.x < box.x + box.wide && Math.abs(box.y - t.y) < 17)
  for (const {at, text, strong, marker} of [...labels].sort((a, b) => b.strong - a.strong)) {
    const p = map.latLngToContainerPoint(at),
      wide = text.length * 6.6 + 12
    const spots = [
      [10, 0],
      [-wide - 10, 0],
      [-wide / 2, -20],
      [-wide / 2, 20],
    ].map(([dx, dy]) => ({dx, dy, x: p.x + dx, y: p.y + dy, wide}))
    const spot = spots.find(free) || (strong ? spots[2] : null)
    if (!spot) {
      marker.remove()
      continue
    }
    taken.push(spot)
    marker.addTo(layers)
    marker.text.style.transform = `translate(${spot.dx}px, ${spot.dy - 9}px)`
  }
}

// Before a run: where the balloons start and what the forecast covers.
export function showPlan(balloons, colorOf, area, refit = true) {
  clear()
  if (area)
    L.rectangle(
      [
        [area.lat[0], area.lon[0]],
        [area.lat[1], area.lon[1]],
      ],
      {className: 'coverage', weight: 1, fill: false, interactive: false, pane: 'areas'},
    ).addTo(layers)
  balloons.forEach((b, i) => {
    dot([b.lat, b.lon], colorOf(i), 'launch', 6).addTo(layers)
    name([b.lat, b.lon], b.name, true)
    bounds.extend(L.latLng(b.lat, b.lon).toBounds(120_000))
  })
  if (refit) fitView()
  placeLabels()
}

// flights: {label, color, selected, site, track: [[lat, lon]], landing, area, choose}; measured: a real track.
// A balloon in the air also has `flown` and `now`, and may have `plan` and `trail` (earlier predicted landings).
export function showFlights(flights, {measured, refit = true, onpoint} = {}) {
  clear()
  for (const f of [...flights].sort((a, b) => a.selected - b.selected)) {
    const line = L.polyline(f.track, {
      color: f.color,
      weight: f.selected ? 3 : 2,
      className: `track${f.selected ? ' selected' : ''}${f.flown ? ' next' : ''}`,
      pane: 'tracks',
    }).addTo(layers)
    if (f.selected && f.plan) L.polyline(f.plan, {weight: 1.5, className: 'track plan', interactive: false, pane: 'tracks'}).addTo(layers)
    if (f.flown) L.polyline(f.flown, {color: f.color, weight: f.selected ? 3.5 : 2, className: 'track selected', pane: 'tracks'}).addTo(layers)
    if (f.selected) for (const at of f.trail || []) L.circleMarker(at, {radius: 2.5, className: 'trail', pane: 'points', interactive: false}).addTo(layers)
    if (f.selected && onpoint) line.on('mousemove click', (e) => onpoint(nearest(f.track, e.latlng)))
    else if (f.choose) line.on('click', f.choose)
    for (const share of f.selected ? ['90', '50'] : ['90']) {
      const outline = f.area?.ellipses[share]
      if (!outline) continue
      L.polygon(outline, {
        color: f.color,
        weight: f.selected ? 1.5 : 1,
        fillColor: f.color,
        fill: f.selected,
        fillOpacity: 0.12,
        smoothFactor: 0.5,
        className: f.selected ? 'area selected' : 'area',
        interactive: false,
        pane: 'areas',
      }).addTo(layers)
      bounds.extend(outline)
    }
    if (f.selected) for (const at of f.area?.points || []) dot(at, f.color, 'member', 2).addTo(layers)
    dot(f.site, f.color, 'launch', 6).addTo(layers)
    if (f.landing) dot(f.landing, f.color, 'landing', f.selected ? 7 : 5).addTo(layers)
    if (f.now) dot(f.now, f.color, 'balloon', f.selected ? 8 : 6).addTo(layers)
    name(f.now || f.landing || f.track.at(-1), f.label, f.selected)
    bounds.extend(f.track)
    bounds.extend(f.flown || [])
  }
  if (measured) {
    L.polyline(measured.track, {weight: 2.5, className: 'track measured', pane: 'tracks'}).addTo(layers)
    dot(measured.track.at(-1), 'var(--ink)', 'landing', 6).addTo(layers)
    name(measured.track.at(-1), measured.label, true)
    bounds.extend(measured.track)
  }
  if (refit) fitView()
  placeLabels()
}

function nearest(track, {lat, lng}) {
  const squeeze = Math.cos((lat * Math.PI) / 180)
  let best = 0,
    least = Infinity
  track.forEach(([y, x], i) => {
    const d = (y - lat) ** 2 + ((x - lng) * squeeze) ** 2
    if (d < least) [best, least] = [i, d]
  })
  return best
}

export function moveCursor(at) {
  if (!at) {
    cursor?.remove()
    cursor = null
    return
  }
  if (cursor) cursor.setLatLng(at)
  else cursor = L.circleMarker(at, {radius: 7, className: 'time-cursor', interactive: false, pane: 'cursor'}).addTo(layers)
}

// --------------------------------------------------------------- picking a launch site

// Resolves to [lat, lon], or null when the user presses Escape.
export function pickSite(who) {
  if (picking) finishPick(null)
  banner.textContent = `Click the launch site of ${who}. Press Escape to cancel.`
  banner.hidden = false
  map.getContainer().classList.add('picking')
  return new Promise((resolve) => {
    picking = resolve
  })
}

function finishPick(latlng) {
  const resolve = picking
  picking = null
  banner.hidden = true
  map.getContainer().classList.remove('picking')
  resolve(latlng && [Number(latlng.lat.toFixed(5)), Number(latlng.wrap().lng.toFixed(5))])
}
