// Start-up, the four modes, and running them.

import {call} from './api.js'
import {TimeCharts, valueAt} from './charts.js'
import {$, fill, h} from './dom.js'
import {openDownload, resume} from './download.js'
import {
  compareFlight,
  flightCharts,
  flightFiles,
  flightReport,
  hasTrack,
  measuredTrack,
  renderFlightPanel,
  tuneCard,
  viewChoice,
} from './flight.js'
import {plain, setZone} from './format.js'
import {
  listen,
  liveCharts,
  liveData,
  liveFlights,
  livePath,
  liveReport,
  renderLivePanel,
  startLive,
  stopLive,
  tick,
  tracking,
} from './live.js'
import {createMap, moveCursor, pickSite, showFlights, showPlan} from './map.js'
import {chartContent, colorFlights, mapFlights, resultTable, restingTime, span, valuesTable, warnings} from './results.js'
import {
  renderBalloons,
  renderCoverage,
  renderForecast,
  renderModePanel,
  renderSetup,
  selectBalloon,
  sweepValues,
} from './setup.js'
import {adopt, changed, colorOf, emit, firstMission, forecastNow, on, restore, save, serverMission, state} from './state.js'

const MODES = {
  plan: ['Plan', 'Run'],
  outlook: ['Compare days', 'Compare days'],
  sweep: ['Compare values', 'Compare values'],
  flight: ['Compare with a flight', 'Compare with the flight'],
  live: ['Track live', 'Start tracking'],
}
const shown = {} // the last result of each mode: {data, setup, selected}
let charts,
  running = false,
  liveSetup = null, // the setup that tracking was started with
  liveSelected = 0,
  fitted = '' // which balloons the map has been fitted to

// ----------------------------------------------------------------- messages and modes

function message(text) {
  $('message').textContent = text || ''
  $('message').hidden = !text
}

function renderModes() {
  fill(
    $('modes'),
    Object.entries(MODES).map(([key, [title]]) =>
      h('button', {type: 'button', 'aria-current': state.mode === key ? 'page' : null, onclick: () => setMode(key)}, title),
    ),
  )
}

function setMode(mode) {
  state.mode = mode
  save()
  message('')
  renderModes()
  renderPanel()
  $('run').textContent = runText()
  show()
}

function renderPanel() {
  const panel = $('mode-panel')
  panel.hidden = state.mode === 'plan'
  if (state.mode === 'flight') renderFlightPanel(panel)
  else if (state.mode === 'live') renderLivePanel(panel)
  else renderModePanel(panel)
}

// ----------------------------------------------------------------- running

const setupNow = () =>
  JSON.stringify([
    serverMission(),
    state.mode === 'outlook' && state.options.days,
    state.mode === 'sweep' && [state.options.sweepName, state.options.sweepValues],
    state.mode === 'flight' && [flightFiles(), state.options.flown],
    state.mode === 'live' && [state.options.live, state.mission.balloon.map((b) => b._call)],
  ])

const runText = () => (state.mode === 'live' && tracking() ? 'Stop tracking' : MODES[state.mode][1])

async function run() {
  if (running) return
  if (state.mode === 'live' && tracking()) return stopLive().catch((problem) => message(problem.message))
  const wrong = $('setup').querySelector('[aria-invalid]')
  if (wrong) {
    for (let box = wrong.closest('details'); box; box = box.parentElement.closest('details')) box.open = true
    wrong.focus()
    const name = wrong.getAttribute('aria-label') || wrong.labels[0].textContent
    message(`${name}: ${wrong.closest('.field').querySelector('.hint').textContent}`)
    return
  }
  const {mode} = state,
    setup = setupNow()
  running = true
  $('run').disabled = true
  $('run').textContent = $('server-status').textContent ? 'Waiting for the simulator' : mode === 'live' ? 'Starting' : 'Running'
  $('results').classList.add('busy')
  message('')
  try {
    if (mode === 'live') {
      liveSetup = setup
      fitted = ''
      await startLive()
    } else await compute(mode, setup)
    if (window.innerWidth < 900) $('results').scrollIntoView({behavior: 'smooth'})
  } catch (problem) {
    message(problem.message)
  }
  running = false
  $('run').disabled = false
  $('run').textContent = runText()
  $('results').classList.remove('busy')
}

