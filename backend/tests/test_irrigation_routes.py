"""HTTP 路由层冒烟：直接调用路由函数，验证新端点装配、载荷校验与响应契约。"""
from __future__ import annotations

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from tests.support import reset_store  # noqa: E402

reset_store("workbench-route-")

from fastapi import HTTPException  # noqa: E402

from app.routers import business, resource  # noqa: E402
from app.schemas import (  # noqa: E402
    ActionPayload,
    BatchPausePayload,
    ReleasePayload,
    ReschedulePayload,
)
from app.store import store  # noqa: E402


class EmptyRequest:
    """路由直接调用时替代 FastAPI Request：query_params 为空映射。"""

    query_params: dict = {}


class IrrigationRouterTest(unittest.TestCase):
    def setUp(self) -> None:
        reset_store("workbench-route-")

    def test_route_chain(self) -> None:
        request = EmptyRequest()
        # 通用资源列表能读到新字段（显式传入全部参数，绕过 FastAPI Query 默认对象）。
        page = resource.list_entries(
            "irrigate", request=request, keyword=None, status=None, page=1, size=20)
        self.assertEqual(page.total, 4)
        self.assertIn("渠口编号", page.items[0])

        # 批量暂停。
        paused = business.irrigate_batch_pause(
            BatchPausePayload(plan_ids=[1, 2, 3], reason="暴雨"))
        self.assertTrue(paused["ok"])
        self.assertEqual({p["plan_id"] for p in paused["paused"]}, {2, 3})

        # 凭单模块已纳入通用资源路由。
        vouchers_page = resource.list_entries(
            "voucher", request=request, keyword=None, status="待关闸", page=1, size=20)
        self.assertEqual(vouchers_page.total, 2)

        # 关闸确认可以走通用动作接口。
        stop_id = vouchers_page.items[0]["id"]
        action_result = resource.run_action(
            "voucher", int(stop_id), ActionPayload(action="现场关闸确认"))
        self.assertTrue(action_result.ok, action_result.message)

        # 续作重排挂起。
        reschedule = business.voucher_submit_reschedule(
            ReschedulePayload(plan_id=3, new_purpose="积水处置后续灌"))
        self.assertFalse(reschedule["ok"])
        self.assertIn("blockers", reschedule)

        # 整口关闸。
        gate = business.voucher_confirm_outlet_gate(type("P", (), {"outlet": "KQ-01"})())
        self.assertTrue(gate["ok"])

        # 再次提交续作 → 实际受理。
        accepted = business.voucher_submit_reschedule(
            ReschedulePayload(plan_id=3, new_purpose="积水处置后续灌"))
        # 第一次调用已建续作凭单，重复提交返回原凭单；先受理它再验证。
        if not accepted.get("accepted"):
            resume_id = accepted["voucher"]["id"]
            from app.services import SERVICES
            accept = SERVICES["voucher"].accept_resume(int(resume_id))
            self.assertTrue(accept["ok"], accept.get("message"))
        else:
            self.assertTrue(accepted["ok"])

        # 实放上报走路由：回执幂等。
        rel = business.irrigate_register_release(
            3, ReleasePayload(receipt_no="RR-T3-X1", amount=5))
        self.assertTrue(rel["ok"], rel["message"])
        dup = business.irrigate_register_release(
            3, ReleasePayload(receipt_no="RR-T3-X1", amount=5))
        self.assertTrue(dup["ok"])
        self.assertIn("只取原 5 方", dup["message"])

        # 渠口状态与田管下一步。
        outlet = business.irrigate_outlet_status("KQ-01")
        self.assertTrue(outlet["ok"])
        next_step = business.progress_field_next_step("T-003")
        self.assertTrue(next_step["ok"])
        self.assertTrue(next_step["依据"])

    def test_unknown_outlet_404(self) -> None:
        with self.assertRaises(HTTPException) as ctx:
            business.irrigate_outlet_status("NOPE")
        self.assertEqual(ctx.exception.status_code, 404)

    def test_unknown_module_404(self) -> None:
        with self.assertRaises(HTTPException):
            resource.require_service("not-a-module")


if __name__ == "__main__":
    unittest.main()
