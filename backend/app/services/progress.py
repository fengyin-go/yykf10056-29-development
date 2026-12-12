"""田管进度领域服务。

除通用进度看板外，承接停灌续作凭单的恢复作业受理结果：
田管进度依据凭单实际受理，回写本田下一步，并保留与旧停灌、实放、新核准用途的关联。
"""
from __future__ import annotations

from app.services.base import BaseModuleService


class ProgressService(BaseModuleService):
    MODULE = "progress"
    ENTITY = "田管进度"
    OPERATION_TERM = "更新进度"
    ACTION_HOLD = None
    LIST_FIELDS = [
        "田块编号", "渠口编号", "当前阶段", "完成率", "延误天数", "关联灌溉安排",
        "关联凭单编号", "下一步事项", "恢复作业受理", "登记编号", "负责人",
        "生效版本", "备注说明",
    ]
    REQUIRED_FIELDS = ["田块编号", "当前阶段", "完成率"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {"更新进度": "已确认", "提交确认": "待确认", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = ["撤回记录"]

    def aggregate_all_modules(self) -> dict:
        """进度看板 → 汇总所有模块状态：产出全模块农事看板快照。"""
        from app.store import store
        module_names = store.module_names()
        summary = {}
        total_pending = 0
        total_abnormal = 0
        for name in module_names:
            rows = store.rows(name)
            pending = sum(1 for r in rows if r.get("pending"))
            abnormal = sum(1 for r in rows if r.get("abnormal"))
            total = len(rows)
            summary[name] = {"total": total, "pending": pending, "abnormal": abnormal}
            total_pending += pending
            total_abnormal += abnormal
        return {
            "ok": True,
            "modules": summary,
            "total_modules": len(module_names),
            "total_pending": total_pending,
            "total_abnormal": total_abnormal,
            "health": "良好" if total_abnormal == 0 else "需要关注" if total_abnormal < 5 else "风险警告",
        }

    def find_by_field(self, field_code: str) -> dict | None:
        return next((
            row for row in self.store_rows()
            if str(row.get("田块编号", "")).casefold() == str(field_code).casefold()
        ), None)

    @staticmethod
    def store_rows() -> list[dict]:
        from app.store import store
        return store.rows("progress")

    def apply_resume_voucher(self, voucher: dict, reopen_message: str) -> dict:
        """续作凭单实际受理 → 回写田管进度的下一步与恢复作业受理依据。"""
        from app.store import store

        field_code = voucher.get("田块编号")
        with store.edit(self.MODULE):
            rows = store.rows(self.MODULE)
            progress = next((r for r in rows if r.get("田块编号") == field_code), None)
            basis = (
                f"凭单{voucher.get('凭单编号')}已受理；关联旧停灌 {voucher.get('关联旧停灌')}；"
                f"实放依据 {voucher.get('关联实放回执') or '本田未实放'}；"
                f"新核准用途 {voucher.get('新核准用途')}"
            )
            if progress is None:
                progress = {
                    "id": max((int(r.get("id", 0)) for r in rows), default=0) + 1,
                    "田块编号": field_code,
                    "渠口编号": voucher.get("渠口编号"),
                    "当前阶段": "待续作",
                    "完成率": "0",
                    "延误天数": "0",
                    "关联灌溉安排": voucher.get("登记编号"),
                    "关联凭单编号": voucher.get("凭单编号"),
                    "下一步事项": reopen_message,
                    "恢复作业受理": basis,
                    "登记编号": f"PROG-{field_code}",
                    "负责人": voucher.get("负责人", ""),
                    "生效版本": voucher.get("生效版本", ""),
                    "备注说明": "由停灌续作凭单受理自动生成",
                    "status": "待确认",
                    "pending": True,
                    "abnormal": False,
                }
                rows.append(progress)
            else:
                progress["渠口编号"] = voucher.get("渠口编号") or progress.get("渠口编号")
                progress["关联凭单编号"] = voucher.get("凭单编号")
                progress["当前阶段"] = "待续作"
                progress["下一步事项"] = reopen_message
                progress["恢复作业受理"] = basis
                progress["status"] = "待确认"
                progress["pending"] = True
            return dict(progress)

    def field_next_step(self, field_code: str) -> dict:
        """田管进度核对本田下一步：综合灌溉安排与停灌续作凭单给出可追溯依据。"""
        from app.services.irrigate import IrrigateService
        from app.services.voucher import VoucherService

        progress = self.find_by_field(field_code)
        if progress is None:
            return {"ok": False, "message": f"田块 {field_code} 没有田管进度记录"}

        irrigate_svc = IrrigateService()
        voucher_svc = VoucherService()
        plan = next((
            row for row in self.store_irrigate()
            if str(row.get("田块编号", "")).casefold() == str(field_code).casefold()
        ), None)
        vouchers = [
            row for row in self.store_vouchers()
            if str(row.get("田块编号", "")).casefold() == str(field_code).casefold()
        ]
        basis: list[str] = []
        if plan is not None:
            basis.append(
                f"灌溉安排 {plan.get('登记编号')} 状态 {plan.get('status')}，"
                f"核准 {float(plan.get('核准水量方', 0)):g} 方、"
                f"实放 {float(plan.get('实放水量方', 0)):g} 方、"
                f"剩余 {float(plan.get('剩余水量方', 0)):g} 方"
            )
            stop_voucher = voucher_svc.find_stop_voucher(int(plan["id"]))
            if stop_voucher is not None:
                basis.append(
                    f"旧停灌凭单 {stop_voucher.get('凭单编号')}（{stop_voucher.get('status')}）"
                )
            resume_voucher = voucher_svc.active_resume_voucher(int(plan["id"]))
            if resume_voucher is not None:
                basis.append(
                    f"续作凭单 {resume_voucher.get('凭单编号')}（{resume_voucher.get('status')}）："
                    f"{resume_voucher.get('新核准用途')}"
                )
            outlet_view = irrigate_svc.outlet_status(plan.get("渠口编号"))
            basis.append(
                f"渠口 {plan.get('渠口编号')} 安全停止：{'是' if outlet_view.get('安全停止') else '否'}（"
                f"{outlet_view.get('判定依据')}）"
            )
        return {
            "ok": True,
            "田块编号": field_code,
            "当前阶段": progress.get("当前阶段"),
            "下一步事项": progress.get("下一步事项"),
            "恢复作业受理": progress.get("恢复作业受理"),
            "关联凭单编号": progress.get("关联凭单编号"),
            "依据": basis,
            "vouchers": vouchers,
        }

    @staticmethod
    def store_irrigate() -> list[dict]:
        from app.store import store
        return store.rows("irrigate")

    @staticmethod
    def store_vouchers() -> list[dict]:
        from app.store import store
        return store.rows("voucher")