async function compute(mode, setup) {
  const data =
    mode === 'flight' ? await compareFlight() : await call('api/run', {json: {mission: serverMission(), ...modeRequest(mode)}})
  if (mode === 'sweep') state.options.sweepShown = state.options.sweepName
  if (mode !== 'flight') colorFlights(data, mode)
  const before = shown[mode]?.data.flights?.[shown[mode].selected]?.name
  const again = data.flights?.findIndex((f) => f.name === before)
  const chosen = data.flights?.findIndex((f) => f.balloon === state.mission.balloon[state.balloon].name)
  shown[mode] = {data, setup, selected: Math.max(mode !== 'plan' && again >= 0 ? again : (chosen ?? 0), 0)}
  if (state.mode === mode) show()
}

function modeRequest(mode) {
  if (mode === 'outlook') return {mode, days: state.options.days}
  return mode === 'sweep' ? {mode, name: state.options.sweepName, values: sweepValues()} : {mode}
}

// ----------------------------------------------------------------- showing results

function show(refit = true) {
  document.body.classList.toggle('live', state.mode === 'live')
  if (state.mode === 'live') return showLive(refit)
  const {mode} = state,
    view = shown[mode]
  document.body.classList.toggle('has-results', Boolean(view))
  if (!view) return showSetup()
  if (mode === 'flight') return showFlight(view, refit)
  const {data, selected} = view,
    since = mode === 'outlook',
    f = data.flights[selected]
  const choose = (i) => {
    if (view.selected === i) return
    view.selected = i
    if (mode === 'plan')
      selectBalloon(
        state.mission.balloon.findIndex((b) => b.name === data.flights[i].balloon),
        false,
      )
    show(false)
  }
  fill(
    $('report'),
    heading(view),
    data.skipped.length > 0 &&
      h(
        'details',
        {class: 'verdict note'},
        h('summary', {}, `Launches the forecast does not cover are left out: ${data.skipped.length}.`),
        data.skipped.map((text) => h('p', {}, text)),
      ),
    warnings(data).map((text) => h('p', {class: 'verdict bad'}, text)),
    resultTable(data, mode, selected, choose),
    data.flights.some((g) => g.area.landed > 1) &&
      h(
        'small',
        {class: 'hint'},
        'Small print under a height or landing time is the range that holds 80 % of the simulated flights.',
      ),
  )
  fill($('tables'), valuesTable(f))
  fill(charts.tools)
  const place = (i) => charts.move(data.flights[selected].series.time[i] - (since ? f.launch : 0))
  showFlights(mapFlights(data, selected, choose), {refit, onpoint: place})
  const [from, to] = span(f, since)
  charts.at = !refit && charts.at >= from && charts.at <= to ? charts.at : restingTime(f, since)
  charts.position = positionOf(f.series, since ? f.launch : 0)
  charts.draw(chartContent(data, selected, since, choose), charts.at)
}

const positionOf =
  ({time, lat, lon}, shift = 0) =>
  (t) => {
    const y = valueAt(time, lat, t + shift),
      x = valueAt(time, lon, t + shift)
    return y === null || x === null ? null : [y, x]
  }

function showFlight(view, refit) {
  const {data} = view,
    {flight, measured} = data
  fill($('report'), heading(view), flightReport(data))
  fill($('tables'), tuneCard(data), valuesTable({...flight, label: 'the model from launch'}))
  fill(
    charts.tools,
    viewChoice(() => showFlight(view, false)),
  )
  const landing = flight.summary.landing
  showFlights(
    [
      {
        label: 'Model',
        color: data.color,
        selected: true,
        site: flight.site,
        track: flight.series.lat.map((lat, i) => [lat, flight.series.lon[i]]),
        landing: landing && [landing.lat, landing.lon],
      },
    ],
    {refit, measured: {track: measuredTrack(data), label: 'Real track'}, onpoint: (i) => charts.move(flight.series.time[i])},
  )
  charts.position = positionOf(measured)
  charts.draw(flightCharts(data), refit ? (measured.time[0] + measured.time.at(-1)) / 2 : charts.at)
}

