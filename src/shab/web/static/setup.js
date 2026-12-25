// The left column: which forecast, which balloons, and how the simulation behaves.

import {call, save as saveFile} from './api.js'
import {$, choice, field, h, number} from './dom.js'
import {age, duration, epoch, localStamp, localZone, plain, stamp, unitText, words, zoneName} from './format.js'
import {
  PER_BALLOON,
  addBalloon,
  adopt,
  changed,
  colorOf,
  emit,
  forecastNow,
  launchMethod,
  ownValues,
  removeBalloon,
  serverMission,
  shared,
  spec,
  starting,
  state,
  valueOf,
} from './state.js'

const GROUPS = {
  balloon: 'Balloon',
  aerodynamics: 'Drag',
  heat: 'Heat exchange',
  launch_method: 'Launch method',
  environment: 'Sun, ground and sky',
  wind: 'Wind forecast error',
  launch: 'Launch time and place',
  compatibility: 'Old equations',
}

export function renderSetup() {
  renderForecast()
  renderBalloons()
  renderSimulation()
  renderModel()
}

// ----------------------------------------------------------------- mission file and forecast

const missionButtons = () =>
  h(
    'div',
    {class: 'buttons'},
    h('h2', {}, 'Mission'),
    h(
      'label',
      {class: 'button', title: 'Load a mission file (TOML)'},
      'Open',
      h('input', {type: 'file', accept: '.toml', class: 'offscreen', onchange: openMission}),
    ),
    h('button', {type: 'button', onclick: saveMission, title: 'Save this setup as a mission file (TOML)'}, 'Save'),
    state.setup.example ? h('button', {type: 'button', onclick: openExample}, 'Example flight') : null,
  )

async function openMission(event) {
  const file = event.target.files[0]
  event.target.value = ''
  if (file) await use(async () => call('api/mission/read', {text: await file.text()}))
}

const openExample = () => use(() => call('api/example'))

async function use(load) {
  try {
    const {mission, note} = await load()
    adopt(mission)
    renderSetup()
    changed()
    emit('message', note)
    emit('mission')
  } catch (problem) {
    emit('message', problem.message)
  }
}

async function saveMission() {
  try {
    saveFile(await call('api/mission/write', {json: serverMission(), blob: true}), 'mission.toml')
  } catch (problem) {
    emit('message', problem.message)
  }
}

export function renderForecast() {
  const {forecasts, mission} = state
  const label = (f) => {
    if (f.error) return `${short(f.file)} (cannot be read)`
    return (f.example ? 'Example: ' : '') + (f.cycle ? `GFS ${f.cycle.slice(0, 13).replace('T', ' ')}Z` : short(f.file))
  }
  const options = [
    ...(forecastNow() ? [] : [['', forecasts.length ? 'Choose a forecast' : 'No forecasts yet']]),
    ...forecasts.map((f) => [f.file, label(f)]),
  ]
  $('forecast').replaceChildren(
    missionButtons(),
    h('h2', {}, 'Forecast'),
    h(
      'div',
      {class: 'forecast-row'},
      h(
        'select',
        {
          'aria-label': 'Forecast file',
          onchange: (e) => {
            mission.forecast.file = e.target.value
            renderForecast()
            changed()
            emit('forecast')
          },
        },
        options.map(([file, text]) =>
          h('option', {value: file, selected: file === (forecastNow() ? mission.forecast.file : '')}, text),
        ),
      ),
      h('button', {type: 'button', id: 'download-open', onclick: () => emit('download')}, 'Download'),
    ),
    h('div', {id: 'coverage'}),
  )
  renderCoverage()
}

const short = (file) => file.split('/').pop()

