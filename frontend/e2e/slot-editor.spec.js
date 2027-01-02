// Raw slot editor in the ALDB diagnostic dialog (docs/aldb_editor_design.md).
import { test, expect } from '@playwright/test'
import { mockApi, house } from './mock.js'

let pageErrors
test.beforeEach(async ({ page }) => {
  pageErrors = []
  page.on('pageerror', (e) => pageErrors.push(String(e)))
  await mockApi(page)
})
test.afterEach(() => expect(pageErrors, 'no uncaught errors in the page').toEqual([]))

const DEVICE = 'Kitchen Sink'
const hub = house.devices.find((d) => d.model === '2413U')
const other = house.devices.find((d) => d.name === 'Kitchen Keypad')

const slot = (offset, type, group, addr, data) => ({
  offset, type, group, addr, data, source: 'cache',
  in_use: !!(type & 0x80), controller: !!(type & 0x40), high_water: !!(type & 0x02),
})

// The device's slots, answered and changed like the backend does it. The first write
// stops after one slot, as if the device didn't confirm the next one.
async function mockSlots(page) {
  let rows = [
    slot('0x0fff', 0xE2, 1, hub.address, [0, 0, 1]),
    slot('0x0ff7', 0x22, 0, '00.00.00', [0, 0, 0]),
    slot('0x0fef', 0xA2, 3, other.address, [255, 28, 1]),
    slot('0x0fe7', 0x00, 0, '00.00.00', [0, 0, 0]),
  ]
  const writes = []
  await page.route('**/api/system/status', (route) => route.fulfill({
    json: { connected: true, hub_kind: 'sim', devices: house.devices.length, read_only: false } }))
  await page.route('**/api/aldb/read/device/*', (route) => route.fulfill({ json: { ok: true, detail: {} } }))
  await page.route('**/api/devices/*/aldb/rows', (route) => route.fulfill({
    json: { device: DEVICE, loaded: true, complete: true, count: rows.length, stop_offset: '0x0fe7', rows } }))
  await page.route('**/api/devices/*/aldb/slots', (route) => {
    const { slots } = route.request().postDataJSON()
    const written = writes.length ? slots : slots.slice(0, 1)
    const failed = slots.slice(written.length).map((s) => s.offset)
    writes.push(slots.map((s) => s.offset))
    rows = rows.map((r) => {
      const s = written.find((w) => w.offset === r.offset)
      return s ? slot(s.offset, s.type, s.group, s.addr, s.data) : r
    })
    return route.fulfill({ json: { ok: !failed.length,
      detail: { name: DEVICE, written: written.length, expected: slots.length, failed } } })
  })
  return { writes, groups: () => rows.map((r) => r.group) }
}

test('a slot that was not written stays in the editor and can be written again', async ({ page }) => {
  const device = await mockSlots(page)
  await page.goto(`/links?device=${encodeURIComponent(DEVICE)}`)
  await page.getByRole('button').filter({ hasText: 'biotech' }).click()

  const dialog = page.getByRole('dialog')
  const row = (offset) => dialog.getByRole('row').filter({ hasText: offset })
  const write = dialog.getByRole('button', { name: /Write \d+ change/ })
  await expect(write).toBeDisabled()
  // close the gap: the link trades places with the free slot
  await row('0x0fef').locator('.drag-handle').dragTo(row('0x0ff7'))
  await expect(write).toContainText('Write 2 change(s)')

  await write.click()
  await expect(page.getByText('Wrote 1/2; 1 slot(s) failed (0x0fef)')).toBeVisible()
  await expect(write).toContainText('Write 1 change(s)')
  await expect(row('0x0ff7')).toContainText(other.name)
  await expect(row('0x0ff7')).not.toHaveClass(/row-changed/)
  await expect(row('0x0fef')).not.toContainText(other.name) // still the free slot, not reloaded
  await expect(row('0x0fef')).toHaveClass(/row-changed/)

  await write.click()
  await expect(page.getByText('Wrote 1 record(s)')).toBeVisible()
  await expect(write).toBeDisabled()
  expect(device.writes).toEqual([['0x0ff7', '0x0fef'], ['0x0fef']])
  expect(device.groups()).toEqual([1, 3, 0, 0])
})