// Drawn again at every prediction, so the map only moves when there is another balloon to see.
function showLive(refit = false) {
  const data = liveData()
  document.body.classList.toggle('has-results', Boolean(data))
  if (!data) return showSetup()
  liveSelected = Math.min(liveSelected, data.balloons.length - 1)
  const choose = (i) => {
    if (i === liveSelected) return
    liveSelected = i
    charts.at = null
    showLive()
  }
  const stale = liveSetup && liveSetup !== setupNow() && data.running
  fill(
    $('report'),
    stale &&
      h(
        'p',
        {class: 'verdict note'},
        'The setup has changed since tracking began. ',
        h('button', {type: 'button', class: 'link', onclick: restartLive}, 'Use the new setup'),
      ),
    liveReport(data, liveSelected, choose),
    data.balloons.some((b) => b.next) &&
      h(
        'div',
        {class: 'buttons'},
        h('span', {class: 'label'}, 'Save the newest prediction as'),
        [
          ['kml', 'KML'],
          ['geojson', 'GeoJSON'],
          ['csv', 'CSV (zip)'],
        ].map(([kind, text]) => h('a', {class: 'button', href: `api/results/live/${kind}`, download: true}, text)),
      ),
  )
  fill($('tables'))
  fill(charts.tools)
  const names = data.balloons.filter((b) => b.next || b.track).map((b) => `${b.name} ${b.phase === 'waiting'}`).join()
  showFlights(liveFlights(data, liveSelected, choose), {refit: refit || names !== fitted})
  fitted = names
  const content = liveCharts(data, liveSelected)
  if (!content) return charts.clear()
  const newest = data.balloons[liveSelected].last?.time ?? content.start
  const follow = charts.at === null || charts.at === charts.newest || refit
  charts.newest = Math.min(Math.max(newest, content.start), content.end)
  charts.position = positionOf(livePath(data, liveSelected))
  charts.draw(content, follow ? charts.newest : charts.at)
}

async function restartLive() {
  try {
    liveSetup = setupNow()
    await startLive()
  } catch (problem) {
    message(problem.message)
  }
}

function showSetup() {
  fill(
    $('report'),
    h(
      'p',
      {class: 'empty'},
      {
        plan: 'Set the forecast and the balloons, then press Run. Ctrl + Enter also runs.',
        outlook: 'See which day suits a launch. Set the number of days, then press Compare days.',
        sweep:
          'See what a payload, a size or any other value changes. Choose the quantity and values, then press Compare values.',
        live: 'Enter the callsign of each balloon\u2019s tracker, then press Start tracking. Or choose the demo to replay a real flight.',
        flight: hasTrack() ? 'Press Compare with the flight.' : 'Choose the track of a flown balloon on the left, then compare.',
      }[state.mode],
    ),
  )
  fill($('tables'))
  charts.clear()
  showPlan(state.mission.balloon, (i) => colorOf(state.mission.balloon[i]._slot), forecastNow())
}

function heading({data, setup}) {
  const stale = h(
    'p',
    {class: 'verdict note', id: 'stale', hidden: setup === setupNow()},
    'The setup has changed since this run. ',
    h('button', {type: 'button', class: 'link', onclick: run}, 'Run again'),
  )
  if (!data.id) return stale
  const link = (kind, text) => h('a', {class: 'button', href: `api/results/${data.id}/${kind}`, download: true}, text)
  return h(
    'div',
    {},
    h(
      'div',
      {class: 'report-head'},
      h(
        'p',
        {class: 'facts'},
        `${data.count} ${data.count === 1 ? 'flight' : 'flights'} in ${plain(data.seconds, 1)} s. ${data.forecast}.`,
      ),
      h(
        'div',
        {class: 'buttons'},
        h('span', {class: 'label'}, 'Save as'),
        link('csv', 'CSV (zip)'),
        link('kml', 'KML'),
        link('geojson', 'GeoJSON'),
        link('toml', 'Mission'),
      ),
    ),
    stale,
  )
}

