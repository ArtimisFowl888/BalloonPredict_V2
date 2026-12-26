// Track live: hear where the balloons are, and show where the newest prediction takes them.

import {call} from './api.js'
import {choice, copy, field, fill, h, number} from './dom.js'
import {climb, measuredTrack} from './flight.js'
import {away, bearing, clock, day, duration, epoch, km, place, plain, speed, zoneName} from './format.js'
import {inKm, temperatureSeries} from './results.js'
import {changed, colorOf, emit, serverMission, state} from './state.js'

const SOURCES = {
  'aprs-is': ['APRS network', 'Listens to APRS-IS directly. It needs only the callsign of each balloon\u2019s tracker.'],
  'aprs.fi': ['aprs.fi', 'Asks aprs.fi once a minute, with the free API key from your account page there. Positions come from aprs.fi.'],
  replay: ['Demo: replay SHAB14-V', 'Plays the real flight of 22 August 2022 from its APRS log, as if it were happening now. Your setup stays as it is.'],
}
const PHASES = {
  waiting: 'On the ground',
  climbing: 'Climbing',
  floating: 'Floating',
  sinking: 'Descending',
  falling: 'Falling fast',
  down: 'Landed',
}
const QUIET_S = 600 // no report for this long is worth a warning
const MISMATCH_M = 1000

let latest = {version: '', running: false, balloons: []}
let timer = null
let ticking = [] // texts that count on between two predictions

export const tracking = () => latest.running
export const liveOptions = () => (state.options.live ??= {source: 'aprs-is', login: '', key: '', every: 3, speed: 60})

// ----------------------------------------------------------------- the panel on the left

export function renderLivePanel(panel) {
  const options = liveOptions(),
    again = () => renderLivePanel(panel)
  const set = (key) => (value) => {
    options[key] = value
    changed()
  }
  fill(
    panel,
    h('h2', {}, 'Track live'),
    h('small', {class: 'hint'}, 'Follows balloons over APRS and predicts the rest of each flight again every few minutes.'),
    choice({
      label: 'Positions from',
      value: options.source,
      wide: true,
      hint: SOURCES[options.source][1],
      options: Object.entries(SOURCES)
        .filter(([key]) => key !== 'replay' || state.setup.example)
        .map(([key, [text]]) => [key, text]),
      change: (v) => {
        set('source')(v)
        again()
      },
    }),
    options.source === 'aprs.fi' &&
      field({label: 'aprs.fi API key', type: 'password', wide: true, value: options.key, change: set('key'), hint: 'Kept in this browser and sent only to aprs.fi.'}),
    options.source === 'replay'
      ? choice({
          label: 'Replay speed',
          value: String(options.speed),
          options: [10, 60, 300].map((v) => [String(v), `${v} times real time`]),
          change: (v) => set('speed')(Number(v)),
        })
      : state.mission.balloon.map((b) => callsignRow(b)),
    field({
      label: 'Predict again every',
      unit: 'min',
      value: options.every,
      read: number(1, 60),
      change: set('every'),
      hint: 'Counted in flight time.',
    }),
    options.source === 'aprs-is' &&
      field({
        label: 'Your callsign (optional)',
        value: options.login,
        change: set('login'),
        hint: 'Names the connection. Without it, the balloon\u2019s callsign is used.',
      }),
  )
}

function callsignRow(b) {
  const followed = latest.running && latest.balloons.find((x) => x.name === b.name)
  return h(
    'div',
    {class: 'field wide'},
    field({
      label: `Callsign of ${b.name}`,
      value: b._call,
      placeholder: 'N0CALL-7',
      change: (v) => {
        b._call = v.toUpperCase()
        changed()
      },
      hint: state.mission.balloon.length > 1 ? 'Leave empty to skip this balloon.' : '',
    }),
    followed &&
      h(
        'label',
        {class: 'button', title: 'Positions from before tracking began, for example a CSV export from aprs.fi'},
        'Add earlier track',
        h('input', {type: 'file', accept: '.csv,.txt,text/csv', class: 'offscreen', onchange: (e) => addEarlier(b.name, e.target)}),
      ),
  )
}

async function addEarlier(name, input) {
  const form = new FormData()
  form.append('balloon', name)
  form.append('track', input.files[0])
  input.value = ''
  try {
    take(await call('api/live/earlier', {form}))
    emit('message', '')
  } catch (problem) {
    emit('message', problem.message)
  }
}

// ----------------------------------------------------------------- talking to the server

export async function startLive() {
  const {source, login, key, every, speed: faster} = liveOptions()
  const calls = Object.fromEntries(state.mission.balloon.filter((b) => b._call).map((b) => [b.name, b._call]))
  if (source !== 'replay' && !Object.keys(calls).length) throw new Error('Enter the callsign of at least one balloon.')
  take(await call('api/live/start', {json: {mission: serverMission(), source, login, key, calls, every_min: every, speed: faster}}))
}

