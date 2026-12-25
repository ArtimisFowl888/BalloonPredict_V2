// Numbers and times as people read them. Every number leaves here with its unit.

const NONE = '\u2013'
const HERE = Intl.DateTimeFormat().resolvedOptions().timeZone
let zone = 'UTC'
const formats = new Map()

export function setZone(local) {
  zone = local ? HERE : 'UTC'
}

function format(options, timeZone = zone) {
  const key = JSON.stringify([options, timeZone])
  if (!formats.has(key)) formats.set(key, new Intl.DateTimeFormat('en-GB', {hourCycle: 'h23', timeZone, ...options}))
  return formats.get(key)
}

export const epoch = (text) => Date.parse(text) / 1000
export const clock = (t) => format({hour: '2-digit', minute: '2-digit'}).format(t * 1000)
export const day = (t) => format({day: 'numeric', month: 'short'}).format(t * 1000)
export const longDay = (t) => format({weekday: 'short', day: 'numeric', month: 'short', year: 'numeric'}).format(t * 1000)
export const stamp = (t) => `${day(t)} ${clock(t)}`
export const zoneName = (t) => (zone === 'UTC' ? 'UTC' : localZone(t))

// "MDT" in America and "CEST" in Europe; each needs its own locale to come out as letters.
export function localZone(t) {
  const [us, eu] = ['en-US', 'en-GB'].map(
    (locale) =>
      new Intl.DateTimeFormat(locale, {timeZone: HERE, timeZoneName: 'short'})
        .formatToParts(t * 1000)
        .find((p) => p.type === 'timeZoneName').value,
  )
  return /\d/.test(us) ? eu : us
}

export const localStamp = (t) =>
  `${format({day: 'numeric', month: 'short'}, HERE).format(t * 1000)} ${format({hour: '2-digit', minute: '2-digit'}, HERE).format(t * 1000)}`
export const zoneOffset = (t) => (zone === 'UTC' ? 0 : -60 * new Date(t * 1000).getTimezoneOffset())

export const missing = (v) => v === null || v === undefined || Number.isNaN(v)
export const plain = (v, digits = 0) =>
  missing(v)
    ? NONE
    : Number(v)
        .toFixed(digits)
        .replace(/^-(0(?:\.0+)?)$/, '$1')
        .replace('-', '\u2212')
const withUnit = (v, digits, unit) => (missing(v) ? NONE : `${plain(v, digits)} ${unit}`)
export const km = (m, digits = 1) => withUnit(missing(m) ? null : m / 1000, digits, 'km')
export const degC = (v, digits = 0) => withUnit(v, digits, '\u00b0C')
export const speed = (v) => withUnit(v, 2, 'm/s')
export const place = (lat, lon) => `${lat.toFixed(4)}, ${lon.toFixed(4)}` // plain hyphens, so it can be pasted into a map

export function duration(seconds) {
  const minutes = Math.round(Math.abs(seconds) / 60)
  const text = minutes >= 60 ? `${Math.floor(minutes / 60)} h ${minutes % 60} min` : `${minutes} min`
  return seconds < 0 ? `\u2212${text}` : text
}

export function age(seconds) {
  if (seconds < 3600) return 'less than an hour old'
  if (seconds < 48 * 3600) return `${Math.round(seconds / 3600)} hours old`
  return `${Math.round(seconds / 86400)} days old`
}

const POINTS = ['N', 'NE', 'E', 'SE', 'S', 'SW', 'W', 'NW']

export const bearing = (east, north) => POINTS[Math.round((((Math.atan2(east, north) * 180) / Math.PI + 360) % 360) / 45) % 8]

// Distance and compass direction, for sending a car: "76 km W".
export function away([lat1, lon1], [lat2, lon2]) {
  const r = Math.PI / 180
  const a =
    Math.sin(((lat2 - lat1) * r) / 2) ** 2 + Math.cos(lat1 * r) * Math.cos(lat2 * r) * Math.sin(((lon2 - lon1) * r) / 2) ** 2
  const distance = 2 * 6371 * Math.asin(Math.sqrt(a))
  const bearing =
    Math.atan2(
      Math.sin((lon2 - lon1) * r) * Math.cos(lat2 * r),
      Math.cos(lat1 * r) * Math.sin(lat2 * r) - Math.sin(lat1 * r) * Math.cos(lat2 * r) * Math.cos((lon2 - lon1) * r),
    ) / r
  return `${distance.toFixed(distance < 10 ? 1 : 0)} km ${POINTS[Math.round(((bearing + 360) % 360) / 45) % 8]}`
}

const UNITS = {'-': '', x: '\u00d7', deg: '\u00b0', 'W/m2': 'W/m\u00b2', 'J/kg/K': 'J/kg/K'}
export const unitText = (unit) => UNITS[unit] ?? unit
export const words = (name) => {
  const text = name.replaceAll('_', ' ').replace(' ir ', ' infrared ').replace(' cp', ' heat capacity')
  return text[0].toUpperCase() + text.slice(1)
}
