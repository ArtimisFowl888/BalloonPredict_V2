// Compare with a flight: read a real track and temperature log, put the model next to them, tune the model.

import {call} from './api.js'
import {choice, copy, field, fill, h, number} from './dom.js'
import {away, duration, epoch, localZone, place, plain, stamp, unitText, words, zoneName} from './format.js'
import {TEMPERATURES, inKm, temperatureSeries} from './results.js'
import {PER_BALLOON, changed, colorOf, emit, serverMission, spec, state} from './state.js'

const SENSORS = ['T_internal', 'T_surface', 'T_skin_hot', 'T_skin_cool', 'T_air']
const SENSOR_NAMES = {
  T_internal: 'Internal air',
  T_surface: 'Surface, average',
  T_skin_hot: 'Surface, sunlit spot',
  T_skin_cool: 'Surface, shaded side',
  T_air: 'Outside air',
}
const POSITION = {time: 'Time', lat: 'Latitude', lon: 'Longitude', alt: 'Altitude (m)'}
const TUNABLE = [
  'absorptivity',
  'convection_free',
  'drag_ascent',
  'volume_factor',
  'emissivity',
  'convection_forced',
  'convection_inside',
  'drag_descent',
  'payload_mass',
  'envelope_mass',
  'ground_temperature',
  'ground_albedo',
  'cloud_fraction',
]

const empty = () => ({file: null, info: null, columns: {}, add_hours: 0})
const logs = {track: empty(), sensors: empty()}
let along = true // show temperatures along the real track, or of the free flight
let tuned = null
const wanted = new Set(TUNABLE.slice(0, 4))
let prior = 0.3

export const hasTrack = () => Boolean(logs.track.file)
export const flightFiles = () =>
  JSON.stringify(
    [logs.track, logs.sensors].map((l) => [l.file?.name, l.file?.size, l.file?.lastModified, l.columns, l.add_hours]),
  )

// ----------------------------------------------------------------- choosing files and columns

export function renderFlightPanel(panel) {
  const {balloon: list} = state.mission
  const redraw = () => renderFlightPanel(panel)
  fill(
    panel,
    h('h2', {}, 'Compare with a flight'),
    h(
      'small',
      {class: 'hint'},
      'Shows what the model predicts for a balloon that has flown. Set its launch below, or take it from the track.',
    ),
    filePicker('track', 'Track (CSV with time and position, for example from aprs.fi)', redraw),
    state.setup.example && !logs.track.file
      ? h('div', {class: 'buttons'}, h('button', {type: 'button', onclick: () => exampleTrack(redraw)}, 'Use the example track'))
      : null,
    logs.track.file ? [columnChoice('track', {...POSITION, ...SENSOR_NAMES}, redraw), takeoffNote(redraw)] : null,
    filePicker('sensors', 'Temperature log, if it is a separate file (CSV)', redraw),
    logs.sensors.file ? columnChoice('sensors', {time: 'Time', ...SENSOR_NAMES}, redraw) : null,
    list.length > 1
      ? choice({
          label: 'Which balloon was it',
          value: flownBalloon().name,
          wide: true,
          options: list.map((b) => [b.name, b.name]),
          change: (name) => {
            state.options.flown = name
            redraw()
            changed()
          },
        })
      : null,
  )
}

const flownBalloon = () =>
  state.mission.balloon.find((b) => b.name === state.options.flown) || state.mission.balloon[state.balloon]

function filePicker(kind, label, redraw) {
  const log = logs[kind]
  return h(
    'div',
    {class: 'field wide'},
    h('span', {class: 'label'}, label),
    h(
      'div',
      {class: 'buttons'},
      h(
        'label',
        {class: 'button'},
        log.file ? 'Change file' : 'Choose file',
        h('input', {
          type: 'file',
          accept: '.csv,.txt,text/csv',
          class: 'offscreen',
          onchange: (e) => {
            if (e.target.files[0]) take(kind, e.target.files[0], redraw)
          },
        }),
      ),
      log.file ? h('span', {class: 'file'}, log.file.name) : null,
      log.file
        ? h(
            'button',
            {
              type: 'button',
              class: 'link',
              onclick: () => {
                logs[kind] = empty()
                redraw()
                changed()
              },
            },
            'Remove',
          )
        : null,
    ),
  )
}

