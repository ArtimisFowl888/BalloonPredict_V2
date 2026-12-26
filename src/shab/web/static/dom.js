// Build page elements. Text always goes in as text nodes, so names from files cannot become markup.

function build(node, props, children) {
  for (const [key, value] of Object.entries(props || {})) {
    if (value === undefined || value === null || value === false) continue
    if (key.startsWith('on')) node.addEventListener(key.slice(2), value)
    else if (key === 'value') node.value = value
    else node.setAttribute(key, value === true ? '' : value)
  }
  node.append(...present(children))
  return node
}

const present = (children) => children.flat().filter((c) => c !== null && c !== undefined && c !== false)

export const h = (tag, props, ...children) => build(document.createElement(tag), props, children)
export const s = (tag, props, ...children) => build(document.createElementNS('http://www.w3.org/2000/svg', tag), props, children)
export const fill = (node, ...children) => node.replaceChildren(...present(children))
export const $ = (id) => document.getElementById(id)

let ids = 0

// A labelled input. `read` turns the text into a value or throws an Error that says what is expected.
// The caller only ever hears about valid values; an invalid one stays visible with its message.
export function field({label, value, unit, hint, read = (text) => text, change, wide, type = 'text', ...props}) {
  const id = `f${++ids}`
  const note = h('small', {id: `${id}-note`, class: 'hint'}, hint || '')
  const input = h('input', {
    id,
    type,
    value: value ?? '',
    'aria-describedby': `${id}-note`,
    inputmode: read.numeric ? 'decimal' : undefined,
    ...props,
    oninput() {
      try {
        const result = read(input.value.trim())
        input.removeAttribute('aria-invalid')
        note.textContent = hint || ''
        change(result)
      } catch (problem) {
        input.setAttribute('aria-invalid', 'true')
        note.textContent = problem.message
      }
    },
  })
  const box = h(
    'div',
    {class: wide ? 'field wide' : 'field'},
    h('label', {for: id}, label),
    h('span', {class: 'input'}, input, unit ? h('span', {class: 'unit'}, unit) : null),
    note,
  )
  box.setHint = (text) => {
    hint = text
    if (!input.hasAttribute('aria-invalid')) note.textContent = text
  }
  return box
}

export function choice({label, value, options, change, hint, wide}) {
  const id = `f${++ids}`
  return h(
    'div',
    {class: wide ? 'field wide' : 'field'},
    h('label', {for: id}, label),
    h(
      'select',
      {id, onchange: (e) => change(e.target.value)},
      options.map(([key, text]) => h('option', {value: key, selected: key === value}, text)),
    ),
    hint ? h('small', {class: 'hint'}, hint) : null,
  )
}

export function number(low = -Infinity, high = Infinity, optional = false) {
  const read = (text) => {
    if (!text && optional) return null
    const value = Number(text.replace('\u2212', '-'))
    if (!text || !Number.isFinite(value)) throw new Error('Enter a number.')
    if (value < low || value > high) {
      throw new Error(
        high === Infinity ? `At least ${low}.` : low === -Infinity ? `At most ${high}.` : `Between ${low} and ${high}.`,
      )
    }
    return value
  }
  read.numeric = true
  return read
}

export async function copy(text, button) {
  try {
    await navigator.clipboard.writeText(text)
  } catch {
    // browsers only offer the clipboard on localhost and https
    const area = h('textarea', {class: 'offscreen'}, text)
    document.body.append(area)
    area.select()
    document.execCommand('copy')
    area.remove()
  }
  const before = button.textContent
  button.textContent = 'Copied'
  setTimeout(() => {
    button.textContent = before
  }, 1200)
}
