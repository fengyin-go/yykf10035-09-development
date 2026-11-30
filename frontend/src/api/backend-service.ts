import { request } from './client'
import { moduleMeta } from '@/data/modules'
import type { ActionResult, EntryRow, OverviewResult, PageResult } from '@/data/types'

export { moduleMeta }

export async function listEntries(
  key: string,
  filters: Record<string, string> = {},
): Promise<PageResult> {
  const query = new URLSearchParams(filters).toString()
  const response = await request(`/api/${key}?${query}`)
  if (!response.ok) throw new Error('业务数据读取失败')
  return await response.json()
}

export async function createEntry(
  key: string,
  values: Record<string, string>,
): Promise<ActionResult> {
  const response = await request(`/api/${key}`, {
    method: 'POST',
    body: JSON.stringify({ values }),
  })
  return await response.json()
}

export async function runAction(
  key: string,
  id: number,
  action: string,
  remark?: string,
): Promise<ActionResult> {
  const response = await request(`/api/${key}/${id}/actions`, {
    method: 'POST',
    body: JSON.stringify({ action, remark: remark ?? null }),
  })
  return await response.json()
}

export async function downloadEntries(
  key: string,
  filters: Record<string, string> = {},
): Promise<void> {
  const query = new URLSearchParams(filters).toString()
  const response = await request(`/api/${key}/export?${query}`)
  if (!response.ok) throw new Error('业务数据导出失败')
  const url = URL.createObjectURL(await response.blob())
  const anchor = document.createElement('a')
  anchor.href = url
  anchor.download = `${key}.csv`
  document.body.appendChild(anchor)
  anchor.click()
  document.body.removeChild(anchor)
  URL.revokeObjectURL(url)
}

export async function loadOverview(): Promise<OverviewResult> {
  const response = await request('/api/overview')
  if (!response.ok) throw new Error('运营概览读取失败')
  return await response.json()
}

// ---------------- 备用观测接替跨模块流程 ----------------

export type BackupSwitchSubmitPayload = {
  station_code: string
  equipment: string
  coverage_start: string
  coverage_end: string
  operator: string
  origin_equipment?: string
  reason?: string
  remark?: string
}

export async function submitBackupSwitch(
  payload: BackupSwitchSubmitPayload,
): Promise<ActionResult> {
  const response = await request('/api/cross/backup-switch/submit', {
    method: 'POST',
    body: JSON.stringify(payload),
  })
  const data = await response.json()
  if (!response.ok) throw new Error(data?.detail ?? '接替单提交失败')
  return data
}

export async function changeBackupEquipment(
  orderId: number,
  payload: { new_equipment: string; operator: string; reason: string; coverage_start?: string; coverage_end?: string },
): Promise<ActionResult> {
  const response = await request(`/api/cross/backup-switch/${orderId}/change`, {
    method: 'POST',
    body: JSON.stringify(payload),
  })
  const data = await response.json()
  if (!response.ok) throw new Error(data?.detail ?? '接替切换失败')
  return data
}

export async function fetchStationAssignment(stationCode: string) {
  const response = await request(`/api/cross/backup-switch/station/${stationCode}/assignment`)
  if (!response.ok) throw new Error('站点接替信息读取失败')
  return await response.json()
}

export async function fetchEquipmentObservationBlock(equipment: string) {
  const response = await request(`/api/cross/backup-switch/equipment/${encodeURIComponent(equipment)}/observation-block`)
  if (!response.ok) throw new Error('设备观测占用查询失败')
  return await response.json()
}

export async function fetchMaintenanceDecisions(equipmentId?: number) {
  const query = equipmentId ? `?equipment_id=${equipmentId}` : ''
  const response = await request(`/api/cross/capacity/maintenance-decisions${query}`)
  if (!response.ok) throw new Error('保养审批留痕读取失败')
  return await response.json()
}
