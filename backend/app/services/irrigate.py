"""灌溉安排领域服务。

在通用资源骨架之上承载暴雨场景的领域规则：
- 同一渠口多田可成组批量暂停，逐田开具停灌续作凭单；
- 实放水量凭回执幂等入账，已实放部分不能再当作剩余水量发出；
- 完工的田保留真实结束时间与实放量，不受成组暂停影响；
- 渠口是否安全停止只认现场关闸确认，未核读数不得当作无实放。
"""
from __future__ import annotations

from datetime import datetime
from typing import Any

from app.services.base import BaseModuleService
from app.store import store

# 可被成组暂停的在途灌溉状态；已完工与已暂停都不在此列。
PAUSABLE_STATUSES = ("已确认", "灌溉中")
# 允许继续上报实放的状态。
RELEASING_STATUSES = ("灌溉中", "待续作")


def now_text() -> str:
    return datetime.now().isoformat(timespec="minutes")


def to_number(value: Any) -> float:
    """水量字段允许前端以字符串提交，统一转成数值参与核算。"""
    if value in (None, ""):
        return 0.0
    if isinstance(value, (int, float)):
        return float(value)
    return float(str(value).strip())


class IrrigateService(BaseModuleService):
    MODULE = "irrigate"
    ENTITY = "灌溉安排"
    OPERATION_TERM = "确认灌溉"
    ACTION_HOLD = None
    LIST_FIELDS = [
        "灌溉日期", "灌溉方式", "渠口编号", "田块编号", "核准水量方", "实放水量方",
        "剩余水量方", "实放结束时间", "阀门状态", "登记编号", "负责人", "生效版本", "备注说明",
    ]
    REQUIRED_FIELDS = ["灌溉日期", "灌溉方式", "渠口编号", "田块编号", "核准水量方"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "灌溉中", "已暂停", "待续作", "已完工", "已撤回"]
    ACTION_RULES = {"确认灌溉": "已确认", "提交确认": "待确认", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = ["撤回记录"]

    # ---- 通用动作：完工/暂停后的计划不允许被普通状态动作回退 ----
    def _run_action(self, entry_id: int, action: str) -> tuple[dict[str, Any] | None, str]:
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
        if entry.get("status") in ("已暂停", "待续作"):
            return None, "该灌溉安排已进入停灌续作流程，请在停灌续作凭单中办理关闸确认或续作"
        if entry.get("status") == "已完工":
            return None, "该灌溉安排已实际完工，完工记录与实放量不可回退"
        return super()._run_action(entry_id, action)

    def _create_entry(self, values: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str]]:
        missing = [
            field for field in self.REQUIRED_FIELDS
            if not str(values.get(field) or "").strip()
        ]
        if missing:
            return None, missing
        try:
            approved = to_number(values.get("核准水量方"))
        except ValueError:
            return None, ["核准水量方"]
        if approved <= 0:
            return None, ["核准水量方"]
        rows = store.rows(self.MODULE)
        entry = {"id": max((int(row.get("id", 0)) for row in rows), default=0) + 1}
        entry.update({field: values.get(field) for field in self.LIST_FIELDS})
        entry["核准水量方"] = approved
        entry["实放水量方"] = 0.0
        entry["剩余水量方"] = approved
        entry["实放结束时间"] = ""
        entry["阀门状态"] = "关"
        entry["实放回执"] = []
        entry["status"] = self.STATUS_ORDER[0]
        entry["pending"] = True
        entry["abnormal"] = False
        rows.append(entry)
        return entry, []

    # ---- 批量暂停：同一渠口选中的多田成组停下，逐田出停灌凭单 ----
    def batch_pause(
        self, plan_ids: list[int], reason: str | None = None
    ) -> dict[str, Any]:
        from app.services.voucher import VoucherService

        plan_ids = list(dict.fromkeys(int(pid) for pid in plan_ids))
        if not plan_ids:
            return {"ok": False, "message": "未选择任何灌溉安排，无法成组暂停"}
        missing = [pid for pid in plan_ids if store.find(self.MODULE, pid) is None]
        if missing:
            return {"ok": False, "message": f"灌溉安排 {missing} 不存在或已归档"}

        paused_plans: list[dict[str, Any]] = []
        skipped: list[dict[str, Any]] = []
        with store.edit(self.MODULE):
            rows = store.rows(self.MODULE)
            for pid in plan_ids:
                plan = next(row for row in rows if row["id"] == pid)
                status = plan.get("status")
                if status == "已完工":
                    # 先实际灌完的田：完工记录与实放量原样保留，不进暂停组。
                    skipped.append({
                        "plan_id": pid, "田块编号": plan.get("田块编号"),
                        "原因": "已实际完工，沿用既有完工记录与实放量",
                    })
                    continue
                if status == "已暂停":
                    skipped.append({
                        "plan_id": pid, "田块编号": plan.get("田块编号"),
                        "原因": "已处于停灌暂停，等待关闸确认，勿重复暂停",
                    })
                    continue
                if status not in PAUSABLE_STATUSES:
                    skipped.append({
                        "plan_id": pid, "田块编号": plan.get("田块编号"),
                        "原因": f"当前状态「{status}」不在可暂停范围",
                    })
                    continue
                plan["status"] = "已暂停"
                plan["pending"] = True
                # 阀门状态、实放量、结束时间一律不动：关闸要等现场确认。
                paused_plans.append(dict(plan))

        if not paused_plans:
            return {
                "ok": False,
                "message": "所选灌溉安排均无需暂停",
                "skipped": skipped,
            }

        # 凭单是独立模块，必须在自己的写事务里落库（store 只回写当前模块）。
        with store.edit("voucher"):
            vouchers = [
                VoucherService().issue_stop_voucher(plan, reason or "暴雨成组暂停")
                for plan in paused_plans
            ]
        voucher_by_plan = {v["灌溉安排ID"]: v for v in vouchers}
        paused = [
            {
                "plan_id": plan["id"],
                "田块编号": plan.get("田块编号"),
                "渠口编号": plan.get("渠口编号"),
                "凭单编号": voucher_by_plan[plan["id"]]["凭单编号"],
                "阀门状态": plan.get("阀门状态"),
                "实放水量方": plan.get("实放水量方"),
            }
            for plan in paused_plans
        ]
        return {
            "ok": True,
            "message": f"已对 {len(paused)} 块田成组暂停并出具停灌凭单，待现场关闸确认",
            "paused": paused,
            "skipped": skipped,
            "vouchers": vouchers,
        }

    # ---- 实放上报：回执幂等，已实放不能再作为剩余发出 ----
    def register_release(
        self, plan_id: int, receipt_no: str, amount: Any
    ) -> tuple[dict[str, Any] | None, str]:
        receipt_no = str(receipt_no or "").strip()
        if not receipt_no:
            return None, "缺少实放回执编号，无法核验实放水量"
        try:
            volume = to_number(amount)
        except ValueError:
            return None, "实放水量必须是数值"
        if volume <= 0:
            return None, "实放水量必须大于 0"

        with store.edit(self.MODULE):
            plan = store.find(self.MODULE, plan_id)
            if plan is None:
                return None, f"灌溉安排 {plan_id} 不存在或已归档"
            status = plan.get("status")
            if status not in RELEASING_STATUSES:
                return None, f"当前状态「{status}」不接收实放上报，请先办理续作重开"
            receipts = plan.setdefault("实放回执", [])
            duplicate = next((r for r in receipts if r.get("回执编号") == receipt_no), None)
            if duplicate is not None:
                # 重复回执只取原读数，水量、剩余量都不再变动。
                return plan, (
                    f"回执 {receipt_no} 已登记，仍只取原 {to_number(duplicate.get('水量方')):g} 方，"
                    "不重复计放"
                )
            approved = to_number(plan.get("核准水量方"))
            released = to_number(plan.get("实放水量方"))
            remaining = approved - released
            if volume > remaining:
                return None, (
                    f"本次 {volume:g} 方超出剩余可放 {remaining:g} 方；"
                    "已经实际放掉的量不能再作为剩余水量发出"
                )
            receipts.append({"回执编号": receipt_no, "水量方": volume})
            plan["实放水量方"] = released + volume
            plan["剩余水量方"] = approved - plan["实放水量方"]
            if plan["实放水量方"] >= approved:
                plan["status"] = "已完工"
                plan["pending"] = False
                plan["阀门状态"] = "关"
                plan["实放结束时间"] = now_text()
                return plan, f"回执 {receipt_no} 入账后已达核准水量，灌溉实际完工"
            return plan, f"回执 {receipt_no} 已入账，本次实放 {volume:g} 方"

    # ---- 完工标记：保留真实结束时间，已完工后不可回退 ----
    def mark_complete(self, plan_id: int) -> tuple[dict[str, Any] | None, str]:
        with store.edit(self.MODULE):
            plan = store.find(self.MODULE, plan_id)
            if plan is None:
                return None, f"灌溉安排 {plan_id} 不存在或已归档"
            if plan.get("status") == "已完工":
                return plan, "该灌溉安排已实际完工，完工记录保持不变"
            if plan.get("status") not in RELEASING_STATUSES:
                return None, f"当前状态「{plan.get('status')}」不能标记完工"
            if to_number(plan.get("实放水量方")) <= 0:
                return None, "尚无实放水量记录，不能标记实际完工"
            plan["status"] = "已完工"
            plan["pending"] = False
            plan["阀门状态"] = "关"
            if not plan.get("实放结束时间"):
                plan["实放结束时间"] = now_text()
            return plan, "已记录实际完工，结束时间与实放量予以保留"

    # ---- 解除停灌窗口：凭已停灌凭单重开原待办，按实际剩余量继续 ----
    def reopen_plan(self, plan_id: int) -> tuple[dict[str, Any] | None, str]:
        from app.services.voucher import VoucherService

        voucher_svc = VoucherService()
        with store.edit(self.MODULE):
            plan = store.find(self.MODULE, plan_id)
            if plan is None:
                return None, f"灌溉安排 {plan_id} 不存在或已归档"
            if plan.get("status") != "已暂停":
                return None, f"当前状态「{plan.get('status')}」无需解除窗口重开"
            stop_voucher = voucher_svc.find_stop_voucher(plan_id)
            if stop_voucher is None or stop_voucher.get("status") != "已停灌":
                return None, "渠口现场关闸确认尚未到达，不能解除停灌窗口"
            plan["status"] = "待续作"
            plan["pending"] = True
            return plan, (
                f"停灌窗口已解除，原待办重开，可按实际剩余 {plan.get('剩余水量方'):g} 方继续灌溉"
                if isinstance(plan.get("剩余水量方"), (int, float))
                else "停灌窗口已解除，原待办重开，可按实际剩余水量继续灌溉"
            )

    # ---- 渠口全景：安全停止判定与未核读数显式标注 ----
    def outlet_status(self, outlet: str) -> dict[str, Any]:
        from app.services.voucher import VoucherService

        outlet = outlet.strip()
        plans = [p for p in store.rows(self.MODULE) if p.get("渠口编号") == outlet]
        if not plans:
            return {"ok": False, "message": f"渠口 {outlet} 下没有灌溉安排"}
        voucher_svc = VoucherService()
        plan_views: list[dict[str, Any]] = []
        for plan in plans:
            stop_voucher = voucher_svc.find_stop_voucher(plan["id"])
            verified = stop_voucher is not None and stop_voucher.get("status") == "已停灌"
            released = to_number(plan.get("实放水量方"))
            reading_state = "已核读数" if verified else "未核读数"
            warnings = []
            if released > 0 and not verified:
                warnings.append(
                    f"实放 {released:g} 方为{reading_state}，仍计入实放，不得按无实放处理"
                )
            if plan.get("阀门状态") == "开":
                warnings.append("阀门仍开，关闸确认未到达，不能认为全渠已停")
            plan_views.append({
                "plan_id": plan["id"],
                "田块编号": plan.get("田块编号"),
                "状态": plan.get("status"),
                "阀门状态": plan.get("阀门状态"),
                "核准水量方": to_number(plan.get("核准水量方")),
                "实放水量方": released,
                "读数核验": reading_state,
                "剩余水量方": to_number(plan.get("剩余水量方")),
                "停灌凭单": stop_voucher.get("凭单编号") if stop_voucher else None,
                "停灌凭单状态": stop_voucher.get("status") if stop_voucher else None,
                "提示": warnings,
            })
        all_valves_closed = all(p.get("阀门状态") == "关" for p in plans)
        pending_gate = voucher_svc.pending_gate_vouchers(outlet)
        safe_stopped = all_valves_closed and not pending_gate
        return {
            "ok": True,
            "渠口编号": outlet,
            "安全停止": safe_stopped,
            "判定依据": (
                "全部田块阀门已关且停灌凭单均经现场关闸确认"
                if safe_stopped
                else "仍有阀门开启或存在待关闸确认的停灌凭单，全渠尚未安全停止"
            ),
            "待关闸凭单": [v.get("凭单编号") for v in pending_gate],
            "plans": plan_views,
        }