// Whether the chosen forecast fits the launches, before the user finds out by running.
export function renderCoverage() {
  const box = $('coverage')
  if (!box) return
  const f = forecastNow()
  if (!f) {
    box.replaceChildren(
      h('small', {class: 'hint'}, `Download one, or put a GFS or ERA5 file (.nc) in ${state.setup.folder} and reload the page.`),
    )
    return
  }
  const start = epoch(f.start),
    end = epoch(f.end)
  const outside = state.mission.balloon.filter(
    (b) => epoch(b.launch) < start || epoch(b.launch) >= end || b.lat < f.lat[0] || b.lat > f.lat[1] || !insideLon(b.lon, f.lon),
  )
  const first = Math.min(...state.mission.balloon.map((b) => epoch(b.launch)))
  const cycleAge = f.cycle && Date.now() / 1000 - epoch(f.cycle)
  const lines = [
    `${f.source}${cycleAge ? `, ${age(cycleAge)}` : ''}.`,
    `Covers ${stamp(start)} to ${stamp(end)} ${zoneName(start)}, lat ${degrees(f.lat)}, lon ${degrees(f.lon)}.`,
  ]
  const last = Math.max(...state.mission.balloon.map((b) => epoch(b.launch)))
  let mark = 'ok',
    verdict = 'Every launch is inside this forecast.'
  if (outside.length) {
    mark = 'bad'
    verdict = `${outside.map((b) => b.name).join(', ')}: launch is outside the time or area of this forecast.`
  } else if (last + state.mission.simulation.hours * 3600 > end) {
    mark = 'note'
    verdict = `The forecast ends ${duration(end - last)} after the last launch. Balloons still flying then are cut off.`
  }
  if (!outside.length && cycleAge > 12 * 3600 && first > Date.now() / 1000) {
    mark = 'note'
    verdict += ' A newer forecast is probably available.'
  }
  box.replaceChildren(h('p', {class: `verdict ${mark}`}, verdict), ...lines.map((text) => h('small', {class: 'hint'}, text)))
}

const degrees = ([low, high]) => `${plain(low, 1)}\u00b0 to ${plain(high, 1)}\u00b0`
const insideLon = (lon, [west, east]) => (((lon - west) % 360) + 360) % 360 <= east - west

// ----------------------------------------------------------------- balloons

export function renderBalloons() {
  const {balloon: list} = state.mission
  $('balloons').replaceChildren(
    h('h2', {}, 'Balloons'),
    h(
      'ul',
      {class: 'balloon-list'},
      list.map((b, i) =>
        h('li', {class: i === state.balloon ? 'open' : ''}, head(b, i), i === state.balloon ? body(b, i) : null),
      ),
    ),
    h(
      'div',
      {class: 'buttons'},
      h(
        'button',
        {
          type: 'button',
          onclick: () => {
            addBalloon(list[state.balloon])
            renderBalloons()
            renderCoverage()
            emit('mission')
          },
        },
        'Add balloon',
      ),
    ),
  )
}

const METHODS = {ground: 'from the ground', helium: 'helium assisted', tow: 'towed'}
const digest = (b) =>
  `${stamp(epoch(b.launch))} ${zoneName(epoch(b.launch))}, ${plain(b.payload_mass, 2)} kg, ${METHODS[launchMethod(b)]}`

function head(b, i) {
  const name = h('strong', {}, b.name),
    facts = h('small', {}, digest(b))
  const button = h(
    'button',
    {type: 'button', class: 'balloon-head', 'aria-expanded': String(i === state.balloon), onclick: () => selectBalloon(i)},
    h('i', {class: 'swatch'}),
    h('span', {}, name, facts),
  )
  button.querySelector('i').style.background = colorOf(b._slot)
  button.refresh = () => {
    name.textContent = b.name
    facts.textContent = digest(b)
  }
  return button
}

export function selectBalloon(i, tell = true) {
  if (i === state.balloon || i < 0) return
  state.balloon = i
  renderBalloons()
  if (tell) emit('select', state.mission.balloon[i].name)
}