export async function stopLive() {
  take(await call('api/live/stop', {json: {}}))
}

function take(data) {
  const news = data.balloons && data.version !== latest.version,
    was = latest.running
  latest = news ? data : {...latest, ...data}
  emit('live', {news, switched: was !== latest.running})
  clearTimeout(timer)
  if (latest.running) timer = setTimeout(listen, 2000)
}

// Also finds a tracker that was started before this page was opened.
export async function listen() {
  try {
    take(await call(`api/live?${new URLSearchParams({seen: latest.version})}`))
  } catch (problem) {
    latest = {...latest, problem: problem.message}
    emit('live', {news: true})
    timer = setTimeout(listen, 5000)
  }
}

export const liveData = () => (latest.balloons.length ? latest : null)

// ----------------------------------------------------------------- what it shows

const colorFor = (b, i) => {
  const mine = latest.source !== 'replay' && state.mission.balloon.find((x) => x.name === b.name)
  return colorOf(mine ? mine._slot : i)
}

export function liveReport(data, selected, choose) {
  ticking = []
  const out = h(
    'div',
    {class: 'cards'},
    data.balloons.map((b, i) => card(b, i, i === selected, data.balloons.length > 1 && (() => choose(i)))),
  )
  tick()
  return [
    !data.running && h('p', {class: 'verdict note'}, data.source === 'replay' ? 'The replay is over.' : 'Tracking has stopped.'),
    data.problem && h('p', {class: 'verdict bad'}, data.problem),
    out,
    data.source === 'aprs.fi' &&
      h('p', {class: 'hint'}, 'Positions from ', h('a', {href: 'https://aprs.fi', target: '_blank', rel: 'noopener'}, 'aprs.fi'), '.'),
  ]
}

// Reports grow older between predictions, so their age is written anew at every look.
export const tick = () => ticking.forEach((write) => write(latest.now))

const counting = (tag, props, write) => {
  const node = h(tag, props)
  ticking.push((now) => write(node, now))
  return node
}

function card(b, i, selected, choose) {
  const swatch = h('i', {class: 'swatch'})
  swatch.style.background = colorFor(b, i)
  return h(
    'section',
    {class: `card live-card${selected ? ' selected' : ''}`, onclick: choose || null},
    h(
      'div',
      {class: 'live-head'},
      swatch,
      choose ? h('button', {type: 'button', class: 'link', 'aria-pressed': String(selected)}, b.name) : h('h2', {}, b.name),
      b.call.startsWith('REPLAY') ? null : h('span', {class: 'hint'}, b.call),
      b.phase && h('span', {class: 'phase'}, PHASES[b.phase]),
    ),
    heard(b),
    b.last && b.phase !== 'waiting' && numbers(b),
    b.next && landing(b),
    notes(b).map((text) => h('p', {class: 'verdict bad'}, text)),
  )
}

function heard(b) {
  if (!b.last)
    return h('p', {class: 'verdict note'}, `Nothing heard yet${b.without_height ? ', apart from reports without a height' : ''}. The prediction is for the planned launch.`)
  return counting('p', {}, (node, now) => {
    const old = now - b.last.time,
      quiet = old > QUIET_S && b.phase !== 'down' && latest.running
    node.className = quiet ? 'verdict bad' : ''
    node.textContent = `Last report ${clock(b.last.time)} ${zoneName(b.last.time)}, ${old < 90 ? 'just now' : `${duration(old)} ago`}, at ${place(b.last.lat, b.last.lon)}.`
  })
}

const fact = (label, value) => h('div', {}, h('dt', {}, label), h('dd', {}, value))

function numbers(b) {
  const [east, north] = b.drift || []
  return h(
    'dl',
    {class: 'facts-grid'},
    fact('Altitude', km(b.last.alt)),
    fact('Climb rate', speed(b.climb)),
    fact('Drift', b.drift ? `${plain(3.6 * Math.hypot(east, north))} km/h ${bearing(east, north)}` : 'not known yet'),
    fact('Wind differs from forecast by', b.wind_error ? `${plain(Math.hypot(...b.wind_error), 1)} m/s` : 'not known yet'),
  )
}

