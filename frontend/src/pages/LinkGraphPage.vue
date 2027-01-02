<template>
  <q-page class="row no-wrap" style="height: calc(100vh - 50px)">
    <!-- left rail: configuring + available devices -->
    <div class="col-auto bg-white column" style="width: 250px; border-right: 1px solid #e2e8f0; overflow: auto">
      <div class="q-pa-md">
        <div class="text-caption text-grey-7">Configuring</div>
        <q-select v-model="selected" :options="deviceNames" dense outlined class="q-mt-xs" @update:model-value="load" />
        <div v-if="aldb && aldb.loaded" class="row items-center q-mt-xs">
          <div class="text-caption text-grey-7" data-testid="link-count">
            {{ filterMode === 'all' ? `${records.length} links` : `${visibleRecords.length} of ${records.length} links` }}
          </div>
          <q-badge v-if="aldb.complete === false" color="orange" class="q-ml-xs">incomplete</q-badge>
          <q-space />
          <q-btn flat dense size="sm" icon="cloud_sync" :loading="rereading" @click="reread">
            <q-tooltip>Re-read this device from hardware (repairs incomplete reads)</q-tooltip>
          </q-btn>
          <q-btn flat dense size="sm" icon="biotech" color="deep-orange" :loading="diagnosing" @click="diagnose">
            <q-tooltip>Diagnose the ALDB read (see raw records + gaps)</q-tooltip>
          </q-btn>
          <q-btn v-if="hasSavedLayout" flat dense size="sm" icon="grid_off" color="grey-7" @click="resetLayout">
            <q-tooltip>Reset the saved graph layout for this device to the default</q-tooltip>
          </q-btn>
        </div>
        <q-banner v-else-if="aldb && !aldb.loaded" dense rounded class="bg-blue-1 text-blue-10 q-mt-xs" style="font-size: 12px">
          <template #avatar><q-icon name="cloud_download" color="blue-8" size="18px" /></template>
          Not loaded yet — click <b>Read</b> in the top bar to download links from your devices.
        </q-banner>
        <q-btn v-if="aldb && aldb.loaded" class="full-width q-mt-sm" size="sm"
               :color="aldb.pending ? 'primary' : 'grey-4'" :outline="!aldb.pending" unelevated
               :disable="!aldb.pending || !store.editsEnabled" :loading="syncing" icon="cloud_upload"
               :label="aldb.pending ? `Sync this device (${aldb.pending})` : 'No pending changes'"
               @click="syncDevice">
          <q-tooltip v-if="aldb.pending && !store.editsEnabled">Enable "Edits" in the top bar to write</q-tooltip>
        </q-btn>
        <q-btn v-if="aldb && aldb.loaded && aldb.pending" flat dense size="sm" class="full-width q-mt-xs"
               color="negative" icon="undo" :label="`Revert this device (${aldb.pending})`"
               :loading="reverting" @click="revertDevice">
          <q-tooltip>Discard this device's local changes and restore its last-read configuration</q-tooltip>
        </q-btn>
      </div>
      <q-separator />
      <div class="q-px-md q-pt-md text-caption text-grey-7">
        Available devices — drag onto the canvas (or click) to wire one up
      </div>
      <q-list dense class="q-pa-sm">
        <q-item v-for="d in palette" :key="d.name" class="palette-item" draggable="true"
                @dragstart="onDragStart($event, d)" @click="stage(d.name)">
          <q-item-section avatar><q-icon :name="iconFor(d)" color="primary" size="20px" /></q-item-section>
          <q-item-section>
            <q-item-label>{{ d.name }}</q-item-label>
            <q-item-label caption class="mono">{{ d.address }}</q-item-label>
          </q-item-section>
          <q-item-section side v-if="isLinked(d)"><q-icon name="link" color="teal" size="16px" /></q-item-section>
        </q-item>
      </q-list>
    </div>

    <!-- graph -->
    <div class="col graph-wrap relative-position" @drop="onDrop" @dragover.prevent @dragenter.prevent>
      <q-inner-loading :showing="loading" color="primary" label="Reading link database…" label-class="text-primary" />
      <div v-if="selected && aldb && aldb.loaded" class="graph-filter row items-center no-wrap">
        <q-btn-toggle v-model="filterMode" :options="filterOptions" dense no-caps unelevated
                      toggle-color="primary" color="white" text-color="grey-8" size="sm" />
        <q-toggle v-if="!selectedIsHub" v-model="showHub" dense size="sm" color="primary"
                  label="Hub links" class="graph-filter__hub" />
      </div>
      <!-- hidden unused dots + #8 hover fading (CSS, so nodes aren't re-synced) -->
      <component :is="'style'" v-if="dimCss">{{ dimCss }}</component>
      <VueFlow v-if="selected" :key="graphKey" :nodes="nodes" :edges="edges" :edge-types="edgeTypes"
               :default-viewport="{ zoom: 0.85 }" connection-mode="loose"
               fit-view-on-init @connect="onConnect" @edge-click="onEdgeClick" @node-drag-stop="onNodeDragStop"
               @node-click="onNodeClick" @pane-click="clearSel" @node-drag="onNodeDrag"
               @edge-mouse-enter="onEdgeEnter" @edge-mouse-leave="onEdgeLeave"
               @node-mouse-enter="onNodeEnter" @node-mouse-leave="onNodeLeave">
        <template #node-device="np"><DeviceNode :data="np.data" /></template>
        <Background pattern-color="#cbd5e1" :gap="18" />
        <Controls />
      </VueFlow>
      <!-- #11 legend -->
      <div v-if="selected && aldb && aldb.loaded" class="graph-legend" :class="{ 'graph-legend--open': legendOpen }">
        <div class="graph-legend__head" @click="legendOpen = !legendOpen">
          <q-icon name="info" size="14px" class="q-mr-xs" />Legend
          <q-icon :name="legendOpen ? 'expand_more' : 'expand_less'" size="14px" class="q-ml-xs" />
        </div>
        <template v-if="legendOpen">
          <div class="graph-legend__row"><svg width="34" height="10"><line x1="0" y1="5" x2="34" y2="5" stroke="#6366f1" stroke-width="2" /></svg>{{ selected }} controls</div>
          <div class="graph-legend__row"><svg width="34" height="10"><line x1="0" y1="5" x2="34" y2="5" stroke="#14b8a6" stroke-width="2" /></svg>controls {{ selected }}</div>
          <div class="graph-legend__row"><svg width="34" height="10"><line x1="0" y1="5" x2="34" y2="5" stroke="#94a3b8" stroke-width="1.5" stroke-dasharray="4 4" /></svg>hub link</div>
          <div class="graph-legend__row"><svg width="34" height="10"><line x1="0" y1="5" x2="34" y2="5" stroke="#6366f1" stroke-width="2" stroke-dasharray="6 4" /></svg>unsynced change</div>
          <div class="graph-legend__row"><svg width="34" height="10"><line x1="0" y1="5" x2="34" y2="5" stroke="#ef4444" stroke-width="2" stroke-dasharray="3 5" opacity="0.6" /></svg>removed on next sync</div>
          <div class="graph-legend__row"><q-icon name="link_off" size="14px" color="amber-8" class="q-mr-sm" />no hub link</div>
          <div class="graph-legend__row text-grey-6">×N = repeated links · hover to focus</div>
        </template>
      </div>
      <div v-else class="flex flex-center text-grey-6 column" style="height: 100%">
        <q-icon name="hub" size="64px" class="q-mb-md" />
        <div>Pick a device to see what it's linked to</div>
      </div>
    </div>

    <!-- properties pane -->
    <div class="col-auto bg-white column" style="width: 330px; border-left: 1px solid #e2e8f0; overflow: auto">
      <div class="q-pa-md">
        <div v-if="!sel.type" class="text-grey-6 text-center q-mt-xl">
          <q-icon name="touch_app" size="40px" class="q-mb-sm" /><br />
          Select a device or link to see its properties
        </div>

        <template v-else-if="sel.type === 'node'">
          <div class="text-h6 text-weight-bold">{{ sel.node.data.label }}</div>
          <div class="mono q-mb-md">{{ sel.node.data.address }}</div>
          <div v-if="sel.node.data.model !== 'modem' && sel.node.data.model !== '2413U'" class="q-gutter-sm">
            <q-btn unelevated color="positive" icon="power_settings_new" label="On" @click="quickOn(sel.node.id)" />
            <q-btn outline color="grey-8" icon="power_off" label="Off" @click="quickOff(sel.node.id)" />
          </div>
          <q-btn v-if="sel.node.data.model !== 'modem' && sel.node.data.model !== '2413U'"
                 class="q-mt-sm full-width" flat color="deep-orange" icon="volume_up"
                 label="Beep to identify" :loading="beeping === sel.node.id" @click="beepDevice(sel.node.id)" />
          <q-item v-if="sel.node.data.model !== 'modem' && sel.node.data.model !== '2413U'"
                  tag="label" class="q-px-none q-mt-xs">
            <q-item-section>
              <q-item-label>Beep on key press</q-item-label>
              <q-item-label caption>
                {{ keyBeepLoading ? 'reading…' : keyBeepKnown ? (keyBeep ? 'on' : 'off') : 'unknown — toggle to set' }}
              </q-item-label>
            </q-item-section>
            <q-item-section side>
              <q-toggle :model-value="keyBeep" color="deep-orange"
                        :disable="keyBeepLoading || keyBeepBusy" @update:model-value="toggleKeyBeep" />
            </q-item-section>
          </q-item>
          <q-btn class="q-mt-md full-width" color="primary" flat icon="table_rows" label="Details & link table"
                 :to="{ name: 'device', params: { name: sel.node.id } }" data-testid="node-details" />
          <q-btn v-if="sel.node.id !== selected" class="q-mt-sm full-width" color="primary" outline
                 icon="tune" label="Configure this device" @click="configure(sel.node.id)" />
          <q-btn v-if="sel.node.id !== selected" class="q-mt-sm full-width" color="negative" outline
                 icon="link_off" :label="`Remove all links to ${sel.node.data.label}`"
                 :loading="busy" @click="removeDeviceLinks" />
        </template>

        <template v-else-if="selLink">
          <div class="row items-center q-mb-sm">
            <q-icon :name="selLink.controller ? 'call_made' : 'call_received'"
                    :color="selLink.controller ? 'primary' : 'teal'" size="22px" class="q-mr-sm" />
            <div class="text-h6 text-weight-bold">{{ selLink.controller ? 'Controller link' : 'Responder link' }}</div>
          </div>
          <div class="text-body2 q-mb-sm">{{ selLink.labelFull }}</div>
          <!-- #4 a bundled edge carries several records: pick the one to inspect/edit -->
          <div v-if="selLink.count > 1" class="q-mb-sm" data-testid="record-picker">
            <div class="text-caption text-grey-7 q-mb-xs">{{ selLink.count }} records on this line</div>
            <q-btn-toggle v-model="sel.recIdx" dense no-caps unelevated spread size="sm"
                          toggle-color="primary" color="grey-2" text-color="grey-8"
                          :options="selLink.records.map((r, i) => ({ value: i, label: `g${r.group}` }))"
                          @update:model-value="syncEditFromRecord" />
          </div>
          <q-chip dense square color="grey-3" text-color="grey-8" :label="`scene / group ${selLink.group}`" />
          <q-separator class="q-my-md" />
          <div class="text-caption text-grey-7">{{ selLink.desc }}</div>
          <q-banner v-if="selLink.status === 'removed'" dense rounded class="bg-red-1 text-red-10 q-mt-md" style="font-size: 12px">
            This link is deleted from the device on the next <b>Sync</b>.
            Use <b>Revert this device</b> to keep it.
          </q-banner>
          <q-banner v-else-if="selLink.status" dense rounded class="bg-amber-1 text-amber-10 q-mt-md" style="font-size: 12px">
            {{ selLink.status === 'added' ? 'New link' : 'Edited link' }} — not written to the device yet. <b>Sync</b> to apply.
          </q-banner>
          <template v-if="selLink.status === 'removed'" />
          <template v-else-if="!selLink.controller">
            <div class="q-mt-md">
              <div class="row items-center"><span class="text-body2">Turns on to</span><q-space /><b>{{ edit.brightness }}%</b></div>
              <q-slider v-model="edit.brightness" :min="0" :max="100" color="primary" @change="applyLevel" />
            </div>
            <q-select v-model="edit.ramp" :options="RAMP_OPTIONS" emit-value map-options outlined dense
                      label="Ramp time" class="q-mt-sm" @update:model-value="applyLevel" />
          </template>
          <div v-else class="text-caption text-grey-6 q-mt-md">
            Brightness is stored on <b>{{ selLink.linked }}</b> — configure that device to change it.
          </div>
          <q-btn v-if="selLink.status !== 'removed'" class="q-mt-lg full-width" color="negative" outline
                 icon="link_off" :label="selLink.count > 1 ? `Remove link g${selLink.group}` : 'Remove link'"
                 :loading="busy" @click="unlink" />
        </template>
      </div>
    </div>

    <!-- diagnostics dialog -->
    <q-dialog v-model="diagDialog">
      <q-card style="min-width: 720px; max-width: 94vw">
        <q-card-section class="row items-center bg-deep-orange text-white">
          <q-icon name="biotech" class="q-mr-sm" />
          <div class="text-h6">ALDB diagnostic — {{ diag ? diag.device : selected }}</div>
          <q-space />
          <q-badge v-if="diag" :color="diag.complete ? 'green-4' : 'red-4'">{{ diag.complete ? 'complete' : 'INCOMPLETE' }}</q-badge>
          <q-badge v-else color="white" text-color="deep-orange">running…</q-badge>
        </q-card-section>

        <!-- live activity while an actual read runs -->
        <template v-if="diagnosing && !diag">
          <q-card-section class="row items-center">
            <q-spinner-gears color="deep-orange" size="30px" class="q-mr-md" />
            <div>
              <div class="text-subtitle2">{{ diagPhaseLabel }}</div>
              <div class="text-caption text-grey-7">
                {{ store.diagActivity.count }} record(s) streamed
                <span v-if="store.diagActivity.lastOffset">· last {{ store.diagActivity.lastOffset }}</span>
              </div>
            </div>
          </q-card-section>
          <q-linear-progress indeterminate color="deep-orange" />
          <q-card-section class="q-pa-none">
            <div ref="diagLogEl" class="diag-log mono">
              <div v-for="(l, i) in store.diagActivity.log" :key="i"
                   :class="{ 'text-negative': l.miss, 'text-weight-bold text-deep-orange': l.head }">{{ l.text }}</div>
              <div v-if="!store.diagActivity.log.length" class="text-grey-6">waiting for the device to respond…</div>
            </div>
          </q-card-section>
          <q-card-actions align="right">
            <q-btn flat label="Close" v-close-popup />
          </q-card-actions>
        </template>

        <!-- interactive editor when we have data (from cache or a read) -->
        <template v-else-if="diag">
          <q-card-section class="row items-center q-col-gutter-md text-caption q-py-sm">
            <div class="col-auto"><b>{{ editRows.length }}</b> slots</div>
            <div class="col-auto">stop <b class="mono">{{ diag.stop_offset || '—' }}</b></div>
            <div class="col-auto">
              <b :class="diag.complete ? 'text-positive' : 'text-negative'">{{ diag.complete ? 'complete' : 'incomplete' }}</b>
            </div>
            <div v-if="diag.cached" class="col-auto text-grey-6"><q-icon name="bolt" size="13px" /> cached — Read to refresh</div>
            <q-space />
            <q-badge v-if="pendingSlotCount" color="orange">{{ pendingSlotCount }} pending</q-badge>
          </q-card-section>
          <q-banner v-if="!diag.complete" dense class="bg-orange-1 text-orange-10" style="font-size: 12px">
            <q-icon name="warning" /> This read is incomplete — Read the device fully before editing/writing.
          </q-banner>
          <q-banner dense class="bg-blue-1 text-blue-10" style="font-size: 12px">
            <q-icon name="drag_indicator" /> Drag a row by its handle onto another to swap the two records. If a slot can't be written, the rest waits, and you can write again.
          </q-banner>
          <q-separator />
          <q-card-section class="q-pa-none" style="max-height: 52vh; overflow: auto">
            <q-markup-table flat dense square>
              <thead>
                <tr><th></th><th class="text-left">Offset</th><th>Use</th><th>Dir</th><th>Group</th><th class="text-left">Target</th><th class="text-left">Data</th></tr>
              </thead>
              <tbody>
                <tr v-for="(r, i) in editRows" :key="r.offset"
                    :class="{ 'row-changed': rowChanged(r), 'row-drop': dropIdx === i }"
                    @dragover.prevent="dropIdx = i" @drop="onRowDrop(i)" @dragleave="dropIdx = null">
                  <td class="drag-handle" draggable="true" @dragstart="dragIdx = i" @dragend="dragIdx = null; dropIdx = null">
                    <q-icon name="drag_indicator" color="grey-6" />
                  </td>
                  <td class="text-left mono">{{ r.offset }}</td>
                  <td>{{ r.in_use ? '✓' : '·' }}</td>
                  <td :class="{ 'text-weight-bold text-deep-orange': !r.high_water }">
                    {{ !r.high_water ? 'STOP' : r.controller ? 'CTRL' : 'RESP' }}
                  </td>
                  <td>{{ r.group }}</td>
                  <td class="text-left mono" :class="{ 'text-primary text-weight-bold': isHub(r) }">{{ addrLabel(r.addr) }}</td>
                  <td class="text-left mono">{{ (r.data || []).join(' ') }}</td>
                </tr>
              </tbody>
            </q-markup-table>
          </q-card-section>
          <q-card-actions align="right">
            <q-btn flat label="Close" v-close-popup />
            <q-btn v-if="pendingSlotCount" flat color="grey-7" icon="undo" label="Reset" @click="resetEdits" />
            <q-btn flat color="deep-orange" icon="cloud_download" label="Read from device"
                   :loading="diagnosing" @click="rereadDiag" />
            <q-btn unelevated color="primary" icon="save" :label="`Write ${pendingSlotCount} change(s)`"
                   :disable="!pendingSlotCount || !store.editsEnabled || !diag.complete"
                   :loading="writingSlots" @click="writeSlots">
              <q-tooltip v-if="pendingSlotCount && !store.editsEnabled">Enable "Edits" in the top bar to write</q-tooltip>
            </q-btn>
          </q-card-actions>
        </template>
      </q-card>
    </q-dialog>
  </q-page>
