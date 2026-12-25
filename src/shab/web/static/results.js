// What a run found: the table, the charts and the map for plans, days and values.

import {copy, h} from './dom.js'
import {away, degC, epoch, km, longDay, day, place, plain, speed, stamp, unitText, words, zoneName, clock} from './format.js'
import {colorOf, spec, state} from './state.js'

const RAMP = 10
export const TEMPERATURES = {
  T_surface: {label: 'Surface average', color: 'var(--surface-temp)'},
  T_internal: {label: 'Internal air', color: 'var(--internal-temp)'},
  T_skin_hot: {label: 'Sunlit spot', color: 'var(--hot-temp)'},
  T_skin_cool: {label: 'Shaded side', color: 'var(--cool-temp)'},
  T_air: {label: 'Outside air', color: 'var(--air-temp)'},
}

// Colour belongs to the balloon in a plan. Days and values are ordered, so they get one hue from light to dark.
export function colorFlights(data, mode) {
  const variants = [...new Set(data.flights.map((f) => f.variant))]
  for (const f of data.flights) {
    const at = variants.indexOf(f.variant)
    const balloon = state.mission.balloon.find((b) => b.name === f.balloon)
    f.color =
      mode === 'plan'
        ? colorOf(balloon?._slot ?? 99)
        : `var(--ramp-${variants.length < 2 ? 6 : 1 + Math.round((at * (RAMP - 1)) / (variants.length - 1))})`
    f.tag = mode === 'plan' ? f.name : variantText(f, mode)
    f.label = mode === 'plan' || new Set(data.flights.map((g) => g.balloon)).size === 1 ? f.tag : `${f.balloon} ${f.tag}`
  }
}

function variantText(f, mode) {
  if (mode === 'outlook') return day(f.launch)
  return `${f.variant} ${unitText(spec(state.options.sweepShown || state.options.sweepName).unit)}`.trim()
}

// ----------------------------------------------------------------- table

export function resultTable(data, mode, selected, choose) {
  const several = new Set(data.flights.map((f) => f.balloon)).size > 1
  const variant = {outlook: 'Launch day', sweep: words(state.options.sweepShown || state.options.sweepName)}[mode]
  const columns = [
    mode === 'plan' || several ? 'Balloon' : null,
    variant,
    several && mode !== 'plan' ? null : 'Launch',
    'Climb rate',
    'Float altitude',
    'Internal air, float',
    'Surface, float',
    'Descent starts',
    'Landing',
    'Landing site',
  ].filter(Boolean)
  const body = data.flights.map((f, i) =>
    h(
      'tr',
      {class: i === selected ? 'selected' : '', onclick: () => choose(i)},
      cells(f, mode, several, i === selected, () => choose(i)).map((c, k) =>
        h(k ? 'td' : 'th', {'data-label': columns[k], scope: k ? null : 'row'}, c),
      ),
    ),
  )
  return h(
    'div',
    {class: 'table-scroll', tabindex: 0, role: 'group', 'aria-label': 'Results table'},
    h(
      'table',
      {class: 'results'},
      h(
        'thead',
        {},
        h(
          'tr',
          {},
          columns.map((c) => h('th', {scope: 'col'}, c)),
        ),
      ),
      h('tbody', {}, body),
    ),
  )
}

function cells(f, mode, several, selected, choose) {
  const {summary: s, area} = f
  const down = s.landing
  const pair = (main, sub) => [h('span', {class: 'main'}, main), sub ? h('span', {class: 'sub'}, sub) : null]
  const swatch = h('i', {class: 'swatch'})
  swatch.style.background = f.color
  const count = area.members ? h('span', {class: 'sub'}, `${area.landed} of ${area.members} landed`) : null
  const pick = (text) => [
    h(
      'button',
      {
        type: 'button',
        class: 'pick',
        title: text,
        'aria-pressed': String(selected),
        onclick: (e) => {
          e.stopPropagation()
          choose()
        },
      },
      swatch,
      h('span', {}, text),
    ),
    count,
  ]
  const first =
    mode === 'plan'
      ? [pick(f.balloon)]
      : several
        ? [pair(f.balloon, `${clock(f.launch)} ${zoneName(f.launch)}`), pick(f.tag)]
        : [pick(f.tag)]
  const range = area.float_alt && area.landed > 1 ? `${plain(area.float_alt.p10 / 1000, 1)} to ${km(area.float_alt.p90)}` : ''
  return [
    ...first,
    ...(several && mode !== 'plan'
      ? []
      : [pair(clock(f.launch) + ` ${zoneName(f.launch)}`, mode === 'outlook' ? '' : day(f.launch))]),
    pair(speed(s.ascent_rate)),
    pair(km(s.float_alt), range),
    pair(degC(s.float_T_internal_C)),
    pair(degC(s.float_T_surface_C)),
    s.descent_start
      ? pair(clock(epoch(s.descent_start)) + ` ${zoneName(epoch(s.descent_start))}`, day(epoch(s.descent_start)))
      : pair('\u2013'),
    down
      ? pair(
          `${clock(epoch(down.time))} ${zoneName(epoch(down.time))}`,
          `${day(epoch(down.time))}${area.time ? `, ${clock(epoch(area.time.p10))} to ${clock(epoch(area.time.p90))}` : ''}`,
        )
      : [h('span', {}, sentence(s.status))],
    down ? site(f, down) : pair('\u2013'),
  ]
}

const sentence = (text) => text[0].toUpperCase() + text.slice(1)

