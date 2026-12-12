<template>
  <section class="irrigation-panel" data-testid="irrigation-panel">
    <h3>暴雨批量暂停与续作</h3>

    <div class="panel-grid">
      <article class="panel-card">
        <h4>① 成组暂停（同渠口勾选）</h4>
        <p class="panel-hint">已完工的田不进暂停组，完工时间与实放量原样保留。</p>
        <label class="panel-field">
          <span>暂停事由</span>
          <input v-model="pauseReason" data-testid="pause-reason" placeholder="如：暴雨红色预警" />
        </label>
        <button
          class="btn primary"
          data-testid="batch-pause"
          type="button"
          :disabled="!selectedIds.length || busy"
          @click="onBatchPause"
        >
          批量暂停所选 {{ selectedIds.length }} 块田
        </button>
      </article>

      <article class="panel-card">
        <h4>② 实放上报（回执幂等）</h4>
        <p class="panel-hint">重复回执只取原读数；已实放部分不能再作为剩余水量发出。</p>
        <label class="panel-field">
          <span>灌溉安排 ID</span>
          <input v-model="releasePlanId" data-testid="release-plan-id" placeholder="如：2" />
        </label>
        <label class="panel-field">
          <span>实放回执编号</span>
          <input v-model="receiptNo" data-testid="receipt-no" placeholder="如：RR-T2-002" />
        </label>
        <label class="panel-field">
          <span>本次水量（方）</span>
          <input v-model.number="releaseAmount" data-testid="release-amount" type="number" min="0" step="0.1" />
        </label>
        <button class="btn" data-testid="submit-release" type="button" :disabled="busy" @click="onRelease">
          提交实放回执
        </button>
      </article>

      <article class="panel-card">
        <h4>③ 解除窗口 / 续作重排</h4>
        <p class="panel-hint">持原凭据提交重排，系统按渠口是否安全停止决定受理或挂起。</p>
        <label class="panel-field">
          <span>灌溉安排 ID</span>
          <input v-model="resumePlanId" data-testid="resume-plan-id" placeholder="如：3" />
        </label>
        <label class="panel-field">
          <span>新核准用途</span>
          <input v-model="newPurpose" data-testid="new-purpose" placeholder="如：积水处置后续灌" />
        </label>
        <label class="panel-field">
          <span>挂起续作凭单 ID（关闸后受理用）</span>
          <input v-model="resumeVoucherId" data-testid="resume-voucher-id" placeholder="如：1" />
        </label>
        <div class="btn-stack">
          <button class="btn" data-testid="reopen-plan" type="button" :disabled="busy" @click="onReopen">
            解除停灌窗口重开
          </button>
          <button class="btn primary" data-testid="submit-reschedule" type="button" :disabled="busy" @click="onReschedule">
            持原凭据提交重排
          </button>
          <button class="btn primary" data-testid="accept-resume" type="button" :disabled="busy" @click="onAcceptResume">
            受理挂起的续作凭单
          </button>
        </div>
      </article>

      <article class="panel-card">
        <h4>④ 渠口安全停止判定</h4>
        <label class="panel-field">
          <span>渠口编号</span>
          <input v-model="outlet" data-testid="outlet-input" placeholder="如：KQ-01" />
        </label>
        <div class="btn-stack">
          <button class="btn" data-testid="query-outlet" type="button" :disabled="busy" @click="onOutletStatus">
            查看渠口状态
          </button>
          <button class="btn primary" data-testid="confirm-outlet-gate" type="button" :disabled="busy" @click="onConfirmGate">
            现场整口关闸确认
          </button>
        </div>
      </article>
    </div>

    <pre v-if="panelResult" class="panel-result" data-testid="panel-result">{{ panelResultText }}</pre>
  </section>
</template>

<script setup lang="ts">
import { computed, ref } from 'vue'

import {
  acceptResume,
  batchPause,
  confirmOutletGate,
  outletStatus,
  registerRelease,
  reopenPlan,
  submitReschedule,
  type BusinessResult,
} from '@/api/backend-service'
import type { EntryRow } from '@/data/types'

const props = defineProps<{ rows: EntryRow[] }>()
const emit = defineEmits<{ (event: 'changed'): void; (event: 'notice', message: string): void }>()

const selectedIds = ref<number[]>([])
const pauseReason = ref('暴雨红色预警')
const releasePlanId = ref('')
const receiptNo = ref('')
const releaseAmount = ref<number | null>(null)
const resumePlanId = ref('')
const resumeVoucherId = ref('')
const newPurpose = ref('')
const outlet = ref('KQ-01')
const busy = ref(false)
const panelResult = ref<BusinessResult | Record<string, unknown> | null>(null)

const panelResultText = computed(() =>
  panelResult.value ? JSON.stringify(panelResult.value, null, 2) : '',
)

function syncSelection(rows: EntryRow[]) {
  const selectable = rows
    .filter((row) => ['已确认', '灌溉中'].includes(String(row.status)))
    .map((row) => Number(row.id))
  selectedIds.value = selectedIds.value.filter((id) => selectable.includes(id))
}

function toggleRow(row: EntryRow, checked: boolean) {
  const id = Number(row.id)
  if (checked) {
    if (!selectedIds.value.includes(id)) selectedIds.value = [...selectedIds.value, id]
  } else {
    selectedIds.value = selectedIds.value.filter((value) => value !== id)
  }
}

defineExpose({ syncSelection, toggleRow, selectedIds })

async function runTask(task: () => Promise<BusinessResult | Record<string, unknown>>) {
  busy.value = true
  try {
    const result = await task()
    panelResult.value = result
    if ('ok' in result && result.ok) emit('changed')
    if ('message' in result && typeof result.message === 'string') emit('notice', result.message)
  } catch (error) {
    panelResult.value = { ok: false, message: error instanceof Error ? error.message : '操作失败' }
  } finally {
    busy.value = false
  }
}

function onBatchPause() {
  return runTask(() => batchPause(selectedIds.value, pauseReason.value || '暴雨成组暂停'))
}

function onRelease() {
  const planId = Number(releasePlanId.value)
  const amount = Number(releaseAmount.value)
  if (!planId || !receiptNo.value.trim() || !amount) {
    panelResult.value = { ok: false, message: '请填写灌溉安排 ID、回执编号和本次水量' }
    return
  }
  return runTask(() => registerRelease(planId, receiptNo.value.trim(), amount))
}

function onReopen() {
  const planId = Number(resumePlanId.value)
  if (!planId) {
    panelResult.value = { ok: false, message: '请填写灌溉安排 ID' }
    return
  }
  return runTask(() => reopenPlan(planId))
}

function onReschedule() {
  const planId = Number(resumePlanId.value)
  if (!planId) {
    panelResult.value = { ok: false, message: '请填写灌溉安排 ID' }
    return
  }
  return runTask(() => submitReschedule(planId, newPurpose.value.trim()))
}

function onAcceptResume() {
  const voucherId = Number(resumeVoucherId.value)
  if (!voucherId) {
    panelResult.value = { ok: false, message: '请填写挂起的续作凭单 ID' }
    return
  }
  return runTask(() => acceptResume(voucherId))
}

function onOutletStatus() {
  return runTask(() => outletStatus(outlet.value.trim()))
}

function onConfirmGate() {
  return runTask(() => confirmOutletGate(outlet.value.trim()))
}
</script>
