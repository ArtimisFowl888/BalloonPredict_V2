// What the user has set up. The mission has the same structure as a mission file; keys that start
// with "_" are for this page only and are left out of what the server gets.

export const PER_BALLOON = ['payload_mass', 'diameter', 'envelope_mass', 'helium_lift', 'tow_altitude', 'tow_speed']
const COLORS = 6 // balloons beyond this many share a neutral colour and rely on their names
const LAUNCH_KEYS = ['name', 'launch', 'lat', 'lon', 'elevation']
const STORE = 'shab-dashboard'

export const state = {
  setup: null, // parameters, presets and default uncertainties, from the server
  forecasts: [],
  mission: null,
  balloon: 0, // the balloon being edited
  mode: 'plan', // plan, outlook, sweep, flight or live
  options: {days: 5, sweepName: 'payload_mass', sweepValues: '0.5, 0.7, 0.9, 1.1'},
  view: {clock: 'utc', theme: 'auto'},
}

const hub = new EventTarget()
export const on = (name, listener) => hub.addEventListener(name, (e) => listener(e.detail))
export const emit = (name, detail) => hub.dispatchEvent(new CustomEvent(name, {detail}))

export function changed() {
  save()
  emit('changed')
}

export function save() {
  const {mission, mode, options, view, balloon} = state
  try {
    localStorage.setItem(STORE, JSON.stringify({mission, mode, options, view, balloon}))
  } catch {
    /* private window: nothing is kept */
  }
}

export function restore() {
  let kept
  try {
    kept = JSON.parse(localStorage.getItem(STORE))
  } catch {
    return false
  }
  if (!kept) return false
  Object.assign(state.view, kept.view)
  Object.assign(state.options, kept.options)
  if (['plan', 'outlook', 'sweep', 'flight', 'live'].includes(kept.mode)) state.mode = kept.mode
  if (!kept.mission?.balloon?.length) return false
  try {
    adopt(kept.mission)
  } catch {
    return false
  }
  state.balloon = Math.min(kept.balloon || 0, state.mission.balloon.length - 1)
  return true
}

export const spec = (name) => state.setup.parameters.find((p) => p.name === name)
export const starting = (name) => state.setup.presets[state.mission.preset]?.[name] ?? spec(name).default
export const shared = (name) => state.mission.parameters[name] ?? starting(name)
export const valueOf = (balloon, name) => balloon[name] ?? shared(name)
export const ownValues = (balloon) =>
  Object.keys(balloon).filter((k) => !k.startsWith('_') && !LAUNCH_KEYS.includes(k) && !PER_BALLOON.includes(k))

export function launchMethod(balloon) {
  if (valueOf(balloon, 'tow_altitude') > 0) return 'tow'
  return valueOf(balloon, 'helium_lift') > 0 ? 'helium' : 'ground'
}

// Use a mission from a file, from storage or from the example. Values that differ between balloons in
// practice (mass, size, launch method) are moved from the shared table to each balloon, so the form
// has one place for each.
export function adopt(raw) {
  const known = new Set(state.setup.parameters.map((p) => p.name))
  const only = (table) => Object.fromEntries(Object.entries(table || {}).filter(([k]) => known.has(k)))
  const mission = {
    preset: raw.preset in state.setup.presets ? raw.preset : 'shab',
    forecast: {file: raw.forecast?.file || ''},
    simulation: {hours: 18, step_s: 5, output_s: 60, ...raw.simulation},
    parameters: only(raw.parameters),
    monte_carlo: {members: 200, seed: 1, ...raw.monte_carlo, spread: {...state.setup.spread, ...only(raw.monte_carlo?.spread)}},
    balloon: raw.balloon.map((b) => ({...b})),
  }
  state.mission = mission
  for (const b of mission.balloon) {
    for (const key of Object.keys(b)) if (!known.has(key) && !LAUNCH_KEYS.includes(key) && key !== '_slot' && key !== '_call') delete b[key]
    for (const key of PER_BALLOON) b[key] = valueOf(b, key)
    b._slot ??= freeSlot()
  }
  for (const key of PER_BALLOON) delete mission.parameters[key]
  state.balloon = 0
}

// A balloon keeps its colour when others are added or removed.
function freeSlot() {
  const used = state.mission.balloon.map((b) => b._slot)
  let slot = 0
  while (used.includes(slot)) slot++
  return slot
}

export const colorOf = (slot) => (slot < COLORS ? `var(--balloon-${slot + 1})` : 'var(--balloon-more)')

function freeName(stem) {
  const names = state.mission.balloon.map((b) => b.name)
  const root = stem.replace(/ \d+$/, '')
  let n = 2
  while (names.includes(`${root} ${n}`)) n++
  return `${root} ${n}`
}

export function addBalloon(from) {
  state.mission.balloon.push({...from, name: freeName(from.name), _slot: freeSlot(), _call: ''})
  state.balloon = state.mission.balloon.length - 1
  changed()
}

export function removeBalloon(index) {
  state.mission.balloon.splice(index, 1)
  state.balloon = Math.max(0, Math.min(state.balloon, state.mission.balloon.length - 1))
  changed()
}

export function serverMission() {
  return JSON.parse(JSON.stringify(state.mission, (key, value) => (key.startsWith('_') ? undefined : value)))
}

export const forecastNow = () => state.forecasts.find((f) => f.file === state.mission.forecast.file && !f.error)

export function firstMission() {
  const tomorrow = new Date(Date.now() + 86_400_000).toISOString().slice(0, 10)
  return {balloon: [{name: 'Balloon 1', launch: `${tomorrow}T14:00:00Z`, lat: 34.6427, lon: -106.8328, elevation: 1500}]}
}
