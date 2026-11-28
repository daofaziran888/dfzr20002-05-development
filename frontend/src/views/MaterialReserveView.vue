<template>
  <section class="page" data-module="material-reserve">
    <header class="page-head">
      <div>
        <h2>批量物料预留</h2>
        <p class="page-desc">
          木构班从已审核方案的材料明细挑规格和数量，形成关联方案、可判断开工的施工领料批次；
          防火板/普通板各按审核规格扣量，重送只记首次扣量，节点收齐规定用料才算就绪。
        </p>
      </div>
      <div class="page-actions">
        <button class="btn primary" data-testid="open-create-batch" type="button" @click="openCreate">
          新建施工领料批次
        </button>
        <button class="btn" type="button" @click="reloadAll">刷新数据</button>
      </div>
    </header>

    <p v-if="message" class="error-text" :class="{ 'text-success': lastOk }">{{ message }}</p>

    <!-- 库房库存 -->
    <h3 class="section-title">库房库存（可领量 = 实物库存 − 预留锁定）</h3>
    <table class="data-table" data-testid="stock-table">
      <thead>
        <tr><th>物料名称</th><th>审核规格</th><th>实物库存</th><th>预留锁定</th><th>可领数量</th></tr>
      </thead>
      <tbody>
        <tr v-for="s in stocks" :key="`${s.物料名称}-${s.规格型号}`" :data-testid="`stock-${s.物料名称}`">
          <td>{{ s.物料名称 }}</td>
          <td>{{ s.规格型号 }}</td>
          <td>{{ s.库存数量 }}</td>
          <td>{{ s.预留数量 }}</td>
          <td :class="s.可领数量 <= 0 ? 'text-danger' : 'text-success'">{{ s.可领数量 }}</td>
        </tr>
      </tbody>
    </table>

    <!-- 隔壁班防火板可领结论 -->
    <h3 class="section-title">隔壁班防火板查询（未交割预留不可动用）</h3>
    <table class="data-table" data-testid="fireboard-table">
      <thead>
        <tr><th>物料名称</th><th>规格</th><th>实物库存</th><th>未交割锁定</th><th>隔壁班可领</th><th>结论</th></tr>
      </thead>
      <tbody>
        <tr v-for="f in fireboards" :key="`${f.物料名称}-${f.规格型号}`">
          <td>{{ f.物料名称 }}</td>
          <td>{{ f.规格型号 }}</td>
          <td>{{ f.实物库存 }}</td>
          <td>{{ f.未交割预留锁定 }}</td>
          <td :class="f.隔壁班可领 > 0 ? 'text-success' : 'text-danger'">{{ f.隔壁班可领 }}</td>
          <td>{{ f.可领走 ? `最多可领 ${f.隔壁班可领} 件，锁定部分不可动用` : '已被预留锁定，无可领余量' }}</td>
        </tr>
      </tbody>
    </table>

    <!-- 库房操作：其他班组领用 / 补货入账 -->
    <div class="ops-grid">
      <form class="info-card" @submit.prevent="onPickup">
        <h4>其他班组领用（消耗实物，不动预留锁）</h4>
        <label class="create-field"><span>班组</span><input v-model="pickup.team" placeholder="如 隔壁班" required /></label>
        <label class="create-field"><span>物料名称</span><input v-model="pickup.material_name" placeholder="如 角接头" required /></label>
        <label class="create-field"><span>规格型号</span><input v-model="pickup.spec" placeholder="如 CJ-40" required /></label>
        <label class="create-field"><span>数量</span><input v-model.number="pickup.qty" type="number" min="1" required /></label>
        <button class="btn" data-testid="submit-pickup" type="submit">班组领走</button>
      </form>

      <form class="info-card" @submit.prevent="onRestock">
        <h4>补货节点入账（增加实物，等待批可续领）</h4>
        <label class="create-field"><span>物料名称</span><input v-model="restockForm.material_name" placeholder="如 角接头" required /></label>
        <label class="create-field"><span>规格型号</span><input v-model="restockForm.spec" placeholder="如 CJ-40" required /></label>
        <label class="create-field"><span>补货数量</span><input v-model.number="restockForm.qty" type="number" min="1" required /></label>
        <button class="btn primary" data-testid="submit-restock" type="submit">补货入账</button>
      </form>
    </div>

    <!-- 领料批次 -->
    <h3 class="section-title">施工领料批次</h3>
    <table class="data-table" data-testid="batch-table">
      <thead>
        <tr>
          <th>领用单号</th><th>关联展位/方案</th><th>施工节点</th><th>申请班组</th>
          <th>明细（申请/锁定/等待/实发）</th><th>状态</th><th>节点门禁</th><th>操作</th>
        </tr>
      </thead>
      <tbody>
        <tr v-for="b in batches" :key="b.id" :data-testid="`batch-${b.id}`">
          <td>{{ b.领用单号 }}</td>
          <td>{{ b.关联展位 }} / 方案{{ b.关联方案id }}</td>
          <td>{{ b.施工节点 }}</td>
          <td>{{ b.申请班组 }}</td>
          <td>
            <div v-for="l in b.明细" :key="`${l.物料名称}-${l.规格型号}`" class="line-cell">
              {{ l.物料名称 }}（{{ l.规格型号 }}）
              申{{ l.申请数量 }} / 锁{{ l.预留数量 }} / 等{{ l.等待数量 }} / 发{{ l.实发数量 }}
              <span :class="l.line_status === '等待补货' ? 'text-danger' : 'text-success'">{{ l.line_status }}</span>
            </div>
          </td>
          <td>{{ b.status }}</td>
          <td>
            <button class="link" type="button" @click="openGate(b.id)">查看门禁</button>
            <button class="link" type="button" @click="openWarehouse(b.id)">库房视角</button>
          </td>
          <td class="row-actions">
            <button v-if="b.status === '草稿'" class="link" data-testid="reserve" type="button" @click="doAction(reserveBatch, b.id)">提交预留</button>
            <button v-if="b.status === '预留中'" class="link" data-testid="resend" type="button" @click="doAction(resendBatch, b.id)">重送单号</button>
            <button v-if="b.status === '预留中'" class="link" data-testid="issue" type="button" @click="doAction(issueBatch, b.id)">交割发料</button>
            <button v-if="b.status === '预留中'" class="link" data-testid="continue" type="button" @click="doAction(continueBatch, b.id)">原号续领</button>
          </td>
        </tr>
        <tr v-if="!batches.length">
          <td colspan="8" class="empty-state">暂无领料批次，点击右上角新建</td>
        </tr>
      </tbody>
    </table>

    <!-- 扣量流水 -->
    <h3 class="section-title">扣量流水（重送只记首次扣量，可审计）</h3>
    <table class="data-table" data-testid="ledger-table">
      <thead>
        <tr><th>流水号</th><th>领用单号</th><th>动作</th><th>物料/规格</th><th>申请</th><th>扣减</th><th>实发</th><th>库存余量</th><th>班组</th><th>说明</th></tr>
      </thead>
      <tbody>
        <tr v-for="e in ledger" :key="e.id">
          <td>{{ e.id }}</td>
          <td>{{ e.领用单号 }}</td>
          <td>{{ e.动作类型 }}</td>
          <td>{{ e.物料名称 }} / {{ e.规格型号 }}</td>
          <td>{{ e.申请数量 }}</td>
          <td :class="e.扣减数量 === 0 ? 'text-success' : ''">{{ e.扣减数量 }}</td>
          <td>{{ e.实发数量 }}</td>
          <td>{{ e.库存余量 }}</td>
          <td>{{ e.申请班组 }}</td>
          <td>{{ e.备注说明 }}</td>
        </tr>
        <tr v-if="!ledger.length"><td colspan="10" class="empty-state">暂无流水</td></tr>
      </tbody>
    </table>

    <!-- 新建批次弹窗 -->
    <div v-if="showCreate" class="modal-backdrop" data-testid="create-modal">
      <form class="modal" @submit.prevent="onCreate">
        <h3>新建施工领料批次</h3>
        <label class="create-field"><span>已审核方案 ID</span><input v-model.number="form.design_id" type="number" required /></label>
        <label class="create-field"><span>施工进度节点（判断开工）</span><input v-model="form.construction_node" placeholder="如 木构墙体搭建" required /></label>
        <label class="create-field"><span>申请班组</span><input v-model="form.team" placeholder="如 木构班" required /></label>
        <label class="create-field"><span>领用单号（可空，自动生成）</span><input v-model="form.requisition_no" placeholder="如 REQ-2026-01" /></label>

        <h4>材料明细（仅限该方案审核规格）</h4>
        <div v-for="(item, idx) in form.items" :key="idx" class="line-editor">
          <input v-model="item.物料名称" placeholder="物料名称" required />
          <input v-model="item.规格型号" placeholder="审核规格" required />
          <input v-model.number="item.申请数量" type="number" min="1" placeholder="数量" required />
          <button class="btn ghost" type="button" @click="form.items.splice(idx, 1)">删除</button>
        </div>
        <button class="btn" type="button" @click="addLine">添加一种物料</button>

        <div class="page-actions" style="margin-top: 12px">
          <button class="btn" type="button" @click="showCreate = false">取消</button>
          <button class="btn primary" data-testid="submit-batch" type="submit">建立批次</button>
        </div>
      </form>
    </div>

    <!-- 门禁/库房视角弹窗 -->
    <div v-if="detail" class="modal-backdrop" data-testid="detail-modal" @click.self="detail = null">
      <div class="modal">
        <h3>{{ detailTitle }}</h3>
        <pre class="json-pre">{{ detail }}</pre>
        <div class="page-actions"><button class="btn primary" type="button" @click="detail = null">关闭</button></div>
      </div>
    </div>
  </section>