</template>

<script setup>
import { ref, reactive, computed, watch, nextTick, onMounted, markRaw } from 'vue'
import { useRoute } from 'vue-router'
import { useQuasar } from 'quasar'
import { VueFlow } from '@vue-flow/core'
import { Background } from '@vue-flow/background'
import { Controls } from '@vue-flow/controls'
import DeviceNode from '@/components/DeviceNode.vue'
import LinkEdge from '@/components/LinkEdge.vue'
import { useInsteonStore } from '@/stores/insteon'
import {
  activeRecords as activeRecs, buildDeviceNodes, buildLinkEdges, withNames,
  filterRecords, filterHub, decorateEdges, highlightNodes, rankRecords, assignSides,
  devicesWithoutHubLink, isHubModel, placeLabels, FILTER_MODES,
} from '@/lib/graph'
import { RAMP_OPTIONS, parseGroup, parseButton, pctToLevel, levelToPct, describeRecord, deviceIcon, keepUnwritten } from '@/lib/insteon'

const store = useInsteonStore()
const route = useRoute()
const $q = useQuasar()

const selected = ref(null)
const busy = ref(false)
const loading = ref(false)
const rereading = ref(false)
const syncing = ref(false)
const reverting = ref(false)
const beeping = ref(null)
const keyBeep = ref(false)
const keyBeepKnown = ref(false)
const keyBeepLoading = ref(false)
const keyBeepBusy = ref(false)
const diagLogEl = ref(null)
const diagPhaseLabel = computed(() => ({
  stream: 'Streaming ALDB records from the device…',
  walk: 'Walking the chain, peeking any gaps…',
  done: 'Finishing…',
}[store.diagActivity.phase] || 'Starting…'))
const diagnosing = ref(false)
const diagDialog = ref(false)
const diag = ref(null)
// interactive ALDB editor state
const editRows = ref([])
const origByOffset = ref({})
const dragIdx = ref(null)
const dropIdx = ref(null)
const writingSlots = ref(false)
const modemAddr = computed(() =>
  (store.devices.find((d) => d.model === '2413U' || d.model === 'modem')?.address || '').toUpperCase())
