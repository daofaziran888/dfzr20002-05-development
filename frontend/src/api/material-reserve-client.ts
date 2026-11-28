/** 批量物料预留 API：施工领料批次、库存锁定、补货续领、节点门禁与库房视角。 */
import { request } from './client'

const BASE = '/api/material-reserve'

export interface StockRow {
  物料名称: string
  规格型号: string
  库存数量: number
  预留数量: number
  可领数量: number
}

export interface BatchLine {
  物料名称: string
  规格型号: string
  申请数量: number
  预留数量: number
  等待数量: number
  实发数量: number
  line_status: string
}

export interface MaterialBatch {
  id: number
  status: string
  领用单号: string
  关联方案id: number
  关联展位: string
  施工节点: string
  申请班组: string
  明细: BatchLine[]
  登记编号: string
  负责人: string
  备注说明: string
}

export interface BatchItemInput {
  物料名称: string
  规格型号: string
  申请数量: number
}

export interface NodeGate {
  ok: boolean
  ready: boolean
  construction_node: string
  requisition_no: string
  total_required: number
  total_issued: number
  missing: { 物料名称: string; 规格型号: string; 申请数量: number; 实发数量: number; 缺口: number }[]
  reason: string
}

export interface FireboardAvailability {
  物料名称: string
  规格型号: string
  实物库存: number
  未交割预留锁定: number
  隔壁班可领: number
  可领走?: boolean
  结论?: string
}

export interface LedgerEntry {
  id: number
  批次id: number
  领用单号: string
  动作类型: string
  物料名称: string
  规格型号: string
  申请数量: number
  预留数量: number
  实发数量: number
  扣减数量: number
  库存余量: number
  申请班组: string
  备注说明: string
}

interface ApiResult {
  ok: boolean
  reason?: string
  [key: string]: unknown
}

async function post(path: string, body?: unknown): Promise<ApiResult> {
  const response = await request(`${BASE}${path}`, {
    method: 'POST',
    body: JSON.stringify(body ?? {}),
  })
  return (await response.json()) as ApiResult
}

async function get(path: string): Promise<ApiResult> {
  const response = await request(`${BASE}${path}`)
  return (await response.json()) as ApiResult
}

export async function fetchStocks(): Promise<StockRow[]> {
  const j = await get('/stocks')
  return (j.items as StockRow[]) ?? []
}

export async function fetchCrossTeamFireboard(): Promise<FireboardAvailability[]> {
  const j = await get('/fireboard/cross-team')
  return (j.items as FireboardAvailability[]) ?? []
}

export async function createBatch(payload: {
  design_id: number
  construction_node: string
  team: string
  requisition_no?: string
  owner?: string
  items: BatchItemInput[]
}): Promise<ApiResult> {
  return post('/batches', payload)
}

export const reserveBatch = (id: number) => post(`/batches/${id}/reserve`)
export const resendBatch = (id: number) => post(`/batches/${id}/resend`)
export const issueBatch = (id: number) => post(`/batches/${id}/issue`)
export const continueBatch = (id: number) => post(`/batches/${id}/continue`)

export async function teamPickup(payload: {
  team: string
  material_name: string
  spec: string
  qty: number
}): Promise<ApiResult> {
  return post('/pickup', payload)
}

export async function restock(payload: {
  material_name: string
  spec: string
  qty: number
  operator?: string
}): Promise<ApiResult> {
  return post('/restock', payload)
}

export async function fetchNodeGate(id: number): Promise<NodeGate> {
  return (await get(`/batches/${id}/node-gate`)) as unknown as NodeGate
}

export async function fetchWarehouseView(id: number): Promise<ApiResult> {
  return get(`/batches/${id}/warehouse-view`)
}

export async function fetchLedger(batchId?: number): Promise<LedgerEntry[]> {
  const qs = batchId == null ? '' : `?batch_id=${batchId}`
  const j = await get(`/ledger${qs}`)
  return (j.items as LedgerEntry[]) ?? []
}

export async function fetchBatches(): Promise<MaterialBatch[]> {
  const response = await request('/api/material_batch?size=200')
  const j = (await response.json()) as { items: MaterialBatch[] }
  return j.items ?? []
}