function site(f, down) {
  const text = place(down.lat, down.lon)
  const button = h(
    'button',
    {
      type: 'button',
      class: 'link',
      'aria-label': `Copy the landing coordinates of ${f.label}`,
      onclick: (e) => {
        e.stopPropagation()
        copy(text, button)
      },
    },
    'Copy',
  )
  return [h('span', {class: 'main'}, text), h('span', {class: 'sub'}, `${away(f.site, [down.lat, down.lon])} of launch `, button)]
}

// Why members did not land, so that a landing area drawn from few of them is not trusted blindly.
export function warnings(data) {
  const out = []
  for (const f of data.flights) {
    const {area} = f
    const others = Object.entries(area.status || {}).filter(([text]) => text !== 'landed')
    if (area.members && area.landed < 0.95 * area.members) {
      const why = others.map(([text, n]) => `${n} ${text}`).join(', ')
      out.push(
        area.landed
          ? `${f.label}: only ${area.landed} of ${area.members} simulated flights landed (${why}), so the landing area is incomplete.`
          : `${f.label}: none of the ${area.members} simulated flights landed (${why}).`,
      )
    }
  }
  return out
}

// ----------------------------------------------------------------- charts and map

export const span = (f, since) => {
  const x = times(f, since)
  return [x[0], x.at(-1)]
}
const times = (f, since) => (since ? f.series.time.map((t) => t - f.launch) : f.series.time)

// The middle of the float, where the headline temperatures hold.
export function restingTime(f, since) {
  const {float_start: a, descent_start: b} = f.summary
  const [start, end] = span(f, since)
  return a && b ? (epoch(a) + epoch(b)) / 2 - (since ? f.launch : 0) : (start + end) / 2
}

export function chartContent(data, selected, since, choose) {
  const f = data.flights[selected],
    x = times(f, since),
    {series} = f
  const others = data.flights.filter((g) => g !== f)
  return {
    since,
    launch: f.launch,
    start: Math.min(...data.flights.map((g) => span(g, since)[0])),
    end: Math.max(...data.flights.map((g) => span(g, since)[1])),
    panels: [
      {
        title: 'Altitude',
        unit: 'km',
        digits: 1,
        height: 125,
        zero: true,
        series: [
          {label: f.label, color: f.color, x, y: inKm(series.alt)},
          ...others.map((g) => ({
            label: g.label,
            color: g.color,
            x: times(g, since),
            y: inKm(g.series.alt),
            faint: true,
            unlisted: true,
            choose: () => choose(data.flights.indexOf(g)),
          })),
        ],
      },
      {title: 'Temperature', unit: '\u00b0C', digits: 0, height: 155, series: temperatureSeries(x, series)},
      {
        title: 'Climb rate',
        unit: 'm/s',
        digits: 1,
        height: 85,
        zero: true,
        series: [{label: f.label, color: f.color, x, y: series.climb}],
      },
    ],
  }
}

export const inKm = (list) => list.map((v) => (v === null ? null : v / 1000))

export function temperatureSeries(x, series) {
  const line = (key) => ({...TEMPERATURES[key], x, y: series[key]})
  return [
    line('T_surface'),
    {
      label: 'Shaded side to sunlit spot',
      color: TEMPERATURES.T_surface.color,
      kind: 'band',
      x,
      low: series.T_skin_cool,
      high: series.T_skin_hot,
    },
    line('T_internal'),
    line('T_air'),
  ]
}

export function mapFlights(data, selected, choose) {
  return data.flights.map((f, i) => ({
    label: f.label,
    color: f.color,
    selected: i === selected,
    site: f.site,
    area: i === selected || data.flights.length <= 4 ? f.area : null,
    choose: () => choose(i),
    track: f.series.lat.map((lat, k) => [lat, f.series.lon[k]]),
    landing: f.summary.landing && [f.summary.landing.lat, f.summary.landing.lon],
  }))
}

// ----------------------------------------------------------------- the same values as a table

const HEAD = [
  'Time',
  'Altitude',
  'Climb rate',
  'Surface average',
  'Sunlit spot',
  'Shaded side',
  'Internal air',
  'Outside air',
  'Position',
]

export function valuesTable(f) {
  const box = h(
    'details',
    {
      class: 'values',
      ontoggle: () => {
        if (box.open && box.children.length === 1) box.append(fill())
      },
    },
    h('summary', {}, `Values of ${f.label} every half hour`),
  )
  function fill() {
    const {series: s} = f,
      rows = []
    let next = f.launch
    s.time.forEach((t, i) => {
      if (t < next && i !== s.time.length - 1) return
      next = t + 1800 - (t - next)
      rows.push([
        `${stamp(t)} ${zoneName(t)}`,
        km(s.alt[i]),
        speed(s.climb[i]),
        ...['T_surface', 'T_skin_hot', 'T_skin_cool', 'T_internal', 'T_air'].map((k) => degC(s[k][i])),
        place(s.lat[i], s.lon[i]),
      ])
    })
    return h(
      'div',
      {class: 'table-scroll', tabindex: 0, role: 'group', 'aria-label': 'Values over time'},
      h(
        'table',
        {},
        h('caption', {}, longDay(f.launch)),
        h(
          'thead',
          {},
          h(
            'tr',
            {},
            HEAD.map((c) => h('th', {scope: 'col'}, c)),
          ),
        ),
        h(
          'tbody',
          {},
          rows.map((r) =>
            h(
              'tr',
              {},
              r.map((c) => h('td', {}, c)),
            ),
          ),
        ),
      ),
    )
  }
  return box
}
