import { h, render } from 'vue'
import PerformanceReport from './PerformanceReport.vue'
import type { Report } from './report'

export function clearPerformance(root: HTMLElement) {
  render(null, root)
}

export function renderPerformance(root: HTMLElement, result: Report) {
  render(h(PerformanceReport, { result }), root)
}