const isHub = (r) => String(r.addr).toUpperCase() === modemAddr.value
const rowChanged = (r) => {
  const o = origByOffset.value[r.offset]
  return !!o && (o.type !== r.type || o.group !== r.group
    || String(o.addr).toUpperCase() !== String(r.addr).toUpperCase()
    || JSON.stringify(o.data) !== JSON.stringify(r.data))
}
const pendingSlotCount = computed(() => editRows.value.filter(rowChanged).length)
const addrLabel = (addr) => (String(addr) === '00.00.00' ? '—' : (nameForAddr(addr) || addr))
const staged = reactive(new Set())

const deviceNames = computed(() => store.devices.map((d) => d.name))
const selectedModel = computed(() => store.deviceByName(selected.value)?.model)
const iconFor = (d) => deviceIcon(d.product, d.model)

const addrToName = computed(() => Object.fromEntries(store.devices.map((d) => [d.address.toUpperCase(), d.name])))
const modelByAddr = computed(() => Object.fromEntries(store.devices.map((d) => [d.address.toUpperCase(), d.model])))
const aldb = computed(() => (selected.value ? store.aldbCache[selected.value] : null))
const records = computed(() => withNames(activeRecs(aldb.value), addrToName.value))
// #10 baseline links the next sync deletes (ghost edges)
const removedRecords = computed(() => withNames(aldb.value?.removed || [], addrToName.value))

