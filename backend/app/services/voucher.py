"""停灌续作凭单领域服务。

凭单是暴雨停灌与恢复作业之间的凭据：
- 批量暂停时逐田开具「停灌凭单」，现场实际关闸后确认成「已停灌」；
- 田管进度依据续作凭单实际受理本田恢复作业的申请；
- 续作受理必须关联旧停灌凭单、实放记录与新核准用途，并以渠口安全停止为前提；
- 一份原计划同一时点只允许一张生效续作凭单，重复申请按原凭单返回。
"""
from __future__ import annotations

from typing import Any

from app.services.base import BaseModuleService
from app.store import store


class VoucherService(BaseModuleService):
    MODULE = "voucher"
    ENTITY = "停灌续作凭单"
    OPERATION_TERM = "现场关闸确认"
    ACTION_HOLD = None
    LIST_FIELDS = [
        "凭单编号", "凭单类型", "渠口编号", "田块编号", "灌溉安排ID", "关联旧停灌",
        "关联实放回执", "新核准用途", "关闸确认时间", "受理时间", "登记编号", "负责人",
        "生效版本", "备注说明",
    ]
    REQUIRED_FIELDS = ["凭单编号", "凭单类型", "渠口编号", "田块编号", "灌溉安排ID"]
    STATUS_ORDER = ["待关闸", "已停灌", "续作已受理", "已撤回"]
    ACTION_RULES = {"现场关闸确认": "已停灌", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = ["撤回记录"]

    def _next_id(self) -> int:
        return max((int(row.get("id", 0)) for row in store.rows(self.MODULE)), default=0) + 1

    def _next_code(self, prefix: str) -> str:
        rows = store.rows(self.MODULE)
        sequence = sum(1 for row in rows if str(row.get("凭单编号", "")).startswith(prefix)) + 1
        return f"{prefix}-{sequence:04d}"

    # ---- 成组暂停时由灌溉服务调用：逐田开具停灌凭单 ----
    def issue_stop_voucher(self, plan: dict[str, Any], reason: str) -> dict[str, Any]:
        entry = {
            "id": self._next_id(),
            "凭单编号": self._next_code("STOP"),
            "凭单类型": "停灌",
            "渠口编号": plan.get("渠口编号"),
            "田块编号": plan.get("田块编号"),
            "灌溉安排ID": plan.get("id"),
            "关联旧停灌": "",
            "关联实放回执": "",
            "新核准用途": "",
            "关闸确认时间": "",
            "受理时间": "",
            "登记编号": plan.get("登记编号", ""),
            "负责人": plan.get("负责人", ""),
            "生效版本": plan.get("生效版本", ""),
            "备注说明": reason,
            "status": "待关闸",
            "pending": True,
            "abnormal": False,
        }
        store.rows(self.MODULE).append(entry)
        return entry

    def find_stop_voucher(self, plan_id: int) -> dict[str, Any] | None:
        candidates = [
            row for row in store.rows(self.MODULE)
            if row.get("灌溉安排ID") == plan_id and row.get("凭单类型") == "停灌"
        ]
        return candidates[-1] if candidates else None

    def active_resume_voucher(self, plan_id: int) -> dict[str, Any] | None:
        return next((
            row for row in store.rows(self.MODULE)
            if row.get("灌溉安排ID") == plan_id
            and row.get("凭单类型") == "续作"
            and row.get("status") in ("待关闸", "已停灌", "续作已受理")
        ), None)

    def pending_gate_vouchers(self, outlet: str) -> list[dict[str, Any]]:
        # 只有停灌凭单需要现场关闸确认；续作凭单不参与渠口安全停止判定。
        return [
            row for row in store.rows(self.MODULE)
            if row.get("渠口编号") == outlet
            and row.get("status") == "待关闸"
            and row.get("凭单类型") == "停灌"
        ]

    # ---- 通用动作入口：关闸确认自带写事务，避免同模块事务嵌套自锁 ----
    def run_action(self, entry_id: int, action: str) -> tuple[dict[str, Any] | None, str]:
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
        if action == "现场关闸确认":
            return self.confirm_gate(entry_id)
        target = self.ACTION_RULES.get(action)
        if target is None:
            return None, f"动作「{action}」不属于{self.MODULE}可执行范围"
        with store.edit(self.MODULE):
            current = store.find(self.MODULE, entry_id)
            current["status"] = target
            current["pending"] = target not in ("续作已受理", self.STATUS_ORDER[-1])
            current["abnormal"] = action in self.NEGATIVE_ACTIONS
            return dict(current), f"{self.ENTITY}已{action}"

    # ---- 现场关闸确认：单张凭单确认，同步该田阀门状态 ----
    def confirm_gate(self, voucher_id: int) -> tuple[dict[str, Any] | None, str]:
        with store.edit(self.MODULE):
            voucher = store.find(self.MODULE, voucher_id)
            if voucher is None:
                return None, f"{self.ENTITY} {voucher_id} 不存在或已归档"
            if voucher.get("status") == "已撤回":
                return None, "该凭单已撤回，不能再确认关闸"
            if voucher.get("status") in ("已停灌", "续作已受理"):
                return dict(voucher), "现场关闸确认已登记，重复确认不重复生效"
            if voucher.get("凭单类型") != "停灌":
                return None, "续作凭单不办理现场关闸确认，请等待旧停灌凭单关闸后受理"
            from app.services.irrigate import now_text

            voucher["status"] = "已停灌"
            voucher["pending"] = False
            voucher["关闸确认时间"] = now_text()
            plan_id = voucher.get("灌溉安排ID")
            snapshot = dict(voucher)
        self._sync_valve_after_gate(plan_id)
        return snapshot, "现场关闸确认已登记，渠口该田阀门按实际关闭"

    def _sync_valve_after_gate(self, plan_id: int) -> None:
        with store.edit("irrigate"):
            plan = store.find("irrigate", plan_id)
            if plan is not None and plan.get("status") == "已暂停":
                plan["阀门状态"] = "关"

    # ---- 渠口整口关闸：一次现场关闸把该渠口全部待关闸凭单确认掉 ----
    def confirm_outlet_gate(self, outlet: str) -> dict[str, Any]:
        outlet = outlet.strip()
        pending = self.pending_gate_vouchers(outlet)
        if not pending:
            return {"ok": False, "message": f"渠口 {outlet} 没有待关闸确认的停灌凭单"}
        confirmed: list[dict[str, Any]] = []
        for voucher in pending:
            entry, _ = self.confirm_gate(int(voucher["id"]))
            if entry is not None:
                confirmed.append(entry)
        return {
            "ok": True,
            "message": f"渠口 {outlet} 现场关闸确认完成，共确认 {len(confirmed)} 张凭单",
            "confirmed": confirmed,
        }

    # ---- 持原凭据提交重排：先落续作凭单，再按渠口安全状态决定受理或挂起 ----
    def submit_reschedule(
        self,
        plan_id: int,
        new_purpose: str | None = None,
        receipt_nos: list[str] | None = None,
    ) -> dict[str, Any]:
        from app.services.irrigate import IrrigateService

        plan = store.find("irrigate", plan_id)
        if plan is None:
            return {"ok": False, "message": f"灌溉安排 {plan_id} 不存在或已归档"}

        existing = self.active_resume_voucher(plan_id)
        if existing is not None:
            # 重复提交第三田申请：仍挂在原续作凭单上，不另开新单。
            return {
                "ok": False,
                "message": "该田已有生效中的续作凭单，重复提交仍挂原凭单办理",
                "voucher": existing,
            }

        stop_voucher = self.find_stop_voucher(plan_id)
        if stop_voucher is None:
            return {"ok": False, "message": "缺少旧停灌凭单，无法提交恢复作业申请"}
        receipts = [str(r.get("回执编号", "")) for r in plan.get("实放回执", [])]
        requested_receipts = [r for r in (receipt_nos or []) if r]
        linked_receipts = requested_receipts or receipts
        unknown = [r for r in requested_receipts if r not in receipts]
        if unknown:
            return {"ok": False, "message": f"回执 {unknown} 不属于本灌溉安排，不能关联"}

        outlet = plan.get("渠口编号")
        outlet_view = IrrigateService().outlet_status(outlet)
        gate_ready = stop_voucher.get("status") == "已停灌"
        safe_stopped = bool(outlet_view.get("安全停止"))

        basis: list[str] = []
        basis.append(f"旧停灌凭单 {stop_voucher.get('凭单编号')}（状态：{stop_voucher.get('status')}）")
        if linked_receipts:
            basis.append(
                "实放回执 " + "、".join(linked_receipts)
                + f"，实放合计 {float(plan.get('实放水量方', 0)):g} 方"
            )
        else:
            basis.append("本田尚未实放，可按核准水量全额续作")
        basis.append(
            f"新核准用途：{new_purpose or '沿用原灌溉安排'}，"
            f"实际剩余 {float(plan.get('剩余水量方', 0)):g} 方"
        )

        with store.edit(self.MODULE):
            resume = {
                "id": self._next_id(),
                "凭单编号": self._next_code("RES"),
                "凭单类型": "续作",
                "渠口编号": outlet,
                "田块编号": plan.get("田块编号"),
                "灌溉安排ID": plan_id,
                "关联旧停灌": stop_voucher.get("凭单编号"),
                "关联实放回执": "、".join(linked_receipts),
                "新核准用途": new_purpose or "沿用原灌溉安排",
                "关闸确认时间": stop_voucher.get("关闸确认时间", ""),
                "受理时间": "",
                "登记编号": plan.get("登记编号", ""),
                "负责人": plan.get("负责人", ""),
                "生效版本": plan.get("生效版本", ""),
                "备注说明": "；".join(basis),
                "status": "待关闸",
                "pending": True,
                "abnormal": False,
            }
            store.rows(self.MODULE).append(resume)

        if not gate_ready or not safe_stopped:
            blockers = []
            if not gate_ready:
                blockers.append(f"旧停灌凭单 {stop_voucher.get('凭单编号')} 尚未现场关闸确认")
            if not safe_stopped:
                pending_codes = outlet_view.get("待关闸凭单") or []
                if pending_codes:
                    blockers.append("渠口仍有待关闸凭单：" + "、".join(pending_codes))
                else:
                    blockers.append("渠口尚未安全停止（仍有阀门未关）")
            return {
                "ok": False,
                "accepted": False,
                "message": "续作申请已挂原凭据等待，" + "；".join(blockers),
                "voucher": resume,
                "可领依据": basis,
                "blockers": blockers,
                "outlet": outlet_view,
            }

        accepted = self.accept_resume(int(resume["id"]))
        return {
            "ok": True,
            "accepted": True,
            "message": "渠口已安全停止，续作凭单已实际受理本田恢复作业申请",
            "voucher": accepted["voucher"],
            "可领依据": basis,
            "outlet": outlet_view,
        }

    # ---- 实际受理：关联旧停灌、实放与新核准用途，回写田管进度下一步 ----
    def accept_resume(self, voucher_id: int) -> dict[str, Any]:
        from app.services.irrigate import IrrigateService, now_text
        from app.services.progress import ProgressService

        with store.edit(self.MODULE):
            voucher = store.find(self.MODULE, voucher_id)
            if voucher is None:
                return {"ok": False, "message": f"{self.ENTITY} {voucher_id} 不存在或已归档"}
            if voucher.get("凭单类型") != "续作":
                return {"ok": False, "message": "只有续作凭单可以受理恢复作业申请"}
            if voucher.get("status") == "续作已受理":
                return {"ok": True, "message": "该续作凭单已受理，不重复受理", "voucher": voucher}

            plan_id = voucher.get("灌溉安排ID")
            stop_voucher = self.find_stop_voucher(plan_id)
            if stop_voucher is None or stop_voucher.get("status") != "已停灌":
                return {"ok": False, "message": "旧停灌凭单未完成现场关闸确认，暂不受理"}
            outlet_view = IrrigateService().outlet_status(voucher.get("渠口编号"))
            if not outlet_view.get("安全停止"):
                return {
                    "ok": False,
                    "message": "同一渠口尚未安全停止，不能受理本田恢复作业",
                    "outlet": outlet_view,
                }
            voucher["status"] = "续作已受理"
            voucher["pending"] = False
            voucher["受理时间"] = now_text()
            snapshot = dict(voucher)

        plan, reopen_message = IrrigateService().reopen_plan(plan_id)
        ProgressService().apply_resume_voucher(snapshot, reopen_message)
        return {"ok": True, "message": "恢复作业申请已实际受理", "voucher": snapshot, "plan": plan}
