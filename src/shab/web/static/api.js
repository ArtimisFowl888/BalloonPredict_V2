// Talk to the shab server. Every failure becomes an Error whose message can be shown as it is.

export async function call(path, {json, text, form, blob} = {}) {
  const options = {}
  if (json !== undefined)
    Object.assign(options, {method: 'POST', body: JSON.stringify(json), headers: {'Content-Type': 'application/json'}})
  if (text !== undefined) Object.assign(options, {method: 'POST', body: text, headers: {'Content-Type': 'application/toml'}})
  if (form) Object.assign(options, {method: 'POST', body: form})
  let reply
  try {
    reply = await fetch(path, options)
  } catch {
    throw new Error('The shab server does not answer. Check that "shab serve" is still running.')
  }
  if (!reply.ok) {
    const problem = await reply.json().catch(() => ({}))
    throw new Error(problem.detail || `The server answered with error ${reply.status}.`)
  }
  return blob ? reply.blob() : reply.json()
}

export function save(blob, name) {
  const link = document.createElement('a')
  link.href = URL.createObjectURL(blob)
  link.download = name
  link.click()
  setTimeout(() => URL.revokeObjectURL(link.href), 10_000)
}