// #5 hub links: dimmed by default, optionally hidden (remembered per browser)
const hubAddrs = computed(() => new Set(store.devices.filter((d) => isHubModel(d.model)).map((d) => d.address.toUpperCase())))
const selectedIsHub = computed(() => isHubModel(selectedModel.value))
const HUB_KEY = 'insteon-graph-hub'
function loadShowHub() {
  try { return localStorage.getItem(HUB_KEY) !== 'hide' } catch { return true }
}
const showHub = ref(loadShowHub())
watch(showHub, (v) => { try { localStorage.setItem(HUB_KEY, v ? 'show' : 'hide') } catch { /* ignore */ } })
const hubVisible = computed(() => showHub.value || selectedIsHub.value)
const sceneNames = computed(() => store.sceneNames || {})

// #2 direction filter (remembered per browser; storage may be unavailable)
const FILTER_KEY = 'insteon-graph-filter'
function loadFilter() {
  try {
    const v = localStorage.getItem(FILTER_KEY)
    return FILTER_MODES.includes(v) ? v : 'all'
  } catch { return 'all' }
}
const filterMode = ref(loadFilter())
watch(filterMode, (v) => { try { localStorage.setItem(FILTER_KEY, v) } catch { /* ignore */ } })
const visibleRecords = computed(() =>
  filterHub(filterRecords(records.value, filterMode.value), hubVisible.value, hubAddrs.value))
