// Scene editing acceptance tests — v0.4.0 (docs/scenes_design.md, S5–S11). Runs in
// the `sim-backend` project: the REAL backend in simulated-hub mode on a throwaway
// copy of the fixture. Serial; every test starts from the fixture with no names.
import { test, expect } from '@playwright/test'
import { house } from './mock.js'

test.describe.configure({ mode: 'serial' })

const addr = (name) => house.devices.find((d) => d.name === name).address.toUpperCase()
const KK = addr('Kitchen Keypad')
const HK = addr('Hall Keypad')
const MB = addr('Master Bedroom')
const HUB = addr('HUB')

let pageErrors
test.beforeEach(async ({ page, request, baseURL }) => {
  pageErrors = []
  page.on('pageerror', (e) => pageErrors.push(String(e)))
  expect((await request.post(`${baseURL}/api/aldb/revert`)).ok()).toBe(true)
  const names = await (await request.get(`${baseURL}/api/scene-names`)).json()
  for (const k of Object.keys(names)) await request.put(`${baseURL}/api/scene-names/${encodeURIComponent(k)}`, { data: { name: '' } })
})
test.afterEach(() => expect(pageErrors, 'no uncaught errors in the page').toEqual([]))

const card = (page, key) => page.locator(`[data-testid="scene-card"][data-key="${key}"]`)
const member = (page, key, name) => card(page, key).locator(`[data-testid="scene-member-row"][data-member="${name}"]`)
const dlg = (page) => page.getByTestId('scene-dialog')
async function records(request, baseURL, device) {
  return (await (await request.get(`${baseURL}/api/aldb/device/${encodeURIComponent(device)}`)).json())
}
async function openScenes(page) {
  await page.goto('/scenes')
  await expect(page.getByTestId('scene-card').first()).toBeVisible()
}
async function pick(page, testid, option) {
  await dlg(page).getByTestId(testid).click()
  await page.getByRole('option', { name: option, exact: true }).click()
  // the closed list stays in the page while it fades out; a next pick would match its options too
  await expect(page.getByRole('listbox')).toHaveCount(0)
}

test('S5 renaming a scene persists', async ({ page }) => {
  await openScenes(page)
  await card(page, `${KK}|3`).getByTestId('scene-title').click()
  await page.getByTestId('scene-rename-input').fill('Cooking')
  await page.getByRole('button', { name: 'Set' }).click()
  await expect(card(page, `${KK}|3`).getByTestId('scene-title')).toContainText('Cooking')
  await page.reload()
  await expect(card(page, `${KK}|3`).getByTestId('scene-title')).toContainText('Cooking')
})

test('S6 adding a member creates both records', async ({ page, request, baseURL }) => {
  await openScenes(page)
  await card(page, `${KK}|3`).getByTestId('scene-edit').click()
  await dlg(page).getByTestId('member-add').click()
  const n = await dlg(page).getByTestId('scene-member').count()
  await pick(page, `member-device-${n - 1}`, 'Dining Table')
  await dlg(page).getByTestId('scene-save').click()
  await expect(dlg(page)).toBeHidden()
  await expect(member(page, `${KK}|3`, 'Dining Table')).toHaveAttribute('data-state', 'ok')
  await expect(member(page, `${KK}|3`, 'Dining Table')).toContainText('unsynced')
  const dt = await records(request, baseURL, 'Dining Table')
  expect(dt.records.some((r) => r.addr === KK && r.group === 3 && !r.is_controller && r.status === 'added')).toBe(true)
  const kk = await records(request, baseURL, 'Kitchen Keypad')
  expect(kk.records.some((r) => r.addr === addr('Dining Table') && r.group === 3 && r.is_controller && r.status === 'added')).toBe(true)
})

