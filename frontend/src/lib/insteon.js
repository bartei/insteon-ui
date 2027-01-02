// Human-friendly translation of Insteon link-record bytes.
// The whole point of this app: users never touch raw bytes.

// data2 (ramp rate) — curated durations mapped to their byte value.
export const RAMP_OPTIONS = [
  { label: 'Instant', value: 31 },
  { label: '0.5 s', value: 28 },
  { label: '2 s', value: 26 },
  { label: '6.5 s', value: 22 },
  { label: '19 s', value: 18 },
  { label: '1 min', value: 12 },
  { label: '4.5 min', value: 4 },
  { label: '9 min', value: 0 },
]

export function rampLabel(v) {
  const o = RAMP_OPTIONS.find((x) => x.value === v)
  if (o) return o.label
  // a raw byte between the curated stops: show the nearest one, marked approximate
  if (typeof v !== 'number') return `${v}`
  return `≈ ${RAMP_OPTIONS.find((x) => x.value === nearestRamp(v)).label}`
}
export function nearestRamp(v) {
  return RAMP_OPTIONS.reduce((best, o) =>
    Math.abs(o.value - v) < Math.abs(best.value - v) ? o : best,
  ).value
}

// data1 (on-level) — byte 0..255 shown as a brightness percentage.
export function levelToPct(b) {
  return Math.round((b / 255) * 100)
}
export function pctToLevel(p) {
  return Math.round((p / 100) * 255)
}

// LED brightness (status LEDs / keypad backlight): the device scale 0..127 shown
// linearly as 0..100 %. See docs/device_settings_design.md.
export const LED_MIN = 0
export const LED_MAX = 0x7f
export function ledToPct(v) {
  return Math.round((Math.min(LED_MAX, Math.max(LED_MIN, v)) * 100) / LED_MAX)
}
export function pctToLed(p) {
  return Math.round((Math.min(100, Math.max(0, p)) * LED_MAX) / 100)
}
// models with LEDs whose brightness can be set (switches, dimmers, keypads)
export function hasLeds(model) {
  return ['2477D', '2477S', '2487S'].includes(model)
}

// data3 (button / local component) — mostly relevant for keypads.
export const BUTTONS = [
  { label: 'Load / main', value: 1 },
  { label: 'Button A', value: 3 },
  { label: 'Button B', value: 4 },
  { label: 'Button C', value: 5 },
  { label: 'Button D', value: 6 },
]

// Keypad button rows (short labels for graph nodes).
export const KEYPAD_BUTTONS = [
  { value: 1, label: 'Load' },
  { value: 3, label: 'A' },
  { value: 4, label: 'B' },
  { value: 5, label: 'C' },
  { value: 6, label: 'D' },
]

export function isKeypad(model) {
  return model === '2487S'
}

// Handle id encodes the local component. Keypads get a per-button handle when the
// group maps to a button; everything else uses the generic 'in'/'out' handle.
export function handleId(dir, keypad, group) {
  return keypad && KEYPAD_BUTTONS.some((b) => b.value === group) ? `${dir}-${group}` : dir
}

export function parseGroup(handle) {
  const n = Number((handle || '').split('-')[1])
  return Number.isFinite(n) ? n : 1
}

export function parseButton(handle) {
  const n = Number((handle || '').split('-')[1])
  return Number.isFinite(n) ? n : 1
}
export function buttonLabel(v) {
  const o = BUTTONS.find((x) => x.value === v)
  return o ? o.label : `button ${v}`
}

// A one-line, byte-free description of what a record does.
export function describeRecord(rec) {
  if (rec.is_controller) return `controls · scene ${rec.group}`
  const parts = [`turns on to ${levelToPct(rec.data[0])}%`, `over ${rampLabel(rec.data[1])}`]
  if (rec.data[2] && rec.data[2] !== 1) parts.push(`(${buttonLabel(rec.data[2])})`)
  return parts.join(' ')
}

// Icon per device: product first (more specific), then functional model.
const DEVICE_ICONS = {
  '2442-222': 'tune',
  '2474D': 'cable',
  '2474DWH': 'cable',
  '2456D3': 'emoji_objects',
  '2457D2': 'emoji_objects',
  '2334-232': 'dialpad',
  '2487S': 'dialpad',
  '2477S': 'toggle_on',
  '2477D': 'lightbulb',
  '2413U': 'router',
  '2448A7': 'router',
  modem: 'router',
}
export function deviceIcon(product, model) {
  return DEVICE_ICONS[product] || DEVICE_ICONS[model] || 'device_hub'
}

// Raw slot editor: the rows after a write, with the changes that weren't written put
// back, so that "Write again" has something to write.
export function keepUnwritten(rows, edited, failed) {
  const left = new Map(edited.filter((r) => failed.includes(r.offset)).map((r) => [r.offset, r]))
  return rows.map((r) => left.get(r.offset) || r)
}