function landing(b) {
  const {landing: down, area, summary} = b.next
  if (!down) return h('p', {class: 'verdict note'}, `No landing predicted: ${summary.status}.`)
  const from = b.phase === 'waiting' ? [b.next.series.lat[0], b.next.series.lon[0]] : [b.last.lat, b.last.lon]
  const at = [down.lat, down.lon],
    text = place(...at),
    button = h('button', {type: 'button', class: 'link', 'aria-label': `Copy the landing coordinates of ${b.name}`, onclick: () => copy(text, button)}, 'Copy')
  const planned = b.plan?.landing
  const range = area.time && `, 80 % of flights between ${clock(epoch(area.time.p10))} and ${clock(epoch(area.time.p90))}`
  return h(
    'div',
    {class: 'live-landing'},
    counting('p', {class: 'big'}, (node, now) => {
      const left = down.time - now
      node.textContent = `Lands about ${clock(down.time)} ${zoneName(down.time)} on ${day(down.time)}${left > 60 ? `, in ${duration(left)}` : ''}`
    }),
    h('p', {}, `${text} `, button, `, ${away(from, at)} of ${b.phase === 'waiting' ? 'the launch site' : 'the balloon'}${range || ''}.`),
    area.ellipses['90'] && h('p', {}, `The 90 % landing area is ${extent(area.ellipses['90'])}.`),
    b.phase !== 'waiting' && planned && h('small', {class: 'hint'}, `The forecast alone, from launch, puts the landing ${away(at, [planned.lat, planned.lon])} of this.`),
  )
}

// "62 by 35 km": the long and the short way across an ellipse outline.
function extent(outline) {
  const [lat0, lon0] = [0, 1].map((k) => outline.reduce((sum, p) => sum + p[k], 0) / outline.length)
  const across = outline.map(([lat, lon]) => 2 * 111.2 * Math.hypot(lat - lat0, (lon - lon0) * Math.cos((lat0 * Math.PI) / 180)))
  const digits = Math.max(...across) < 10 ? 1 : 0
  return `${plain(Math.max(...across), digits)} by ${plain(Math.min(...across), digits)} km`
}

function notes(b) {
  const out = []
  if (b.error) out.push(b.error)
  if (b.phase === 'falling')
    out.push('It falls faster than a whole balloon can, so the prediction assumes that the envelope has torn or collapsed.')
  if (b.phase === 'floating' && b.mismatch > MISMATCH_M)
    out.push(`It flies about ${km(b.mismatch)} away from the height the model expects. Check its size, payload and launch method.`)
  const {members, landed} = b.next?.area || {}
  if (members && landed < 0.95 * members)
    out.push(`Only ${landed} of ${members} simulated flights landed, so the landing area is incomplete.`)
  return out
}

export function liveFlights(data, selected, choose) {
  return data.balloons
    .map((b, i) => {
      if (!b.next && !b.track) return null
      const flying = b.phase !== 'waiting',
        next = b.next?.series,
        flown = flying ? measuredTrack({measured: {lat: b.track.lat, lon: b.track.lon}}) : null
      return {
        label: b.name,
        color: colorFor(b, i),
        selected: i === selected,
        choose: () => choose(i),
        site: flown?.[0] || [next.lat[0], next.lon[0]],
        track: next ? next.lat.map((lat, k) => [lat, next.lon[k]]) : [],
        landing: b.next?.landing && [b.next.landing.lat, b.next.landing.lon],
        area: b.next?.area,
        flown,
        now: flying ? [b.last.lat, b.last.lon] : null,
        plan: flying && b.plan ? b.plan.series.lat.map((lat, k) => [lat, b.plan.series.lon[k]]) : null,
        trail: b.history.filter((x) => x.lat !== null).map((x) => [x.lat, x.lon]),
      }
    })
    .filter(Boolean)
}

export function liveCharts(data, selected) {
  const b = data.balloons[selected],
    color = colorFor(b, selected),
    flying = b.phase !== 'waiting',
    next = b.next?.series,
    plan = flying && b.plan?.series,
    real = flying && b.track
  const all = [next, plan, real].filter(Boolean)
  if (!all.length) return null
  const lines = (measured, key, scale) =>
    [
      plan && {label: 'Forecast alone', color: 'var(--balloon-more)', x: plan.time, y: scale(plan[key])},
      next && {label: 'Predicted', color, x: next.time, y: scale(next[key])},
      real && {label: 'Real', color: 'var(--ink)', x: real.time, y: measured},
    ].filter(Boolean)
  const same = (list) => list
  return {
    launch: b.launch,
    start: Math.min(...all.map((x) => x.time[0])),
    end: Math.max(...all.map((x) => x.time.at(-1))),
    panels: [
      {title: 'Altitude', unit: 'km', digits: 1, height: 125, zero: true, series: lines(real && inKm(real.alt), 'alt', inKm)},
      next && {title: 'Temperature from the model', unit: '\u00b0C', digits: 0, height: 155, series: temperatureSeries(next.time, next)},
      {title: 'Climb rate', unit: 'm/s', digits: 1, height: 85, zero: true, series: lines(real && climb(real.time, real.alt), 'climb', same)},
    ].filter(Boolean),
  }
}

// Where the selected balloon was or will be at the time in the charts.
export function livePath(data, selected) {
  const b = data.balloons[selected],
    real = b.phase !== 'waiting' && b.track,
    next = b.next?.series
  const join = (key) => [...(real ? real[key] : []), ...(next ? next[key].slice(real ? 1 : 0) : [])]
  return {time: join('time'), lat: join('lat'), lon: join('lon')}
}