const visibleRemoved = computed(() =>
  filterHub(filterRecords(removedRecords.value, filterMode.value), hubVisible.value, hubAddrs.value))
const filterOptions = computed(() => {
  const all = records.value.length
  const ctrl = records.value.filter((r) => r.is_controller).length
  return [
    { value: 'all', label: `All ${all}` },
    { value: 'ctrl', label: `Controllers ${ctrl}` },
    { value: 'resp', label: `Responders ${all - ctrl}` },
  ]
})

// names/addresses of everything the selected device is linked to
const linkedNames = computed(() => new Set(records.value.map((r) => r.name)))

// only the selected device + its linked devices + anything staged from the palette
const visibleDevices = computed(() => {
  const sel = store.deviceByName(selected.value)
  if (!sel) return []
  const list = [sel]
  const seen = new Set([sel.name])
  const addDev = (name, address) => {
    if (seen.has(name)) return
    seen.add(name)
    list.push(store.devices.find((d) => d.name === name) || { name, address, model: 'generic' })
  }
  visibleRecords.value.forEach((r) => addDev(r.name, r.addr))
  visibleRemoved.value.forEach((r) => addDev(r.name, r.addr))
  staged.forEach((name) => addDev(name))
  return list
})

const palette = computed(() => store.devices.filter((d) => d.name !== selected.value))
const isLinked = (d) => linkedNames.value.has(d.name)

// per-selected-device saved node layout (persisted so a redraw keeps the arrangement)
// v2: the facing-column layout (v0.2.0) makes positions saved by v0.1.0 meaningless
const LAYOUT_KEY = 'insteon-graph-layout-v2'
const unsafeKey = (k) => k === '__proto__' || k === 'constructor' || k === 'prototype'
function loadLayouts() {
  // keyed by device names (user input): prototype-less objects, so a name like
  // "__proto__" is just a key (CodeQL js/prototype-polluting-assignment)
  const out = Object.create(null)
  try {
    const saved = JSON.parse(localStorage.getItem(LAYOUT_KEY) || '{}')
    for (const [dev, nodes] of Object.entries(saved || {})) {
      if (unsafeKey(dev) || !nodes || typeof nodes !== 'object') continue
      out[dev] = Object.assign(Object.create(null), nodes)
    }
  } catch { /* corrupt storage: start empty */ }
  return out
}
const layouts = ref(loadLayouts())
const savedForSel = computed(() => layouts.value[selected.value] || {})
const hasSavedLayout = computed(() => Object.keys(savedForSel.value).length > 0)
const edgeTypes = { link: markRaw(LinkEdge) }
// #3 facing columns: which column each neighbour starts in
const sides = computed(() => assignSides([...visibleRecords.value, ...visibleRemoved.value]))
// #7 order each column by the keypad row each device connects to (from records, so
// node layout doesn't depend on edges, which depend on node positions)
const rank = computed(() => rankRecords([...visibleRecords.value, ...visibleRemoved.value], selectedModel.value))
// #11 devices whose own link database has no record for the hub
const noHubLink = computed(() => devicesWithoutHubLink(store.devices, store.aldbCache, hubAddrs.value))
const nodes = computed(() => buildDeviceNodes(selected.value, visibleDevices.value, {
  sides: sides.value, rank: rank.value, saved: savedForSel.value, noHubLink: noHubLink.value,
}))
// phase 4: live node positions (layout, overridden mid-drag) decide which dots a
// link snaps to — always the pair facing each other
const dragPos = ref({})
const liveNodes = computed(() => nodes.value.map((n) =>
  (dragPos.value[n.id] ? { ...n, position: dragPos.value[n.id] } : n)))
