# 会展布展协作平台

策展人、设计师和施工团队共同编排展位布局、展品运输与搭建进度，按同一版执行方案完成布展交付。

这是一个前后端分离的管理平台：前端 Vue 3 + Vite + TypeScript，后端 FastAPI（Python）。
两边各自独立启动，前端 dev server 已关掉自动打开页面，启动后按终端打印的地址手工打开。

## 目录结构

```text
.
├── frontend/                 Vue 3 + Vite + TypeScript 前端
│   ├── src/views/WorkbenchView.vue|tsx  全部模块共享工作台
│   ├── src/views/MaterialReserveView.vue  批量物料预留专属工作台
│   ├── src/api/material-reserve-client.ts 批量预留接口封装
│   ├── src/data/modules.ts              18个业务模块配置
│   └── vite.config.ts        dev server 配置（open: false）
├── backend/                  FastAPI（Python） 后端
│   ├── app/routers/resource.py  通用查询/导出/登记/动作接口
│   ├── app/routers/material_routes.py 批量预留专属路由
│   ├── app/services/<key>.py    每个模块独立领域逻辑
│   ├── app/services/material_reserve.py 批量预留/扣量/门禁引擎
│   ├── app/services/base.py     共享服务骨架
│   └── app/store.py          内存数据仓库与示例数据
├── .gitignore
└── docker-compose.yml
```

## 启动

### 后端

```bash
cd backend
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
./run.sh
```

健康检查：`curl http://127.0.0.1:8000/api/health`

### 前端

```bash
cd frontend
npm ci
npm run dev
```

前端默认监听 `http://127.0.0.1:5173/`，dev server 不会自动打开浏览器，
需要自己访问。`/api` 由 vite 代理到后端 `http://127.0.0.1:8000`。

## 业务模块

| 模块 | 目录 | 业务对象 | 主要字段 |
| --- | --- | --- | --- |
| 场馆规划 | `venue` | 场馆 | 场馆名称、可用面积、层高限制 |
| 展位编排 | `booth` | 展位 | 展位编号、面积尺寸、开口方向 |
| 参展商管理 | `exhibitor` | 参展商 | 企业名称、展品类别、联系人 |
| 方案设计 | `design` | 设计方案 | 设计风格、结构材料、搭建高度 |
| 搭建物料 | `material` | 物料 | 物料名称、规格型号、配额数量 |
| 展品运输 | `transport` | 运输单 | 展品名称、运输方式、预计到达 |
| 搭建进度 | `construction` | 进度节点 | 节点名称、计划日期、完成日期 |
| 用电配置 | `electrical` | 用电回路 | 回路编号、额定功率、所属展位 |
| 安全巡检 | `safety` | 巡检记录 | 检查点位、隐患等级、整改措施 |
| 灯光编排 | `lighting` | 灯光方案 | 灯位坐标、色温设定、光束角度 |
| 影音布置 | `audio_visual` | 影音设备 | 设备型号、安装位置、信号线路 |
| 家具配置 | `furniture` | 家具方案 | 家具类型、摆放位置、数量需求 |
| 导视系统 | `signage` | 导视牌 | 指示内容、安装点位、尺寸规格 |
| 验收清单 | `checklist` | 验收项 | 验收条目、验收标准、负责班组 |
| 变更指令 | `change_order` | 变更单 | 变更内容、影响展位、施工班组 |
| 布展排期 | `schedule` | 排期计划 | 活动名称、布展起始、撤展截止 |
| 交场确认 | `handover` | 交场单 | 交出班组、接收人员、遗留事项 |
| 突发事件 | `incident` | 事件记录 | 事件类型、发生位置、处置班组 |
| 批量预留 | `material_batch` | 施工领料批次 | 领用单号、关联方案、施工节点、材料明细 |

## 批量物料预留

搭建物料从「单件领用」扩展为「批量预留」：木构班从**已审核方案的材料明细**里挑规格和数量，
生成关联到该方案、可供搭建进度判断开工的施工领料批次。规则集中在
`backend/app/services/material_reserve.py`，专属路由在 `app/routers/material_routes.py`，
前端专属工作台为 `frontend/src/views/MaterialReserveView.vue`（导航「批量预留」，路由 `/material-reserve`）。

- **按审核规格扣量**：防火板、普通板必须各按审核规格独立扣量，规格不在审核材料明细内直接拒绝、禁止替用。
- **库存两量分离**：`material_stock` 区分「库存数量」（实物）与「预留数量」（已锁定未交割），
  可领量 = 库存数量 − 预留数量；预留只加锁，交割才出实物。
- **同批两种库存结果**：能取走的料进入「可交割」，库存不足的料进入「等待补货」，整批不因单项缺货失败。
- **重送幂等**：同一领用单号重送只回放第一次的扣量，逐物料记一条零扣量「重送预留」流水，库存不重复扣减。
- **跨班组锁定**：其他班组领用只消耗实物、不能动用任何批次未交割的预留锁；
  `GET /api/material-reserve/fireboard/cross-team` 给出隔壁班对未交割防火板的可领量。
- **节点用料门禁**：进度节点必须收齐批次规定用料（实发数量达申请数量）才算就绪，等待补货会卡住开工。
- **补货续领**：`POST /restock` 入账后，批次用最初领用号 `POST /batches/{id}/continue` 续领并交割，
  返回实发数量与节点核对结论。
- **全程留痕**：`material_ledger` 记录首次预留、重送、交割、班组领走、补货、续领全部扣量流水。

专用接口前缀 `/api/material-reserve`；批次列表/导出仍走通用资源路由 `/api/material_batch`。

## 约定

- 全部模块共享`frontend/src/views/WorkbenchView.vue|tsx`和一套资源路由。
- 每个模块仍保留独立`backend/app/services/<模块>.py`；纯前端保留
  `frontend/src/domain/<模块>.ts`，用于承载真实业务差异并维持36题位容量。
- 列表接口统一返回 `{ items, total, page, size }`，动作接口统一返回 `{ ok, message }`。
- 状态流转只允许在 `app/services` 里改，路由层不做业务判断。

领域：应用开发
子方向：web前端/全栈开发