function body(b, i) {
  const refresh = () => {
    $('balloons').querySelector('li.open .balloon-head').refresh()
    renderCoverage()
    changed()
  }
  const set = (key) => (value) => {
    b[key] = value
    refresh()
  }
  const parameter = (name, label, extra = {}) => {
    const {low, high, unit} = spec(name)
    return field({label, unit: unitText(unit), value: b[name], read: number(low, high), change: set(name), ...extra})
  }
  const localHint = () => `${localStamp(epoch(b.launch))} ${localZone(epoch(b.launch))} local`
  const time = field({
    label: 'Launch time',
    unit: 'UTC',
    value: b.launch.slice(11, 16),
    hint: localHint(),
    placeholder: '14:30',
    read: readClock,
    change: (text) => {
      b.launch = `${b.launch.slice(0, 10)}T${text}:00Z`
      time.setHint(localHint())
      refresh()
    },
  })
  const date = field({
    label: 'Launch date',
    type: 'date',
    value: b.launch.slice(0, 10),
    read: readDate,
    change: (text) => {
      b.launch = `${text}T${b.launch.slice(11)}`
      time.setHint(localHint())
      refresh()
    },
  })
  const method = launchMethod(b)
  return h(
    'div',
    {class: 'balloon-body grid'},
    field({
      label: 'Name',
      value: b.name,
      wide: true,
      read: (text) => readName(text, i),
      change: (text) => {
        b.name = text
        refresh()
        emit('mission')
      },
    }),
    date,
    time,
    field({
      label: 'Latitude',
      unit: '\u00b0',
      value: b.lat,
      read: number(-90, 90),
      change: (v) => {
        set('lat')(v)
        emit('mission')
      },
    }),
    field({
      label: 'Longitude',
      unit: '\u00b0',
      value: b.lon,
      read: number(-180, 360),
      change: (v) => {
        set('lon')(v)
        emit('mission')
      },
    }),
    field({
      label: 'Site height',
      unit: 'm',
      value: b.elevation,
      read: number(-450, 6000),
      change: (v) => {
        delete b._terrain
        set('elevation')(v)
      },
      hint: b._terrain,
    }),
    h(
      'div',
      {class: 'field'},
      h('span', {class: 'label'}, 'Launch site'),
      h('button', {type: 'button', onclick: () => emit('pick', i)}, 'Set on map'),
    ),
    parameter('payload_mass', 'Payload'),
    parameter('diameter', 'Diameter'),
    parameter('envelope_mass', 'Envelope'),
    h('div'),
    choice({
      label: 'Launch method',
      value: method,
      wide: true,
      change: (value) => {
        setMethod(b, value)
        renderBalloons()
        changed()
      },
      options: [
        ['ground', 'From the ground, solar heat only'],
        ['helium', 'With some helium in the envelope'],
        ['tow', 'Towed by a helium balloon ("grand slam")'],
      ],
    }),
    ...methodFields(b, method, refresh, parameter),
    ...ownValues(b).map((name) =>
      h(
        'p',
        {class: 'own wide'},
        `Only for this balloon: ${words(name)} ${b[name]} ${unitText(spec(name).unit)} `,
        h(
          'button',
          {
            type: 'button',
            class: 'link',
            onclick: () => {
              delete b[name]
              renderBalloons()
              changed()
            },
          },
          'Remove',
        ),
      ),
    ),
    h(
      'div',
      {class: 'buttons wide'},
      h(
        'button',
        {
          type: 'button',
          onclick: () => {
            addBalloon(b)
            renderBalloons()
            emit('mission')
          },
        },
        'Duplicate',
      ),
      state.mission.balloon.length > 1
        ? h(
            'button',
            {
              type: 'button',
              onclick: () => {
                removeBalloon(i)
                renderBalloons()
                renderCoverage()
                emit('mission')
              },
            },
            'Remove',
          )
        : null,
    ),
  )
}

function setMethod(b, method) {
  const weight = b.payload_mass + b.envelope_mass
  b.helium_lift = method === 'helium' ? b.helium_lift || Number((weight * 0.5).toFixed(2)) : 0
  b.tow_altitude = method === 'tow' ? b.tow_altitude || 15000 : 0
}

function methodFields(b, method, refresh, parameter) {
  if (method === 'helium') {
    const share = () =>
      `Lifts ${plain((100 * b.helium_lift) / (b.payload_mass + b.envelope_mass))} % of the ${plain(b.payload_mass + b.envelope_mass, 2)} kg total weight at release.`
    const lift = parameter('helium_lift', 'Lift from helium', {
      hint: share(),
      wide: true,
      change: (v) => {
        b.helium_lift = v
        lift.setHint(share())
        refresh()
      },
    })
    return [lift]
  }
  if (method === 'tow') return [parameter('tow_altitude', 'Tow balloon bursts at'), parameter('tow_speed', 'Climb under tow')]
  return []
}

function readName(text, index) {
  if (!text) throw new Error('Give this balloon a name.')
  if (state.mission.balloon.some((b, i) => i !== index && b.name === text)) throw new Error('Another balloon has this name.')
  return text
}

function readClock(text) {
  const [, hour, minute] = /^(\d{1,2})[:.]?(\d{2})$/.exec(text) || []
  if (hour === undefined || hour > 23 || minute > 59) throw new Error('Write the time like 14:30.')
  return `${hour.padStart(2, '0')}:${minute}`
}

function readDate(text) {
  if (!text) throw new Error('Choose a date.')
  return text
}

// ----------------------------------------------------------------- simulation and model values

function renderSimulation() {
  const {simulation, monte_carlo: monte} = state.mission
  const limit = state.setup.limits.flights
  $('simulation').replaceChildren(
    h('h2', {}, 'Simulation'),
    h(
      'div',
      {class: 'grid'},
      field({
        label: 'Flights per balloon',
        value: monte.members,
        read: whole(0, limit),
        hint: 'With varied conditions, to map the landing area. 0 = the planned flight only.',
        change: (v) => {
          monte.members = v
          changed()
        },
      }),
      field({
        label: 'Stop after',
        unit: 'h',
        value: simulation.hours,
        read: number(0.5, 240),
        hint: 'Longest flight to simulate.',
        change: (v) => {
          simulation.hours = v
          renderCoverage()
          changed()
        },
      }),
    ),
  )
}

