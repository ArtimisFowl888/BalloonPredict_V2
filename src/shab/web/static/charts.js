// Panels that share one time axis and one time cursor. The legend of each panel shows the values at
// the cursor, so nothing has to be read off the grid lines.

import {h, s} from './dom.js'
import {clock, day, duration, plain, stamp, zoneName, zoneOffset} from './format.js'

const LEFT = 46,
  RIGHT = 12,
  TOP = 8,
  AXIS = 32
const HOUR = 3600
const TIME_STEPS = [300, 600, 900, 1800, HOUR, 2 * HOUR, 3 * HOUR, 6 * HOUR, 12 * HOUR, 24 * HOUR, 48 * HOUR, 96 * HOUR]

export class TimeCharts {
  constructor(box, onmove) {
    this.box = box
    this.onmove = onmove
    this.at = null
    this.time = h('div', {
      class: 'time-readout',
      role: 'slider',
      tabindex: 0,
      'aria-label': 'Time shown in the charts and on the map',
      onkeydown: (e) => this.key(e),
    })
    this.holder = h('div', {class: 'panels', onpointermove: (e) => this.point(e), onpointerdown: (e) => this.point(e)})
    this.tools = h('div', {class: 'chart-tools'})
    box.replaceChildren(h('div', {class: 'charts-head'}, this.time, this.tools), this.holder)
    new ResizeObserver(() => {
      if (this.content && this.width !== this.holder.clientWidth) this.render()
    }).observe(this.holder)
  }

  // content: {panels, start, end, since}. With `since` (hours after launch) the axis is relative.
  // panels: {title, unit, digits, height, zero, series: [{label, color, kind, x, y, low, high, faint, unlisted}]}
  draw(content, at) {
    this.content = content
    this.at = at ?? Math.min(Math.max(this.at ?? content.start, content.start), content.end)
    this.render()
  }

  clear() {
    this.content = null
    this.holder.replaceChildren()
  }

  render() {
    const {panels, start, end} = this.content
    this.width = this.holder.clientWidth
    const inner = Math.max(this.width - LEFT - RIGHT, 50)
    this.toX = (t) => LEFT + ((t - start) / (end - start || 1)) * inner
    this.toTime = (x) => start + ((x - LEFT) / inner) * (end - start)
    this.drawn = panels.map((p, i) => this.panel(p, i === panels.length - 1))
    this.holder.replaceChildren(...this.drawn.map((d) => d.box))
    this.move(this.at)
  }

  panel(p, last) {
    const {toX} = this
    const values = p.series.flatMap((q) => (q.kind === 'band' ? [...q.low, ...q.high] : q.y)).filter((v) => v !== null)
    if (p.zero) values.push(0)
    const [low, high, step] = scale(values, p.height)
    const first = Math.ceil(low / step - 1e-9) * step
    const toY = (v) => TOP + ((high - v) / (high - low)) * (p.height - TOP - 4)
    const total = p.height + (last ? AXIS : 0)
    const svg = s('svg', {width: this.width, height: total, 'aria-hidden': true})
    for (let v = first; v <= high; v += step) {
      svg.append(
        s('line', {
          class: p.zero && Math.abs(v) < step / 1000 ? 'baseline' : 'grid',
          x1: LEFT,
          x2: this.width - RIGHT,
          y1: toY(v),
          y2: toY(v),
        }),
        s(
          'text',
          {class: 'tick', x: LEFT - 6, y: toY(v) + 4, 'text-anchor': 'end'},
          plain(v, String(step).split('.')[1]?.length ?? 0),
        ),
      )
    }
    for (const {t, text, date} of this.ticks()) {
      svg.append(s('line', {class: 'grid', x1: toX(t), x2: toX(t), y1: TOP, y2: p.height - 4}))
      const anchor = toX(t) > this.width - 18 ? 'end' : 'middle'
      if (last)
        svg.append(
          ...[
            [text, 11],
            [date, 25],
          ].map(([words, down]) => s('text', {class: 'tick', x: toX(t), y: p.height + down, 'text-anchor': anchor}, words)),
        )
    }
    for (const q of [...p.series].sort((a, b) => order(a) - order(b))) svg.append(mark(q, toX, toY))
    const line = s('line', {class: 'cursor', y1: TOP, y2: p.height - 4}),
      dots = s('g')
    svg.append(line, dots)
    const items = p.series.filter((q) => !q.unlisted).map((q) => ({q, value: h('b')}))
    const legend = h(
      'ul',
      {class: 'legend'},
      items.map(({q, value}) => h('li', {}, swatch(q), `${q.label} `, value)),
    )
    const box = h('figure', {}, h('figcaption', {}, h('span', {class: 'panel-title'}, `${p.title}, ${p.unit}`), legend), svg)
    return {box, p, toY, line, dots, items}
  }

  ticks() {
    const {start, end, since} = this.content
    const room = (this.width - LEFT - RIGHT) / 52
    const step = TIME_STEPS.find((d) => (end - start) / d <= room) || 192 * HOUR
    const shift = since ? 0 : zoneOffset(start)
    const out = []
    let seen = ''
    for (let t = Math.ceil((start + shift) / step) * step - shift; t <= end; t += step) {
      const date = since ? '' : day(t)
      out.push({t, text: since ? `${plain(t / HOUR, step < HOUR ? 1 : 0)} h` : clock(t), date: date === seen ? '' : date})
      seen = date
    }
    return out
  }