async function exampleTrack(redraw) {
  try {
    const blob = await call('api/example/track.csv', {blob: true})
    await take('track', new File([blob], 'example track.csv'), redraw)
  } catch (problem) {
    emit('message', problem.message)
  }
}

async function take(kind, file, redraw) {
  logs[kind] = {...empty(), file}
  await inspect(kind)
  redraw()
  changed()
}

const optionsOf = ({columns, add_hours}) => JSON.stringify({columns, add_hours})

async function inspect(kind) {
  const log = logs[kind],
    form = new FormData()
  form.append('file', log.file)
  form.append('options', optionsOf(log))
  try {
    log.info = await call('api/flight/inspect', {form})
    emit('message', '')
  } catch (problem) {
    logs[kind] = empty()
    emit('message', `${log.file.name}: ${problem.message}`)
  }
}

function columnChoice(kind, roles, redraw) {
  const log = logs[kind],
    {columns, found, example, rows} = log.info
  const used = (role) => log.columns[role] || found[role] || ''
  const needed = kind === 'track' ? Object.keys(POSITION) : ['time']
  const missing = needed.filter((r) => !used(r)),
    sensors = SENSORS.filter(used)
  const options = columns.map((c) => [c, example[c] ? `${c} (${example[c].trim().slice(0, 20)})` : c])
  const list = (names) => names.map((r) => roles[r].toLowerCase()).join('; ')
  let summary = kind === 'track' ? 'No temperature columns recognised' : 'Say which column holds which temperature'
  if (sensors.length) summary = `Temperatures found: ${list(sensors)}`
  if (rows) summary = `${rows} rows. ${summary}`
  if (missing.length) summary = `Say which column holds: ${list(missing)}`
  return h(
    'details',
    {class: 'columns', open: missing.length > 0 || (kind === 'sensors' && !sensors.length)},
    h('summary', {}, summary),
    h(
      'div',
      {class: 'grid'},
      Object.entries(roles).map(([role, label]) =>
        choice({
          label,
          value: used(role),
          options: [...(found[role] ? [] : [['', 'not in this file']]), ...options],
          change: async (c) => {
            log.columns[role] = c
            await inspect(kind)
            redraw()
            changed()
          },
        }),
      ),
      field({
        label: 'Hours to add to get UTC',
        unit: 'h',
        wide: true,
        value: log.add_hours,
        read: number(-14, 14),
        hint: `0 if the log is in UTC. For a log kept in this computer\u2019s time (${localZone(epoch(flownBalloon().launch))}), ${plain(new Date(flownBalloon().launch).getTimezoneOffset() / 60, 0)}.`,
        change: async (v) => {
          log.add_hours = v
          await inspect(kind)
          changed()
        },
      }),
    ),
  )
}

// The launch in the form decides the prediction, so say when it does not match the track.
function takeoffNote(redraw) {
  const start = logs.track.info.takeoff,
    b = flownBalloon()
  if (!start) return null
  const late = epoch(start.time) - epoch(b.launch),
    distance = away([b.lat, b.lon], [start.lat, start.lon])
  const off = Math.abs(late) > 600 || parseFloat(distance) > 2
  const at = epoch(start.time)
  let text = `The track takes off ${stamp(at)} ${zoneName(at)}, which matches the setup.`
  if (off) {
    const gap = `${duration(Math.abs(late))} ${late > 0 ? 'earlier' : 'later'} and ${parseFloat(distance)} km away`
    text = `The track takes off ${stamp(at)} ${zoneName(at)} from ${place(start.lat, start.lon)}. The launch in the setup is ${gap}.`
  }
  return h(
    'div',
    {class: 'field wide'},
    h('p', {class: `verdict ${off ? 'bad' : 'ok'}`}, text),
    off &&
      h(
        'div',
        {class: 'buttons'},
        h(
          'button',
          {
            type: 'button',
            onclick: () => {
              Object.assign(b, {launch: start.time, lat: start.lat, lon: start.lon, elevation: Math.round(start.elevation)})
              emit('rebuild')
              redraw()
              changed()
            },
          },
          'Use the launch in the track',
        ),
      ),
  )
}