const positions = computed(() => new Map(liveNodes.value.map((n) => [n.id, n.position])))
function onNodeDrag({ node }) {
  if (node) dragPos.value = { ...dragPos.value, [node.id]: { x: node.position.x, y: node.position.y } }
}
const baseEdges = computed(() => buildLinkEdges({
  selected: selected.value,
  selectedModel: selectedModel.value,
  records: visibleRecords.value,
  removed: visibleRemoved.value,
  addrToName: addrToName.value,
  modelByAddr: modelByAddr.value,
  positions: positions.value,
  sides: sides.value,
  sceneNames: sceneNames.value,
}))
// #6/#8 emphasis: hovered / selected edge, edges of a clicked or hovered device
const hoveredEdge = ref(null)
const hoveredNode = ref(null)
// labels placed against the actual node layout so they never collide
const placedEdges = computed(() => placeLabels(baseEdges.value, liveNodes.value))
const edges = computed(() => decorateEdges(placedEdges.value, {
  hoveredEdge: hoveredEdge.value,
  hoveredNode: hoveredNode.value,
  selectedEdge: sel.type === 'edge' ? sel.edge?.id : null,
  focusNode: sel.type === 'node' && sel.node?.id !== selected.value ? sel.node?.id : null,
}))
// generated CSS (so the nodes array is never rebuilt for purely visual state):
// phase 4 — hide dots with no link (shown faintly on node hover for drag-to-connect);
// #8 — fade nodes unrelated to the hovered item
const q = (v) => JSON.stringify(String(v))
const dimCss = computed(() => {
  const used = new Set()
  for (const e of baseEdges.value) {
    used.add(`[data-nodeid=${q(e.source)}][data-handleid=${q(e.sourceHandle)}]`)
    used.add(`[data-nodeid=${q(e.target)}][data-handleid=${q(e.targetHandle)}]`)
  }
  let css = '.graph-wrap .vue-flow__handle { opacity: 0; transition: opacity 0.15s; }\n'
    + '.graph-wrap .vue-flow__node:hover .vue-flow__handle { opacity: 0.45; }\n'
  if (used.size) css += `${[...used].map((u) => `.graph-wrap .vue-flow__handle${u}`).join(',\n')} { opacity: 1; }\n`
  const keep = highlightNodes(baseEdges.value, { hoveredEdge: hoveredEdge.value, hoveredNode: hoveredNode.value })
  if (keep) {
    const not = [...keep].map((id) => `:not([data-id=${q(id)}])`).join('')
    css += `.graph-wrap .vue-flow__node${not} { opacity: 0.35; }\n`
  }
  return css
})
function onEdgeEnter({ edge }) { hoveredEdge.value = edge?.id || null }
function onEdgeLeave() { hoveredEdge.value = null }
function onNodeEnter({ node }) { hoveredNode.value = node?.id || null }
function onNodeLeave() { hoveredNode.value = null }
// legend starts collapsed (it overlays the canvas); remembered per browser
const LEGEND_KEY = 'insteon-graph-legend'
function loadLegend() {
  try { return localStorage.getItem(LEGEND_KEY) === 'open' } catch { return false }
}
const legendOpen = ref(loadLegend())
watch(legendOpen, (v) => { try { localStorage.setItem(LEGEND_KEY, v ? 'open' : 'closed') } catch { /* ignore */ } })
function onNodeDragStop({ node }) {
  if (!selected.value || !node) return
  const dev = selected.value
  const id = node.id
  if (dev === '__proto__' || dev === 'constructor' || dev === 'prototype'
    || id === '__proto__' || id === 'constructor' || id === 'prototype') return
  const sel = layouts.value[dev] || (layouts.value[dev] = Object.create(null))
  sel[id] = { x: Math.round(node.position.x), y: Math.round(node.position.y) }
  localStorage.setItem(LAYOUT_KEY, JSON.stringify(layouts.value))
  const { [node.id]: _done, ...rest } = dragPos.value
  dragPos.value = rest
}
function resetLayout() {
  delete layouts.value[selected.value]
  localStorage.setItem(LAYOUT_KEY, JSON.stringify(layouts.value))
  clearSel(); load()
}
// remount the flow when the node/edge set changes so edges never arrive before their nodes
const graphKey = computed(() =>
  `${selected.value}|${filterMode.value}|${hubVisible.value}|${records.value.length}|${removedRecords.value.length}|${staged.size}|${visibleDevices.value.length}`)
// a filter change must not leave a hidden link/device in the properties pane
watch([filterMode, hubVisible], () => { hoveredEdge.value = null; hoveredNode.value = null; clearSel() })