function whole(low, high) {
  const inner = number(low, high)
  const read = (text) => {
    const value = inner(text)
    if (!Number.isInteger(value)) throw new Error('Enter a whole number.')
    return value
  }
  read.numeric = true
  return read
}

const opened = new Set()
const same = (a, b) => (a?.std || 0) === (b?.std || 0) && (a?.half || 0) === (b?.half || 0)

function renderModel() {
  const {mission, setup} = state
  const rows = setup.parameters.map((p) => ({p, row: parameterRow(p)}))
  const total = h('span', {class: 'count'})
  const groups = Object.entries(GROUPS).map(([key, title]) => {
    const mine = rows.filter(({p}) => p.group === key).map(({row}) => row)
    const count = h('span', {class: 'count'})
    const box = h(
      'details',
      {open: opened.has(key), ontoggle: (e) => opened[e.target.open ? 'add' : 'delete'](key)},
      h('summary', {}, title, count),
      ...mine,
    )
    box.refresh = () =>
      show(
        count,
        mine.reduce((n, row) => n + row.changes(), 0),
      )
    return box
  })
  const show = (node, n) => {
    node.textContent = n ? `${n} changed` : ''
  }
  const refresh = () => {
    groups.forEach((g) => g.refresh())
    show(
      total,
      rows.reduce((n, {row}) => n + row.changes(), 0),
    )
  }
  rows.forEach(({row}) => {
    row.onchange = refresh
  })
  $('model').replaceChildren(
    h(
      'details',
      {
        open: opened.has('all'),
        ontoggle: (e) => e.target.classList.contains('all') && opened[e.target.open ? 'add' : 'delete']('all'),
        class: 'all',
      },
      h('summary', {}, h('h2', {}, 'Model values and uncertainty'), total),
      h(
        'small',
        {class: 'hint'},
        'These apply to every balloon. The uncertainty is how much a value varies between the simulated flights.',
      ),
      choice({
        label: 'Start from',
        value: mission.preset,
        wide: true,
        change: (v) => {
          mission.preset = v
          renderModel()
          changed()
        },
        options: [
          ['shab', 'Values fitted to real flights'],
          ['earthshab', 'Original EarthSHAB equations, to compare with old results'],
        ],
      }),
      ...groups,
      h(
        'details',
        {open: opened.has('step'), ontoggle: (e) => opened[e.target.open ? 'add' : 'delete']('step')},
        h('summary', {}, 'Calculation'),
        h(
          'div',
          {class: 'grid'},
          field({
            label: 'Time step',
            unit: 's',
            value: mission.simulation.step_s,
            read: number(0.1, 20),
            change: (v) => {
              mission.simulation.step_s = v
              changed()
            },
          }),
          field({
            label: 'Random seed',
            value: mission.monte_carlo.seed,
            read: whole(0, 1e9),
            hint: 'The same seed gives the same variations.',
            change: (v) => {
              mission.monte_carlo.seed = v
              changed()
            },
          }),
        ),
      ),
      h('div', {class: 'buttons'}, h('button', {type: 'button', onclick: resetModel}, 'Reset all model values')),
    ),
  )
  refresh()
}

function resetModel() {
  Object.assign(state.mission, {preset: 'shab', parameters: {}})
  state.mission.monte_carlo.spread = {...state.setup.spread}
  renderModel()
  changed()
}