test('S7 removing a member deletes both records; changing a level edits the responder', async ({ page, request, baseURL }) => {
  await openScenes(page)
  const scene = card(page, `${KK}|3`)
  const before = (await records(request, baseURL, 'Kitchen Counter')).records.find((r) => r.addr === KK && r.group === 3 && !r.is_controller)
  await scene.getByTestId('scene-edit').click()
  // members are listed by name in the dialog's selects: find Kitchen Sink's row and remove it
  const rows = dlg(page).getByTestId('scene-member')
  const idx = await rows.evaluateAll((rs) => rs.findIndex((r) => r.textContent.includes('Kitchen Sink')))
  await dlg(page).getByTestId(`member-remove-${idx}`).click()
  // drag Kitchen Counter's level to the far left (0%)
  const ccIdx = await rows.evaluateAll((rs) => rs.findIndex((r) => r.textContent.includes('Kitchen Counter')))
  const slider = dlg(page).getByTestId(`member-level-${ccIdx}`)
  const box = await slider.boundingBox()
  await page.mouse.click(box.x + 2, box.y + box.height / 2)
  await dlg(page).getByTestId('scene-save').click()
  await expect(dlg(page)).toBeHidden()

  await expect(member(page, `${KK}|3`, 'Kitchen Sink')).toHaveAttribute('data-state', 'removing')
  const ks = await records(request, baseURL, 'Kitchen Sink')
  expect(ks.removed.some((r) => r.addr === KK && r.group === 3)).toBe(true)
  const cc = (await records(request, baseURL, 'Kitchen Counter')).records.find((r) => r.addr === KK && r.group === 3 && !r.is_controller)
  expect(cc.status).toBe('modified')
  expect(cc.data[0]).toBeLessThan(before.data[0])
})

test('S8 moving a scene to another button moves every record', async ({ page, request, baseURL }) => {
  await openScenes(page)
  await card(page, `${HK}|3`).getByTestId('scene-edit').click()
  // Load (group 1) is taken on Hall Keypad: blocked
  await pick(page, 'scene-button', 'Load')
  await expect(dlg(page).getByTestId('scene-group-taken')).toBeVisible()
  await expect(dlg(page).getByTestId('scene-save')).toBeDisabled()
  await pick(page, 'scene-button', 'B')
  await dlg(page).getByTestId('scene-save').click()
  await expect(dlg(page)).toBeHidden()

  await expect(card(page, `${HK}|4`)).toContainText('Hall Keypad · B')
  await expect(member(page, `${HK}|4`, 'Bedrooms Hall')).toHaveAttribute('data-state', 'ok')
  await expect(card(page, `${HK}|3`)).toHaveAttribute('data-health', 'deleting')
  const bh = await records(request, baseURL, 'Bedrooms Hall')
  expect(bh.records.some((r) => r.addr === HK && r.group === 4 && r.status === 'added')).toBe(true)
  expect(bh.removed.some((r) => r.addr === HK && r.group === 3)).toBe(true)
})

test('S9 deleting a dead scene removes its records', async ({ page, request, baseURL }) => {
  await openScenes(page)
  await expect(card(page, `${MB}|4`)).toHaveAttribute('data-health', 'dead')
  await card(page, `${MB}|4`).getByTestId('scene-delete').click()
  await page.getByRole('dialog').getByRole('button', { name: 'Delete' }).click()
  await expect(card(page, `${MB}|4`)).toHaveAttribute('data-health', 'deleting')
  const mb = await records(request, baseURL, 'Master Bedroom')
  expect(mb.records.some((r) => r.group === 4 && r.is_controller)).toBe(false)
  expect(mb.removed.some((r) => r.group === 4 && r.is_controller)).toBe(true)
})