// ----------------------------------------------------------------- asking the server

function request() {
  if (!logs.track.file) throw new Error('Choose the track file first.')
  const form = new FormData()
  form.append('mission', JSON.stringify(serverMission()))
  form.append('balloon', flownBalloon().name)
  form.append('track', logs.track.file)
  form.append('track_options', optionsOf(logs.track))
  if (logs.sensors.file) {
    form.append('sensors', logs.sensors.file)
    form.append('sensor_options', optionsOf(logs.sensors))
  }
  return form
}

export async function compareFlight() {
  const data = await call('api/flight/compare', {form: request()})
  data.color = colorOf(flownBalloon()._slot)
  return data
}

// ----------------------------------------------------------------- what the comparison shows

export const measuredTrack = ({measured}) => measured.lat.map((lat, i) => [lat, measured.lon[i]])

export function flightCharts(data) {
  const {flight, measured: m, color} = data,
    x = flight.series.time
  const sensors = SENSORS.filter((k) => m[`${k}_C`])
  const [modelX, model] = along ? [m.time, Object.fromEntries(SENSORS.map((k) => [k, m[`model_${k}_C`]]))] : [x, flight.series]
  const lines = ['T_skin_cool', 'T_skin_hot', 'T_internal', 'T_surface'].map((k) => ({
    ...TEMPERATURES[k],
    x: modelX,
    y: model[k],
  }))
  const spots = sensors.some((k) => k.startsWith('T_skin'))
  const series = spots ? [...lines, {...TEMPERATURES.T_air, x: modelX, y: model.T_air}] : temperatureSeries(modelX, model)
  const dots = sensors.map((k) => ({
    ...TEMPERATURES[k],
    label: `${TEMPERATURES[k].label}, measured`,
    kind: 'dots',
    x: m.time,
    y: m[`${k}_C`],
  }))
  return {
    launch: flight.launch,
    start: Math.min(x[0], m.time[0]),
    end: Math.max(x.at(-1), m.time.at(-1)),
    panels: [
      {
        title: 'Altitude',
        unit: 'km',
        digits: 1,
        height: 125,
        zero: true,
        series: [
          {label: 'Measured', color: 'var(--ink)', x: m.time, y: inKm(m.altitude_m)},
          {label: 'Model from launch', color, x, y: inKm(flight.series.alt)},
        ],
      },
      {title: 'Temperature', unit: '\u00b0C', digits: 0, height: 185, series: [...series, ...dots]},
      {
        title: 'Climb rate',
        unit: 'm/s',
        digits: 1,
        height: 85,
        zero: true,
        series: [
          {label: 'Measured', color: 'var(--ink)', x: m.time, y: climb(m.time, m.altitude_m)},
          {label: 'Model from launch', color, x, y: flight.series.climb},
        ],
      },
    ],
  }
}

// Climb rate of the real track over about ten minutes, because GPS heights jump by a few metres.
export function climb(time, alt) {
  return time.map((t, i) => {
    let a = i,
      b = i
    while (a > 0 && t - time[a] < 300) a--
    while (b < time.length - 1 && time[b] - t < 300) b++
    return b > a ? (alt[b] - alt[a]) / (time[b] - time[a]) : null
  })
}