// One parameter: its value (unless it is set per balloon), its uncertainty, and a way back to the default.
function parameterRow(p) {
  const {parameters, monte_carlo: monte} = state.mission
  const hasValue = !p.per_flight && !PER_BALLOON.includes(p.name)
  const usual = starting(p.name),
    usualSpread = state.setup.spread[p.name]
  const note = h('small', {class: 'default'})
  const reset = h(
    'button',
    {
      type: 'button',
      class: 'link',
      onclick: () => {
        delete parameters[p.name]
        if (usualSpread) monte.spread[p.name] = usualSpread
        else delete monte.spread[p.name]
        renderModel()
        changed()
      },
    },
    'Reset',
  )
  const row = h(
    'div',
    {class: 'parameter'},
    h('div', {class: 'parameter-name'}, h('b', {}, words(p.name)), note, reset),
    h('small', {class: 'hint'}, `${p.help}.`),
    h(
      'div',
      {class: 'grid'},
      hasValue ? valueInput() : h('small', {class: 'hint'}, 'Set for each balloon above.'),
      p.unit === '0/1' ? null : spreadInput(),
    ),
  )

  function update() {
    const value = hasValue && p.name in parameters && parameters[p.name] !== usual
    const spread = !same(monte.spread[p.name], usualSpread)
    row.changes = () => Number(value) + Number(spread)
    row.classList.toggle('changed', value || spread)
    note.textContent = value
      ? `default ${usual} ${unitText(p.unit)}`
      : spread
        ? `default uncertainty ${usualSpread?.half ?? usualSpread?.std ?? 0} ${unitText(p.unit)}`
        : ''
    reset.hidden = !(value || spread)
    row.onchange?.()
  }

  function valueInput() {
    const set = (v) => {
      if (v === usual) delete parameters[p.name]
      else parameters[p.name] = v
      update()
      changed()
    }
    if (p.unit === '0/1') {
      return h(
        'label',
        {class: 'check'},
        h('input', {type: 'checkbox', checked: shared(p.name) > 0.5, onchange: (e) => set(Number(e.target.checked))}),
        'On',
      )
    }
    return field({
      label: 'Value',
      'aria-label': words(p.name),
      unit: unitText(p.unit),
      value: shared(p.name),
      read: number(p.low, p.high),
      change: set,
    })
  }

  function spreadInput() {
    const now = monte.spread[p.name] || {}
    let kind = now.half ? 'half' : 'std',
      size = now.half ?? now.std ?? 0
    const set = () => {
      monte.spread[p.name] = {[kind]: size}
      update()
      changed()
    }
    const box = field({
      label: 'Uncertainty',
      'aria-label': `Uncertainty of ${words(p.name)}`,
      unit: unitText(p.unit),
      value: size,
      read: number(0),
      change: (v) => {
        size = v
        set()
      },
    })
    box.querySelector('label').replaceWith(
      h(
        'span',
        {class: 'label'},
        h(
          'select',
          {
            class: 'inline',
            'aria-label': `How ${words(p.name)} varies`,
            title: 'Typically: one standard deviation. At most: evenly between plus and minus this.',
            onchange: (e) => {
              kind = e.target.value
              set()
            },
          },
          h('option', {value: 'std', selected: kind === 'std'}, 'Varies typically by'),
          h('option', {value: 'half', selected: kind === 'half'}, 'Varies at most by'),
        ),
      ),
    )
    return box
  }
  update()
  return row
}

// ----------------------------------------------------------------- options of the comparison modes

export function renderModePanel(panel) {
  const {options, mode} = state
  if (mode === 'outlook') {
    panel.replaceChildren(
      h('h2', {}, 'Compare days'),
      field({
        label: 'Number of days',
        value: options.days,
        read: whole(1, 16),
        change: (v) => {
          options.days = v
          changed()
        },
        hint: 'Repeats the launches below at the same time of day on days in a row, starting with the date you set.',
      }),
    )
  } else if (mode === 'sweep') {
    const p = spec(options.sweepName)
    const names = state.setup.parameters.filter((x) => !x.per_flight && x.unit !== '0/1')
    const values = field({
      label: `Values, separated by commas`,
      unit: unitText(p.unit),
      value: options.sweepValues,
      read: (text) => readList(text, p),
      wide: true,
      hint: `${p.help}. Now ${valueOf(state.mission.balloon[state.balloon], p.name)} ${unitText(p.unit)}, possible ${p.low} to ${p.high}.`,
      change: () => {
        options.sweepValues = values.querySelector('input').value
        changed()
      },
    })
    panel.replaceChildren(
      h('h2', {}, 'Compare values'),
      choice({
        label: 'Quantity to change',
        value: options.sweepName,
        wide: true,
        options: names.map((x) => [x.name, words(x.name)]),
        change: (name) => {
          options.sweepName = name
          options.sweepValues = around(name)
          renderModePanel(panel)
          changed()
        },
      }),
      values,
    )
  }
}

function readList(text, p) {
  const read = number(p.low, p.high)
  return text
    .split(/[,;\s]+/)
    .filter(Boolean)
    .map(read)
}

export const sweepValues = () => readList(state.options.sweepValues, spec(state.options.sweepName))

// A sensible first set of values: a little below and above the present one, inside the allowed range.
function around(name) {
  const p = spec(name),
    now = valueOf(state.mission.balloon[state.balloon], name)
  const step = Number((Math.abs(now) * 0.2 || (Math.min(p.high, 10) - p.low) / 5).toPrecision(1))
  return [-1, 0, 1, 2]
    .map((k) => Number((now + k * step).toPrecision(4)))
    .filter((v) => v >= p.low && v <= p.high)
    .join(', ')
}