test('S10 make runnable adds a hub mirror; the keypad scene can then be run', async ({ page }) => {
  await openScenes(page)
  const a = card(page, `${KK}|3`)
  await expect(a.getByTestId('scene-on')).toBeDisabled()
  await a.getByTestId('scene-mirror').click()
  // hub groups 0, 1, 2, 4, 19 are taken in the fixture: the mirror lands on 3
  await expect(a).toContainText('via hub group 3')
  await expect(a.getByTestId('scene-on')).toBeEnabled()
  await expect(card(page, `${HUB}|3`).getByTestId('scene-title')).toContainText('(app)')
  for (const row of await a.getByTestId('scene-member-row').all()) {
    const name = await row.getAttribute('data-member')
    if (name === 'HUB') continue
    await expect(member(page, `${HUB}|3`, name)).toHaveCount(1)
  }
  // running it goes through the real backend's scene_on with the mirror's hub group
  const [resp] = await Promise.all([
    page.waitForResponse((r) => r.url().endsWith('/api/scenes/on')),
    a.getByTestId('scene-on').click(),
  ])
  expect(resp.request().postDataJSON()).toEqual({ group: 3 })
  expect(resp.status()).toBe(200)
})

test('S11 a new hub scene; Revert all removes it', async ({ page }) => {
  await openScenes(page)
  await page.getByTestId('scene-new').click()
  await dlg(page).getByTestId('scene-name').fill('Test scene')
  await expect(dlg(page).getByTestId('scene-group')).toHaveValue('3') // first free hub group
  await pick(page, 'member-device-0', 'Kitchen Sink')
  await dlg(page).getByTestId('member-add').click()
  await pick(page, 'member-device-1', 'Dining Table')
  await expect(dlg(page).getByTestId('scene-preview')).toContainText('4 record change(s) across 3 device(s)')
  await dlg(page).getByTestId('scene-save').click()
  await expect(dlg(page)).toBeHidden()

  const s = card(page, `${HUB}|3`)
  await expect(s.getByTestId('scene-title')).toContainText('Test scene')
  await expect(s.getByTestId('scene-member-row')).toHaveCount(2)
  await expect(s).toHaveAttribute('data-health', 'working')
  await expect(page.getByTestId('scenes-pending')).toContainText('4 unsynced')

  await page.getByTestId('scenes-revert').click()
  await page.getByRole('dialog').getByRole('button', { name: 'Revert all' }).click()
  await expect(card(page, `${HUB}|3`)).toHaveCount(0)
  await expect(page.getByTestId('scenes-pending')).toHaveCount(0)
})

test('S14 add a button LED to a scene', async ({ page, request, baseURL }) => {
  await openScenes(page)
  await card(page, `${KK}|3`).getByTestId('scene-edit').click()
  await dlg(page).getByTestId('member-add-led').click()
  const n = await dlg(page).getByTestId('scene-member').count()
  await pick(page, `member-device-${n - 1}`, 'Hall Keypad')
  await pick(page, `member-responds-${n - 1}`, 'Button C LED')
  await expect(dlg(page).getByTestId(`member-led-on-${n - 1}`)).toContainText('LED on when the scene turns on')
  await dlg(page).getByTestId('scene-save').click()
  await expect(dlg(page)).toBeHidden()
  await expect(member(page, `${KK}|3`, 'Hall Keypad').getByTestId('member-led')).toHaveText(/LED C/)
  const hk = await records(request, baseURL, 'Hall Keypad')
  expect(hk.records.find((r) => r.addr === KK && r.group === 3 && !r.is_controller)).toMatchObject({ data: [255, 28, 5], status: 'added' })
})

test('S15 make runnable lights the triggering button too', async ({ page, request, baseURL }) => {
  await openScenes(page)
  const a = card(page, `${KK}|3`)
  await a.getByTestId('scene-mirror').click()
  await expect(a.getByTestId('scene-follows')).toContainText('A follows')
  const kk = await records(request, baseURL, 'Kitchen Keypad')
  expect(kk.records.find((r) => r.addr === HUB && r.group === 3 && !r.is_controller)).toMatchObject({ data: [255, 28, 3] })
  const hub = await records(request, baseURL, 'HUB')
  expect(hub.records.some((r) => r.addr === KK && r.group === 3 && r.is_controller)).toBe(true)
})