async function load() {
  if (!selected.value) return
  clearSel()
  staged.clear()
  loading.value = true
  try {
    await store.readAldb(selected.value)
  } finally {
    loading.value = false
  }
}
function configure(name) { selected.value = name; load() }
async function syncDevice() {
  syncing.value = true
  try {
    const r = await store.writeDevice(selected.value)
    const { writes = 0, expected = 0 } = r.detail || {}
    if (writes < expected) {
      $q.notify({ type: 'warning', timeout: 9000,
        message: `${selected.value}: only ${writes}/${expected} change(s) applied — re-read the device and retry` })
    } else {
      $q.notify({ type: 'positive', message: `Synced ${selected.value} — ${writes} record(s) written` })
    }
  } catch { /* surfaced by global toast */ }
  finally { syncing.value = false }
}
function revertDevice() {
  const n = aldb.value?.pending || 0
  $q.dialog({
    title: `Revert ${selected.value}?`,
    message: `Discard ${n} un-written change(s) on this device and restore its last-read `
      + 'configuration. The device itself is not touched.',
    cancel: true, ok: { label: 'Revert', color: 'negative' },
  }).onOk(async () => {
    reverting.value = true
    try {
      const r = await store.revertDevice(selected.value)
      $q.notify({ type: 'positive', message: `Reverted ${selected.value} — discarded ${r.detail?.discarded} change(s)` })
    } catch { /* surfaced by global toast */ }
    finally { reverting.value = false }
  })
}
const nameForAddr = (addr) => addrToName.value[String(addr).toUpperCase()] || null
function setDiag(d) {
  diag.value = d
  editRows.value = (d.rows || []).map((r) => ({ ...r, data: [...(r.data || [])] }))
  origByOffset.value = Object.fromEntries(
    (d.rows || []).map((r) => [r.offset, { ...r, data: [...(r.data || [])] }]))
  dragIdx.value = null; dropIdx.value = null
}
async function diagnose() {
  diag.value = null
  diagDialog.value = true
  // show cached data instantly if we already have a full local read; only hit the
  // device when the user explicitly asks (Read from device / Run again).
  try {
    const cached = await store.aldbRows(selected.value)
    if (cached.loaded) {
      setDiag({ device: selected.value, complete: cached.complete, count: cached.count,
                stop_offset: cached.stop_offset, rows: cached.rows, cached: true })
      return
    }
  } catch { /* fall through to a read */ }
  await rereadDiag()
}
async function rereadDiag() {
  diag.value = null; diagnosing.value = true
  try {
    const r = await store.diagnose(selected.value)
    setDiag({ ...r, cached: false })
  } catch { if (!diag.value) diagDialog.value = false } finally { diagnosing.value = false }
}
function onRowDrop(targetIdx) {
  const src = dragIdx.value
  dropIdx.value = null
  if (src === null || src === targetIdx) return
  const rows = editRows.value.map((r) => ({ ...r }))
  const a = rows[src], b = rows[targetIdx]
  for (const k of ['type', 'in_use', 'controller', 'high_water', 'group', 'addr', 'data', 'source']) {
    const t = a[k]; a[k] = b[k]; b[k] = t
  }
  editRows.value = rows
  dragIdx.value = null
}
function resetEdits() { if (diag.value) setDiag(diag.value) }
async function writeSlots() {
  const slots = editRows.value.filter(rowChanged).map((r) => ({
    offset: r.offset, addr: r.addr, group: r.group, type: r.type, data: r.data,
  }))
  if (!slots.length) return
  const edited = editRows.value
  writingSlots.value = true
  try {
    const res = await store.writeAldbSlots(selected.value, slots)
    const d = res.detail || {}
    if (d.failed?.length) {
      $q.notify({ type: 'warning', timeout: 8000,
        message: `Wrote ${d.written}/${d.expected}; ${d.failed.length} slot(s) failed (${d.failed.join(', ')}) — Write again to retry` })
    } else {
      $q.notify({ type: 'positive', message: `Wrote ${d.written} record(s) to ${selected.value}` })
    }
    const cached = await store.aldbRows(selected.value)
    if (cached.loaded) {
      setDiag({ device: selected.value, complete: cached.complete, count: cached.count,
                stop_offset: cached.stop_offset, rows: cached.rows, cached: true })
      editRows.value = keepUnwritten(editRows.value, edited, d.failed || [])
    }
    await store.readAldb(selected.value)  // keep the graph/working view roughly in sync
  } catch { /* surfaced by global toast */ } finally { writingSlots.value = false }
}
async function beepDevice(name) {
  beeping.value = name
  try {
    await store.beep(name)
    $q.notify({ icon: 'volume_up', message: `Beeped ${name}`, timeout: 900 })
  } catch { /* surfaced by global toast */ } finally { beeping.value = null }
}
async function reread() {
  rereading.value = true
  try {
    const r = await store.readDevice(selected.value)
    const { sane, links = 0 } = r.detail || {}
    $q.notify({ type: sane ? 'positive' : 'warning',
      message: sane ? `Re-read ${links} links` : `Still incomplete (${links} links) — try again` })
  } catch { /* surfaced by global toast in api.js */ }
  finally { rereading.value = false }
}

function stage(name) { if (name !== selected.value) staged.add(name) }
function onDragStart(ev, d) { ev.dataTransfer.setData('device', d.name); ev.dataTransfer.effectAllowed = 'move' }
function onDrop(ev) {
  const name = ev.dataTransfer.getData('device')
  if (name) stage(name)
}

