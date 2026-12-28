<script setup lang="ts">
import { computed } from 'vue'
import type { Decision, Report } from './report'

const props = defineProps<{ result: Report }>()

const segments = ['better', 'equal', 'worse'] as const
const cards = computed(() => [
  { title: '模拟方案与持有', value: props.result.vs_hold },
  { title: '模拟方案与原计划', value: props.result.vs_plan },
  { title: '关联成交与持有', value: props.result.actual }
])

const currency = new Intl.NumberFormat('zh-CN', {
  minimumFractionDigits: 2, maximumFractionDigits: 2
})
const money = (value: string | null) => value == null ? '—' : '¥' + currency.format(Number(value))
const clock = (ts: number) => new Date(ts * 1000).toLocaleString('zh-CN', {
  timeZone: 'Asia/Shanghai', hour12: false
})

function note(row: Decision) {
  const reason = row.reason || row.plan_note || (row.vs_plan == null ? '缺可比原计划' : '')
  return [reason, row.actual_note].filter(Boolean).join('，') || '可比'
}
</script>

<template>
  <p v-if="!result.total" class="empty-state">所选时段还没有留存的判断。在今日页保存一次方案后，可在这里追踪表现。</p>
  <template v-else>
    <p>{{ result.truncated ? '仅列最近 ' : '共 ' }}{{ result.total }} 次判断。模拟待到期 {{ result.pending }} 次，无法验证 {{ result.missing }} 次。以下三组分别统计可比样本。</p>
    <div class="track-metrics">
      <div v-for="{ title, value } in cards" :key="title">
        <b>{{ title }}</b>
        <strong>{{ value.count ? money(value.median) : '暂无样本' }}</strong>
        <small>差额中位数 · {{ value.count }} 笔</small>
        <template v-if="value.count">
          <div class="track-bar">
            <span v-for="key in segments" :key="key" :class="key"
              :style="{ width: 100 * value[key] / value.count + '%' }"></span>
          </div>
          <small>较高 {{ value.better }}　持平 {{ value.equal }}　较低 {{ value.worse }}</small>
        </template>
      </div>
    </div>
    <p>成交按观察期内已关联且仍有效的流水扣费计算，按评估日同渠道卖价估值。滑点只影响模拟。判断可能重叠，不能相加为账户收益。</p>
    <details>
      <summary>核对每笔判断和缺失原因</summary>
      <div class="scroll" tabindex="0" role="region" aria-label="判断、留存时间、渠道等明细">
        <table>
          <thead>
            <tr><th>判断</th><th>留存时间</th><th>渠道</th><th>模拟 − 持有</th><th>模拟 − 原计划</th><th>成交 − 持有</th><th>说明</th></tr>
          </thead>
          <tbody>
            <tr v-for="row in result.rows" :key="row.id">
              <td>#{{ row.id }} {{ row.side === 'buy' ? '买入' : '卖出' }}</td>
              <td>{{ clock(row.visible_at) }}</td>
              <td>{{ row.channel || '—' }}</td>
              <td>{{ money(row.vs_hold) }}</td>
              <td>{{ money(row.vs_plan) }}</td>
              <td>{{ money(row.actual) }}</td>
              <td>{{ note(row) }}</td>
            </tr>
          </tbody>
        </table>
      </div>
    </details>
  </template>
</template>
