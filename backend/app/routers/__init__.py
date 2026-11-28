"""业务路由汇总：通用资源路由 + 跨模块会展引擎 + 批量物料预留。"""
from __future__ import annotations

from app.routers.resource import router as resource_router
from app.routers.exhibition_routes import exhibition_router
from app.routers.material_routes import router as material_router

# Match fixed exhibition / material paths before /api/{module}/{entry_id}.
ROUTERS = [exhibition_router, material_router, resource_router]