export function viewChoice(redraw) {
  const button = (value, text) =>
    h(
      'button',
      {
        type: 'button',
        'aria-pressed': String(along === value),
        onclick: () => {
          along = value
          redraw()
        },
      },
      text,
    )
  return h(
    'div',
    {class: 'segmented', role: 'group', 'aria-label': 'Which model temperatures to show'},
    button(true, 'Model along the real track'),
    button(false, 'Model from launch'),
  )
}

export function flightReport(data) {
  const measured = data.temperatures.length > 0
  return h(
    'div',
    {class: 'cards'},
    h(
      'section',
      {class: 'card'},
      h('h2', {}, `${data.flight.name}: flight and prediction`),
      h(
        'div',
        {class: 'table-scroll'},
        h(
          'table',
          {},
          h(
            'thead',
            {},
            h(
              'tr',
              {},
              ['', 'Measured', 'Model', 'Difference'].map((c) => h('th', {scope: 'col'}, c)),
            ),
          ),
          h('tbody', {}, data.metrics.map(metricRow)),
        ),
      ),
    ),
    h(
      'section',
      {class: 'card'},
      h('h2', {}, 'Temperature error along the real track'),
      measured
        ? temperatureTable(data.temperatures)
        : h(
            'p',
            {},
            'The log has no temperatures to compare. If it does, open the list of columns on the left and say which is which.',
          ),
      h(
        'p',
        {class: 'verdict note'},
        'One skin sensor reads a spot, which can differ from the average surface temperature by tens of degrees. Compare it with the sunlit or the shaded value, depending on where it sat.',
      ),
    ),
  )
}

function metricRow({quantity, measured, model}) {
  const [, name, unit] = /^(.*) \((.*)\)$/.exec(quantity) || [null, quantity, '']
  const digits = unit === 'm/s' ? 2 : 0
  const offset = /^(min|km) (after|from) (.*)$/.exec(unit)
  const cells = offset
    ? [
        '',
        '',
        offset[1] === 'km'
          ? `${plain(model)} km from ${offset[3]}`
          : `${plain(Math.abs(model))} min ${model < 0 ? 'before' : 'after'} ${offset[3]}`,
      ]
    : [
        `${plain(measured, digits)} ${unit}`,
        `${plain(model, digits)} ${unit}`,
        `${model > measured ? '+' : ''}${plain(model - measured, digits)} ${unit}`,
      ]
  return h(
    'tr',
    {},
    h('th', {scope: 'row'}, words(name)),
    cells.map((c) => h('td', {}, model === null ? 'not reached' : c)),
  )
}

function temperatureTable(rows) {
  const phases = [
    ['ascent', 'Ascent'],
    ['float', 'Float'],
    ['descent', 'Descent'],
    ['all', 'Whole flight'],
  ]
  const sensors = [...new Set(rows.map((r) => r.sensor))]
  const cell = (sensor, phase) => {
    const r = rows.find((x) => x.sensor === sensor && x.phase === phase)
    return r
      ? [
          h('span', {class: 'main'}, `${r.mean_error_C > 0 ? '+' : ''}${plain(r.mean_error_C, 1)} \u00b0C`),
          h('span', {class: 'sub'}, `\u00b1 ${plain(r.rms_error_C, 1)} \u00b0C`),
        ]
      : '\u2013'
  }
  return [
    h(
      'div',
      {class: 'table-scroll'},
      h(
        'table',
        {},
        h(
          'thead',
          {},
          h(
            'tr',
            {},
            h('th', {scope: 'col'}, 'Sensor'),
            phases.map(([, text]) => h('th', {scope: 'col'}, text)),
          ),
        ),
        h(
          'tbody',
          {},
          sensors.map((name) =>
            h(
              'tr',
              {},
              h('th', {scope: 'row'}, SENSOR_NAMES[name]),
              phases.map(([key]) => h('td', {}, cell(name, key))),
            ),
          ),
        ),
      ),
    ),
    h(
      'small',
      {class: 'hint'},
      'Average of model minus measured, so + means the model is too warm. Below it, the typical size of the error (root mean square).',
    ),
  ]
}