</template>

<script setup lang="ts">
import { onMounted, ref } from 'vue'

import {
  continueBatch,
  createBatch,
  fetchBatches,
  fetchCrossTeamFireboard,
  fetchLedger,
  fetchNodeGate,
  fetchStocks,
  fetchWarehouseView,
  issueBatch,
  resendBatch,
  reserveBatch,
  restock,
  teamPickup,
  type BatchItemInput,
  type FireboardAvailability,
  type LedgerEntry,
  type MaterialBatch,
  type StockRow,
} from '@/api/material-reserve-client'

const stocks = ref<StockRow[]>([])
const fireboards = ref<FireboardAvailability[]>([])
const batches = ref<MaterialBatch[]>([])
const ledger = ref<LedgerEntry[]>([])
const message = ref('')
const lastOk = ref(false)
const showCreate = ref(false)
const detail = ref<string | null>('')
const detailTitle = ref('')

const form = ref<{
  design_id: number
  construction_node: string
  team: string
  requisition_no: string
  items: BatchItemInput[]
}>({
  design_id: 4,
  construction_node: '木构墙体搭建',
  team: '木构班',
  requisition_no: '',
  items: [
    { 物料名称: '防火板', 规格型号: 'FPB-12mm', 申请数量: 8 },
    { 物料名称: '角接头', 规格型号: 'CJ-40', 申请数量: 10 },
  ],
})