  move(t) {
    if (!this.content) return
    const {start, end, since, launch} = this.content
    this.at = Math.min(Math.max(t, start), end)
    const x = this.toX(this.at)
    for (const {p, toY, line, dots, items} of this.drawn) {
      line.setAttribute('x1', x)
      line.setAttribute('x2', x)
      dots.replaceChildren()
      for (const {q, value} of items) {
        if (q.kind === 'band') {
          const low = valueAt(q.x, q.low, this.at),
            high = valueAt(q.x, q.high, this.at)
          value.textContent = low === null ? '\u2013' : `${plain(low, p.digits)} to ${plain(high, p.digits)} ${p.unit}`
          continue
        }
        const v = valueAt(q.x, q.y, this.at)
        value.textContent = v === null ? '\u2013' : `${plain(v, p.digits)} ${p.unit}`
        if (v !== null) {
          const c = s('circle', {cx: x, cy: toY(v), r: 4, class: 'dot'})
          c.style.fill = q.color
          dots.append(c)
        }
      }
    }
    const after = since ? this.at : this.at - launch
    const text = since
      ? `${duration(after)} after launch`
      : `${stamp(this.at)} ${zoneName(this.at)}, ${after < 0 ? `${duration(-after)} before` : `${duration(after)} after`} launch`
    this.time.replaceChildren(h('b', {}, since ? text : text.split(', ')[0]), since ? '' : `, ${text.split(', ')[1]}`)
    for (const [key, value] of [
      ['valuemin', start],
      ['valuemax', end],
      ['valuenow', this.at],
    ])
      this.time.setAttribute(`aria-${key}`, Math.round(value))
    this.time.setAttribute(
      'aria-valuetext',
      `${text}. ${this.drawn.map(({items}) => items.map(({q, value}) => `${q.label} ${value.textContent}`).join(', ')).join('. ')}`,
    )
    this.onmove(this.at)
  }

  point(event) {
    if (!this.content) return
    const x = event.clientX - this.holder.getBoundingClientRect().left
    if (x >= LEFT - 12 && x <= this.width) this.move(this.toTime(x))
  }

  key(event) {
    if (!this.content) return
    const {start, end} = this.content
    const small = event.shiftKey ? HOUR : 300
    const to = {
      ArrowLeft: this.at - small,
      ArrowRight: this.at + small,
      PageDown: this.at - HOUR,
      PageUp: this.at + HOUR,
      Home: start,
      End: end,
    }[event.key]
    if (to === undefined) return
    event.preventDefault()
    this.move(to)
  }
}

const order = (q) => (q.faint ? 0 : q.kind === 'band' ? 1 : q.kind === 'dots' ? 3 : 2)

function swatch(q) {
  const shape =
    q.kind === 'band'
      ? s('rect', {x: 0, y: 1, width: 14, height: 8, rx: 2, class: 'band'})
      : q.kind === 'dots'
        ? s('g', {class: 'dots'}, s('circle', {cx: 3, cy: 5, r: 2}), s('circle', {cx: 10, cy: 5, r: 2}))
        : s('path', {d: 'M0 5H14', class: 'line'})
  shape.style.setProperty('--c', q.color)
  return s('svg', {width: 14, height: 10, 'aria-hidden': true}, shape)
}

function mark(q, toX, toY) {
  let node
  if (q.kind === 'band') {
    const upper = q.x.map((t, i) => `${toX(t).toFixed(1)} ${toY(q.high[i]).toFixed(1)}`)
    const lower = q.x.map((t, i) => `${toX(t).toFixed(1)} ${toY(q.low[i]).toFixed(1)}`).reverse()
    node = s('path', {class: 'band', d: `M${upper.join('L')}L${lower.join('L')}Z`})
  } else if (q.kind === 'dots') {
    node = s(
      'g',
      {class: 'dots'},
      thin(q.x, 160)
        .filter((i) => q.y[i] !== null)
        .map((i) => s('circle', {cx: toX(q.x[i]).toFixed(1), cy: toY(q.y[i]).toFixed(1), r: 1.8})),
    )
  } else {
    let d = '',
      pen = 'M'
    q.x.forEach((t, i) => {
      if (q.y[i] === null) {
        pen = 'M'
        return
      }
      d += `${pen}${toX(t).toFixed(1)} ${toY(q.y[i]).toFixed(1)}`
      pen = 'L'
    })
    node = s('path', {class: q.faint ? 'line faint' : 'line', d})
  }
  node.style.setProperty('--c', q.color)
  if (q.choose) node.addEventListener('click', q.choose)
  return node
}

const thin = (list, wanted) => {
  const every = Math.max(1, Math.ceil(list.length / wanted))
  return list.map((_, i) => i).filter((i) => i % every === 0)
}

// Straight line between the two samples around t; null outside the series.
export function valueAt(x, y, t) {
  const n = x.length
  if (!n || t < x[0] - 1 || t > x[n - 1] + 1) return null
  let a = 0,
    b = n - 1
  while (b - a > 1) {
    const m = (a + b) >> 1
    if (x[m] <= t) a = m
    else b = m
  }
  if (y[a] === null || y[b] === null) return y[a] ?? y[b]
  const w = Math.min(Math.max((t - x[a]) / (x[b] - x[a] || 1), 0), 1)
  return y[a] + w * (y[b] - y[a])
}

function scale(values, height) {
  let low = Infinity,
    high = -Infinity
  for (const v of values) {
    if (v < low) low = v
    if (v > high) high = v
  }
  if (low > high) [low, high] = [0, 1]
  if (high - low < 1e-6) high = low + 1
  const rough = (high - low) / Math.max(2, height / 38),
    size = 10 ** Math.floor(Math.log10(rough))
  const step = [1, 2, 2.5, 5, 10].map((k) => k * size).find((d) => d >= rough)
  const room = 0.04 * (high - low) // so that a flat line does not touch the frame
  return [low === 0 ? 0 : low - room, high + room, step]
}
