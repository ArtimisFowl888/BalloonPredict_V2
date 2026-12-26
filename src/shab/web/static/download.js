// The download dialog: what to fetch, from where, how much data that is, and how far it is.

import {call} from './api.js'
import {$, choice, field, h, number} from './dom.js'
import {epoch, plain} from './format.js'
import {changed, emit, state} from './state.js'

let order, timer

export function openDownload() {
  const {balloon: list, simulation} = state.mission
  const launches = list.map((b) => epoch(b.launch)),
    first = Math.min(...launches)
  const mean = (key) => Number((list.reduce((sum, b) => sum + b[key], 0) / list.length).toFixed(3))
  const days = state.mode === 'outlook' ? state.options.days - 1 : 0
  order = {
    lat: mean('lat'),
    lon: mean('lon'),
    start: new Date(first * 1000).toISOString().slice(0, 16),
    hours: Math.ceil((Math.max(...launches) - first) / 3600 + simulation.hours + 24 * days),
    half_width: 12,
    step_hours: days ? 3 : 1,
    source: 'nomads',
  }
  draw()
  $('download').showModal()
  poll()
}

// One time step is about 100 MB of whole-globe fields on AWS, and 0.8 MB for 16 by 16 degrees on NOMADS.
function size(source) {
  const steps = order.hours / order.step_hours + 2
  const MB = steps * (source === 'aws' ? 97 : 0.85 * (order.half_width / 8) ** 2)
  return MB > 950 ? `${plain(MB / 1000, 1)} GB` : `${plain(Math.max(MB, 5), 0)} MB`
}

function draw() {
  const sizes = {}
  const refresh = () => {
    for (const key of ['nomads', 'aws']) sizes[key].textContent = `about ${size(key)}`
  }
  const reach = () => `Reaches ${plain(order.half_width * 111)} km north and south of the site.`
  const area = field({
    label: 'Area on each side',
    unit: '\u00b0',
    value: order.half_width,
    read: number(1, 30),
    hint: reach(),
    change: (v) => {
      set('half_width')(v)
      area.setHint(reach())
    },
  })
  const tooOld = Date.now() - Date.parse(`${order.start}Z`) > 10 * 86_400_000
  const advice =
    order.source === 'aws'
      ? ['bad', 'This moves a lot of data. Make sure the connection can carry it.']
      : tooOld
        ? ['bad', 'This start is more than 10 days ago, so NOMADS no longer has it. Only the AWS archive does.']
        : ['note', 'If NOMADS cannot deliver, the download stops with a message. It never switches to AWS by itself.']
  const set = (key) => (v) => {
    order[key] = v
    refresh()
  }
  const source = (key, title, text) => {
    sizes[key] = h('b')
    return h(
      'label',
      {class: 'source'},
      h('input', {
        type: 'radio',
        name: 'source',
        value: key,
        checked: order.source === key,
        onchange: () => {
          order.source = key
          draw()
        },
      }),
      h('span', {}, h('strong', {}, title, ', '), sizes[key], h('small', {class: 'hint'}, text)),
    )
  }
  $('download').replaceChildren(
    h(
      'form',
      {method: 'dialog', novalidate: true},
      h('h2', {id: 'download-title'}, 'Download a GFS forecast'),
      h(
        'div',
        {class: 'grid'},
        field({label: 'Latitude', unit: '\u00b0', value: order.lat, read: number(-90, 90), change: set('lat')}),
        field({label: 'Longitude', unit: '\u00b0', value: order.lon, read: number(-180, 360), change: set('lon')}),
        field({label: 'From', unit: 'UTC', value: order.start.replace('T', ' '), change: set('start'), read: readStart}),
        field({label: 'Length', unit: 'h', value: order.hours, read: number(1, 384), change: set('hours')}),
        area,
        choice({
          label: 'Time steps',
          value: String(order.step_hours),
          options: [
            ['1', 'every hour'],
            ['3', 'every 3 hours, a third of the data'],
          ],
          change: (v) => set('step_hours')(Number(v)),
        }),
      ),
      h(
        'fieldset',
        {},
        h('legend', {}, 'Where from'),
        source('nomads', 'NOMADS', 'NOAA\u2019s server sends only the area around the launch site. It keeps the last 10 days.'),
        source(
          'aws',
          'AWS archive',
          'For flights back to 2021. It only has whole-globe fields: a day with hourly steps moves about 1.4 to 2.4 GB. Do not use it on a phone link.',
        ),
      ),
      h('p', {class: `verdict ${advice[0]}`}, advice[1]),
      h('div', {id: 'download-progress', 'aria-live': 'polite'}),
      h(
        'div',
        {class: 'buttons end'},
        h('button', {type: 'submit'}, 'Close'),
        h('button', {type: 'button', id: 'download-go', class: 'primary', onclick: start}, 'Start download'),
      ),
    ),
  )
  refresh()
  show(last)
}

function readStart(text) {
  const match = /^(\d{4}-\d{2}-\d{2})[ T](\d{2}:\d{2})$/.exec(text)
  if (!match || Number.isNaN(Date.parse(`${match[1]}T${match[2]}Z`))) throw new Error('Write it like 2026-06-21 14:00.')
  return `${match[1]}T${match[2]}`
}

async function start() {
  const wrong = $('download').querySelector('[aria-invalid]')
  if (wrong) {
    wrong.focus()
    return
  }
  try {
    show(await call('api/download', {json: order}))
    poll()
  } catch (problem) {
    $('download-progress').replaceChildren(h('p', {class: 'verdict bad'}, problem.message))
  }
}

let last = {state: 'idle'}
let watched = false // whether this page saw the job running; the outcome of an older one is no news

async function poll() {
  clearTimeout(timer)
  let job
  try {
    job = await call('api/download')
  } catch {
    timer = setTimeout(poll, 3000)
    return
  }
  const finished = last.state === 'running' && job.state === 'done'
  show(job)
  if (job.state === 'running') timer = setTimeout(poll, 700)
  if (finished) {
    state.forecasts = await call('api/forecasts')
    state.mission.forecast.file = job.file
    emit('forecasts')
    changed()
  }
}

// Pick up a download that was running before the page was reloaded.
export const resume = poll

function show(job) {
  last = job
  watched ||= job.state === 'running'
  if (watched) emit('downloading', job)
  const box = $('download-progress')
  if (!box) return
  $('download-go').disabled = job.state === 'running'
  const {done, total, message} = job
  const lines = {
    idle: [],
    running: [
      h('progress', total > 1 ? {max: total, value: done} : {}),
      h('p', {}, `${message}${total > 1 ? ` (part ${done} of ${total})` : ''}`),
      h(
        'button',
        {type: 'button', disabled: job.stopping, onclick: async () => show(await call('api/download/stop', {json: {}}))},
        job.stopping ? 'Stopping after this part' : 'Stop',
      ),
    ],
    done: [h('p', {class: 'verdict ok'}, `${message}. It is now selected.`)],
    failed: [h('p', {class: 'verdict bad'}, message)],
    stopped: [h('p', {class: 'verdict note'}, message)],
  }
  box.replaceChildren(...(watched ? lines[job.state] : []))
}
