"""业务路由汇总：所有模块共用一套资源路由，由领域服务完成分派。"""
from __future__ import annotations

from app.routers import business, resource

# 业务路由的固定路径必须排在通用资源动态路由之前，否则 /api/{module}/{entry_id}
# 会把 /api/business/... 截胡并因 entry_id 非整数返回 422。
ROUTERS = [business, resource]