const pickup = ref({ team: '隔壁班', material_name: '角接头', spec: 'CJ-40', qty: 6 })
const restockForm = ref({ material_name: '角接头', spec: 'CJ-40', qty: 6 })

function notify(ok: boolean, text: string) {
  lastOk.value = ok
  message.value = text
}

function openCreate() {
  showCreate.value = true
}

function addLine() {
  form.value.items.push({ 物料名称: '', 规格型号: '', 申请数量: 1 })
}

async function reloadAll() {
  try {
    const [s, f, b, l] = await Promise.all([
      fetchStocks(),
      fetchCrossTeamFireboard(),
      fetchBatches(),
      fetchLedger(),
    ])
    stocks.value = s
    fireboards.value = f
    batches.value = b
    ledger.value = l
  } catch (error) {
    notify(false, error instanceof Error ? error.message : '数据加载失败')
  }
}

async function onCreate() {
  const result = await createBatch({
    design_id: form.value.design_id,
    construction_node: form.value.construction_node,
    team: form.value.team,
    requisition_no: form.value.requisition_no || undefined,
    items: form.value.items,
  })
  if (!result.ok) {
    notify(false, result.reason ?? '建批失败')
    return
  }
  showCreate.value = false
  notify(true, '施工领料批次已建立（草稿），可提交预留')
  await reloadAll()
}

async function doAction(action: (id: number) => Promise<{ ok: boolean; reason?: string }>, id: number) {
  const result = await action(id)
  notify(result.ok, result.reason ?? (result.ok ? '操作成功' : '操作失败'))
  await reloadAll()
}

async function onPickup() {
  const result = await teamPickup(pickup.value)
  notify(result.ok, result.reason ?? '领用完成')
  await reloadAll()
}

async function onRestock() {
  const result = await restock(restockForm.value)
  notify(result.ok, result.reason ?? '补货完成')
  await reloadAll()
}

async function openGate(id: number) {
  detailTitle.value = '进度节点用料门禁'
  detail.value = JSON.stringify(await fetchNodeGate(id), null, 2)
}

async function openWarehouse(id: number) {
  detailTitle.value = '库房视角（能取走 / 在等待 / 防火板锁定）'
  detail.value = JSON.stringify(await fetchWarehouseView(id), null, 2)
}

onMounted(reloadAll)
</script>

<style scoped>
.section-title { margin: 20px 0 8px; font-size: 15px; }
.ops-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 12px; margin: 12px 0; }
.info-card { background: #f8f9fa; border: 1px solid var(--border); border-radius: 8px; padding: 14px; }
.info-card h4 { margin: 0 0 10px; }
.line-cell { font-size: 12px; line-height: 1.7; }
.line-editor { display: grid; grid-template-columns: 1.4fr 1.2fr 0.7fr auto; gap: 8px; margin-bottom: 8px; }
.json-pre { background: #1e293b; color: #e2e8f0; padding: 12px; border-radius: 6px; font-size: 12px; max-height: 60vh; overflow: auto; }
.text-success { color: #16a34a; }
.text-danger { color: #dc2626; }
</style>