// ----------------------------------------------------------------- tuning

export function tuneCard(data) {
  const measured = data.temperatures.length > 0
  const aim = measured ? 'altitude and temperatures' : 'altitude'
  const out = h('div', {'aria-live': 'polite'}, tuned && tunedTable())
  const button = h('button', {type: 'button', class: 'primary', onclick: tune}, 'Tune')
  async function tune() {
    button.disabled = true
    button.textContent = 'Tuning'
    try {
      const form = request()
      form.append('names', [...wanted].join(','))
      form.append('prior', prior)
      tuned = await call('api/flight/fit', {form})
      fill(out, tunedTable())
    } catch (problem) {
      fill(out, h('p', {class: 'verdict bad'}, problem.message))
    }
    button.disabled = false
    button.textContent = 'Tune'
  }
  return h(
    'section',
    {class: 'card'},
    h('h2', {}, 'Tune the model to this flight'),
    h('p', {}, `Finds values that bring ${aim} closest to the log. Nothing changes until you use the result.`),
    measured ? null : h('p', {}, 'The log has no temperatures, so only the altitude guides it. Tune few values.'),
    h(
      'div',
      {class: 'checks'},
      TUNABLE.map((name) =>
        h(
          'label',
          {class: 'check'},
          h('input', {
            type: 'checkbox',
            checked: wanted.has(name),
            onchange: (e) => wanted[e.target.checked ? 'add' : 'delete'](name),
          }),
          h('span', {}, words(name), h('small', {class: 'hint'}, spec(name).help)),
        ),
      ),
    ),
    h(
      'div',
      {class: 'tune-row'},
      choice({
        label: 'Values may move by about',
        value: String(prior),
        options: [
          ['0.1', '10 %'],
          ['0.3', '30 %'],
          ['0.6', '60 %'],
        ],
        change: (v) => {
          prior = Number(v)
        },
      }),
      button,
    ),
    out,
  )
}

function tunedTable() {
  const {table, misfit_before: before, misfit_after: after, toml} = tuned
  const show = (v) => String(Number(v.toPrecision(3)))
  const copyButton = h('button', {type: 'button', onclick: () => copy(toml, copyButton)}, 'Copy as text for a mission file')
  return [
    h(
      'div',
      {class: 'table-scroll'},
      h(
        'table',
        {},
        h(
          'thead',
          {},
          h(
            'tr',
            {},
            ['Value', 'Before', 'After', 'Uncertainty'].map((c) => h('th', {scope: 'col'}, c)),
          ),
        ),
        h(
          'tbody',
          {},
          table.map((r) => {
            const unit = unitText(spec(r.parameter).unit)
            return h(
              'tr',
              {},
              h('th', {scope: 'row'}, words(r.parameter)),
              h('td', {}, `${show(r.before)} ${unit}`),
              h('td', {}, h('b', {}, `${show(r.after)} ${unit}`)),
              h('td', {}, `\u00b1 ${show(r.uncertainty)} ${unit}`),
            )
          }),
        ),
      ),
    ),
    h('p', {}, `Misfit ${plain(before, 2)} before, ${plain(after, 2)} after. 1 means within about 500 m and 3 \u00b0C.`),
    h('div', {class: 'buttons'}, h('button', {type: 'button', onclick: applyTuned}, 'Use these values'), copyButton),
  ]
}

function applyTuned() {
  const b = flownBalloon()
  for (const {parameter: name, after} of tuned.table) {
    const value = Number(after.toPrecision(4))
    if (PER_BALLOON.includes(name) || name in b) b[name] = value
    else state.mission.parameters[name] = value
  }
  tuned = null
  emit('rebuild')
  changed()
  emit('rerun')
}