// --- selection / properties ---
const sel = reactive({ type: null, node: null, edge: null, recIdx: 0 })
// the selected edge's chosen record (#4: a bundled edge holds several)
const selLink = computed(() => {
  if (sel.type !== 'edge' || !sel.edge?.data) return null
  const d = sel.edge.data
  const record = d.records?.[sel.recIdx] || d.record
  return { ...d, record, group: record.group, addr: record.addr, desc: describeRecord(record) }
})
function syncEditFromRecord() {
  const r = selLink.value?.record
  if (r) { edit.brightness = levelToPct(r.data[0]); edit.ramp = r.data[1] }
}
const edit = reactive({ brightness: 100, ramp: 28 })
function clearSel() { sel.type = null; sel.node = null; sel.edge = null; sel.recIdx = 0 }
function onNodeClick({ node }) {
  sel.type = 'node'; sel.node = node; sel.edge = null
  keyBeep.value = false; keyBeepKnown.value = false
  const m = node.data.model
  if (m !== 'modem' && m !== '2413U') loadKeyBeep(node.id)
}
async function loadKeyBeep(name) {
  keyBeepLoading.value = true
  try {
    const r = await store.getKeyBeep(name)
    if (r.on !== null) { keyBeep.value = r.on; keyBeepKnown.value = true }
  } catch { /* surfaced by global toast */ } finally { keyBeepLoading.value = false }
}
async function toggleKeyBeep(on) {
  if (!sel.node) return
  keyBeepBusy.value = true
  try {
    const r = await store.setKeyBeep(sel.node.id, on)
    if (r.detail?.ok) { keyBeep.value = on; keyBeepKnown.value = true }
    $q.notify({ icon: 'volume_up', timeout: 900,
      message: `Beep on key press ${on ? 'enabled' : 'disabled'} for ${sel.node.id}` })
  } catch { /* surfaced by global toast */ } finally { keyBeepBusy.value = false }
}
function onEdgeClick({ edge }) {
  sel.type = 'edge'; sel.edge = edge; sel.node = null; sel.recIdx = 0
  syncEditFromRecord()
}
async function removeDeviceLinks() {
  busy.value = true
  try {
    await store.removeDeviceLinks({ device: selected.value, address: sel.node.data.address })
    $q.notify({ message: `Removed all links to ${sel.node.data.label}` })
    clearSel(); await load()
  } catch { /* surfaced by global toast */ }
  finally { busy.value = false }
}
async function quickOn(name) {
  const r = await store.deviceOn(name)
  $q.notify(r?.ok === false
    ? { type: 'warning', timeout: 5000, message: `${name} did not acknowledge — the command may not have applied (device unreachable or not linked to the hub)` }
    : { type: 'positive', message: `${name} on`, timeout: 800 })
}
async function quickOff(name) {
  const r = await store.deviceOff(name)
  $q.notify(r?.ok === false
    ? { type: 'warning', timeout: 5000, message: `${name} did not acknowledge — the command may not have applied (device unreachable or not linked to the hub)` }
    : { message: `${name} off`, timeout: 800 })
}

// --- create link by dragging output -> input ---
async function onConnect({ source, target, sourceHandle, targetHandle }) {
  if (source !== selected.value && target !== selected.value) {
    $q.notify({ type: 'warning', message: 'One end of a link must be the device you are configuring' })
    return
  }
  const group = parseGroup(sourceHandle)
  const button = parseButton(targetHandle)
  try {
    await store.link({ controller: source, responder: target, group, responder_data: [255, 28, button] })
    $q.notify({ type: 'positive', message: `Linked ${source} → ${target}` })
    await load()
  } catch { /* surfaced by global toast */ }
}

async function applyLevel() {
  try {
    await store.setLinkLevel({
      responder: selected.value, controller_address: selLink.value.addr, group: selLink.value.group,
      level: pctToLevel(edit.brightness), ramp: edit.ramp, button: selLink.value.record.data[2],
    })
    $q.notify({ type: 'positive', message: 'On-level updated', timeout: 900 })
    await load()
  } catch { /* surfaced by global toast */ }
}
async function unlink() {
  busy.value = true
  try {
    const d = selLink.value
    // single-sided removal keyed by address — works even if the other end is gone
    await store.removeLinkRecord({
      device: selected.value, address: d.addr, group: d.group, is_controller: d.controller,
      // responders: only this button's record (keypads hold one per button)
      ...(d.controller ? {} : { button: d.record.data[2] }),
    })
    $q.notify({ message: 'Link removed' })
    clearSel(); await load()
  } catch { /* surfaced by global toast */ }
  finally { busy.value = false }
}

watch(selected, clearSel)
// reload the graph when the working copy is reloaded elsewhere (e.g. a revert)
watch(() => store.dataVersion, () => { if (selected.value) { clearSel(); load() } })
// keep the live diagnostic log scrolled to the newest line
watch(() => store.diagActivity.log.length, () => {
  nextTick(() => { const el = diagLogEl.value; if (el) el.scrollTop = el.scrollHeight })
})
onMounted(async () => {
  if (!store.devices.length) await store.loadDevices()
  // scene names for labels (#9) and every device's offline copy for badges (#11)
  store.loadSceneNames()
  store.loadAllAldb().catch(() => {})
  if (route.query.device) { selected.value = String(route.query.device); await load() }
})
</script>

<style scoped>
.diag-log {
  max-height: 42vh;
  overflow: auto;
  padding: 8px 14px;
  font-size: 12px;
  line-height: 1.55;
  background: #0f172a;
  color: #cbd5e1;
  white-space: pre-wrap;
}
.drag-handle { cursor: grab; width: 30px; text-align: center; }
.drag-handle:active { cursor: grabbing; }
.row-changed td { background: #ecfdf5; color: #047857; font-weight: 600; }
.row-drop td { box-shadow: inset 0 2px 0 0 #6366f1; }
</style>