// ----------------------------------------------------------------- what the rest of the page asks for

on('message', message)
on('download', openDownload)
on('rebuild', renderSetup)
on('rerun', run)
on('forecasts', renderForecast)
on('mission', () => {
  if (!shown[state.mode]) showSetup()
})
on('forecast', () => {
  if (!shown[state.mode]) showSetup()
})
on('live', ({news, switched}) => {
  if (state.mode !== 'live') return
  if (switched) {
    $('run').textContent = runText()
    renderPanel()
  }
  if (news || switched) showLive()
  else tick()
})
on('changed', () => {
  if (state.mode === 'live' && tracking()) return showLive()
  const view = shown[state.mode],
    note = $('stale')
  if (note && view) note.hidden = view.setup === setupNow()
})
on('select', (name) => {
  const view = shown[state.mode]
  const i = view?.data.flights?.findIndex((f) => f.balloon === name) ?? -1
  if (state.mode === 'plan' && i >= 0 && i !== view.selected) {
    view.selected = i
    show(false)
  }
})
on('downloading', ({state: phase, done, total, message: text}) => {
  // seen when the dialog is closed
  const button = $('download-open')
  if (button)
    button.textContent = phase === 'running' ? `Downloading ${total > 1 ? plain((100 * done) / total) : 0} %` : 'Download'
  if (phase === 'failed' && !$('download').open) message(`Download: ${text}`)
})
on('pick', async (i) => {
  const b = state.mission.balloon[i]
  $('map').scrollIntoView({block: 'nearest', behavior: 'smooth'})
  const at = await pickSite(b.name)
  if (!at) return
  Object.assign(b, {lat: at[0], lon: at[1]})
  delete b._terrain
  if (forecastNow()) {
    const {elevation} = await call(
      `api/elevation?${new URLSearchParams({forecast: state.mission.forecast.file, lat: at[0], lon: at[1]})}`,
    ).catch(() => ({}))
    if (typeof elevation === 'number')
      Object.assign(b, {
        elevation: Math.round(elevation),
        _terrain: 'Height of the terrain in the forecast, which is smoothed. Correct it if you know better.',
      })
  }
  renderBalloons()
  renderCoverage()
  changed()
  emit('mission')
})

function applyView() {
  const {theme, clock} = state.view
  if (theme === 'auto') delete document.documentElement.dataset.theme
  else document.documentElement.dataset.theme = theme
  setZone(clock === 'local')
  $('theme').value = theme
  $('clock').value = clock
}

async function waitUntilReady() {
  const {ready, error} = await call('api/status').catch((problem) => ({error: problem.message}))
  $('server-status').textContent = ready ? '' : error || 'Preparing the simulator. The first start can take a minute.'
  if (!ready) setTimeout(waitUntilReady, 1000)
}

async function begin() {
  createMap($('map'))
  charts = new TimeCharts($('charts'), (t) => moveCursor(charts.position?.(t)))
  waitUntilReady()
  try {
    state.setup = await call('api/setup')
    if (!restore()) adopt(state.setup.example ? (await call('api/example')).mission : firstMission())
    applyView()
    renderSetup()
    setMode(state.mode)
    state.forecasts = await call('api/forecasts')
    renderForecast()
    if (!shown[state.mode]) showSetup()
    resume()
    listen()
  } catch (problem) {
    message(problem.message)
  }
}

$('setup').addEventListener('submit', (e) => {
  e.preventDefault()
  run()
})
document.addEventListener('keydown', (e) => {
  if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) {
    e.preventDefault()
    run()
  }
})
$('theme').addEventListener('change', (e) => {
  state.view.theme = e.target.value
  applyView()
  save()
})
$('clock').addEventListener('change', (e) => {
  state.view.clock = e.target.value
  applyView()
  save()
  renderSetup()
  renderPanel()
  show(false)
})
begin()
