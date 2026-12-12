"""暴雨成组暂停 / 停灌续作凭单完整剧本测试。

用临时 sqlite 仓库复现题述场景：
同一渠口 KQ-01 上第一田已完工、第二田阀门仍开且上报 6 方未核、第三田尚未开始。
"""
from __future__ import annotations

import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from tests.support import reset_store  # noqa: E402

reset_store("workbench-pause-")

from app.store import store  # noqa: E402
from app.services.irrigate import IrrigateService  # noqa: E402
from app.services.progress import ProgressService  # noqa: E402
from app.services.voucher import VoucherService  # noqa: E402


class IrrigationPauseScenarioTest(unittest.TestCase):
    def setUp(self) -> None:
        reset_store("workbench-pause-")
        self.irrigate = IrrigateService()
        self.voucher = VoucherService()
        self.progress = ProgressService()

    def plan(self, plan_id: int) -> dict:
        return store.find("irrigate", plan_id)

    def test_full_storm_scenario(self) -> None:
        # ---- 初始：各田水量分别可确认，互不串账 ----
        t1, t2, t3, t4 = (self.plan(i) for i in (1, 2, 3, 4))
        self.assertEqual(t1["status"], "已完工")
        self.assertEqual(float(t1["实放水量方"]), 15.0)
        self.assertTrue(t1["实放结束时间"])
        finished_at = t1["实放结束时间"]
        self.assertEqual(float(t2["实放水量方"]), 6.0)
        self.assertEqual(float(t2["剩余水量方"]), 9.0)
        self.assertEqual(t2["阀门状态"], "开")
        self.assertEqual(float(t3["剩余水量方"]), 12.0)
        self.assertEqual(float(t3["实放水量方"]), 0.0)

        # ---- 暴雨：同一渠口三田成组暂停 ----
        result = self.irrigate.batch_pause([1, 2, 3], reason="暴雨红色预警")
        self.assertTrue(result["ok"])
        paused_ids = {item["plan_id"] for item in result["paused"]}
        self.assertEqual(paused_ids, {2, 3})
        # 第一田已完工：不进暂停组，完工与实放原样保留。
        self.assertEqual(result["skipped"][0]["plan_id"], 1)
        t1, t2, t3 = (self.plan(i) for i in (1, 2, 3))
        self.assertEqual(t1["status"], "已完工")
        self.assertEqual(float(t1["实放水量方"]), 15.0)
        self.assertEqual(t1["实放结束时间"], finished_at)
        self.assertEqual(t2["status"], "已暂停")
        self.assertEqual(t3["status"], "已暂停")
        # 暂停不关阀、不动实放：第二田阀门仍开、6 方读数原样挂着。
        self.assertEqual(t2["阀门状态"], "开")
        self.assertEqual(float(t2["实放水量方"]), 6.0)
        stop2 = self.voucher.find_stop_voucher(2)
        stop3 = self.voucher.find_stop_voucher(3)
        self.assertIsNotNone(stop2)
        self.assertIsNotNone(stop3)
        self.assertEqual(stop2["status"], "待关闸")
        self.assertEqual(stop3["status"], "待关闸")

        # 已暂停计划不允许走普通状态动作回退。
        blocked, message = self.irrigate.run_action(2, "确认灌溉")
        self.assertIsNone(blocked)
        self.assertIn("停灌续作凭单", message)

        # ---- 未选中的另一渠口可照常确认本渠正常用水 ----
        entry, message = self.irrigate.run_action(4, "确认灌溉")
        self.assertIsNotNone(entry, message)
        self.assertEqual(entry["status"], "已确认")

        # ---- 渠口尚未安全停止：6 方是未核读数，不能当无实放，也不能认为全渠已停 ----
        view = self.irrigate.outlet_status("KQ-01")
        self.assertFalse(view["安全停止"])
        t2_view = next(p for p in view["plans"] if p["plan_id"] == 2)
        self.assertEqual(t2_view["读数核验"], "未核读数")
        self.assertEqual(t2_view["实放水量方"], 6.0)
        self.assertTrue(any("未核读数" in w for w in t2_view["提示"]))
        self.assertTrue(any("阀门仍开" in w for w in t2_view["提示"]))
        self.assertEqual(set(view["待关闸凭单"]), {stop2["凭单编号"], stop3["凭单编号"]})

        # ---- 第三田先持原凭据提交重排：渠口未安全停止，挂起等关闸 ----
        resubmit = self.voucher.submit_reschedule(3, new_purpose="积水处置后续灌")
        self.assertFalse(resubmit["ok"])
        self.assertFalse(resubmit["accepted"])
        resume3 = resubmit["voucher"]
        self.assertEqual(resume3["凭单类型"], "续作")
        self.assertEqual(resume3["status"], "待关闸")
        self.assertEqual(resume3["关联旧停灌"], stop3["凭单编号"])
        self.assertEqual(resume3["新核准用途"], "积水处置后续灌")
        basis_text = "；".join(resubmit["可领依据"])
        self.assertIn(stop3["凭单编号"], basis_text)
        self.assertIn("剩余 12 方", basis_text)
        self.assertTrue(resubmit["blockers"])
        # 重复提交第三田申请：仍挂原续作凭单，不另开新单。
        again = self.voucher.submit_reschedule(3, new_purpose="积水处置后续灌")
        self.assertFalse(again["ok"])
        self.assertEqual(again["voucher"]["id"], resume3["id"])
        self.assertEqual(len([v for v in store.rows("voucher") if v["凭单类型"] == "续作"]), 1)

        # ---- 第二田现场关闸确认到达：先办第二单关闸 ----
        confirmed, message = self.voucher.confirm_gate(int(stop2["id"]))
        self.assertIsNotNone(confirmed, message)
        self.assertEqual(confirmed["status"], "已停灌")
        self.assertTrue(confirmed["关闸确认时间"])
        t2 = self.plan(2)
        self.assertEqual(t2["阀门状态"], "关")
        self.assertEqual(t2["status"], "已暂停")  # 关闸不等于自动续作
        self.assertEqual(float(t2["实放水量方"]), 6.0)
        # 重复确认不重复生效。
        again_gate, msg = self.voucher.confirm_gate(int(stop2["id"]))
        self.assertEqual(again_gate["status"], "已停灌")
        self.assertIn("重复确认", msg)

        # 整口关闸：第三田停灌凭单也确认，渠口达到安全停止。
        outlet_gate = self.voucher.confirm_outlet_gate("KQ-01")
        self.assertTrue(outlet_gate["ok"])
        self.assertEqual(len(outlet_gate["confirmed"]), 1)
        self.assertEqual(self.voucher.find_stop_voucher(3)["status"], "已停灌")
        view = self.irrigate.outlet_status("KQ-01")
        self.assertTrue(view["安全停止"])
        self.assertEqual(view["待关闸凭单"], [])
        # 第二田读数此时成为已核读数，但 6 方实放始终在账。
        t2_view = next(p for p in view["plans"] if p["plan_id"] == 2)
        self.assertEqual(t2_view["读数核验"], "已核读数")
        self.assertEqual(t2_view["实放水量方"], 6.0)

        # ---- 第二田解除窗口重开原待办，按实际剩余 9 方继续 ----
        reopened, message = self.irrigate.reopen_plan(2)
        self.assertIsNotNone(reopened, message)
        self.assertEqual(reopened["status"], "待续作")
        self.assertEqual(float(reopened["剩余水量方"]), 9.0)
        # 重复提交第二田原回执：仍只取原 6 方，不重复计放。
        dup, msg = self.irrigate.register_release(2, "RR-T2-001", 6)
        self.assertIsNotNone(dup)
        self.assertIn("只取原 6 方", msg)
        self.assertEqual(float(self.plan(2)["实放水量方"]), 6.0)
        self.assertEqual(float(self.plan(2)["剩余水量方"]), 9.0)
        # 已实放的量不能再作为剩余发出：超过剩余 9 方被拒。
        over, msg = self.irrigate.register_release(2, "RR-T2-002", 10)
        self.assertIsNone(over)
        self.assertIn("不能再作为剩余水量发出", msg)
        self.assertEqual(float(self.plan(2)["实放水量方"]), 6.0)
        # 按真实剩余领水后第二田实际完工，留下真实结束时间。
        done, msg = self.irrigate.register_release(2, "RR-T2-002", 9)
        self.assertIsNotNone(done, msg)
        self.assertEqual(done["status"], "已完工")
        self.assertTrue(done["实放结束时间"])
        self.assertEqual(float(done["实放水量方"]), 15.0)
        self.assertEqual(float(done["剩余水量方"]), 0.0)

        # ---- 第三田续作凭单实际受理：关联旧停灌、实放与新核准用途 ----
        accepted = self.voucher.accept_resume(int(resume3["id"]))
        self.assertTrue(accepted["ok"], accepted.get("message"))
        self.assertEqual(accepted["voucher"]["status"], "续作已受理")
        self.assertTrue(accepted["voucher"]["受理时间"])
        t3 = self.plan(3)
        self.assertEqual(t3["status"], "待续作")
        self.assertEqual(float(t3["剩余水量方"]), 12.0)
        progress3 = self.progress.find_by_field("T-003")
        self.assertEqual(progress3["关联凭单编号"], resume3["凭单编号"])
        self.assertIn(stop3["凭单编号"], progress3["恢复作业受理"])
        self.assertIn("积水处置后续灌", progress3["恢复作业受理"])
        self.assertIn("剩余", progress3["下一步事项"])

        # 田管进度核对本田下一步：可领部分有具体依据。
        next_step = self.progress.field_next_step("T-003")
        self.assertTrue(next_step["ok"])
        joined = "；".join(next_step["依据"])
        self.assertIn("安全停止：是", joined)
        self.assertIn("剩余 12 方", joined)
        self.assertIn(stop3["凭单编号"], joined)
        self.assertIn(resume3["凭单编号"], joined)

        # 第三田受理后可按剩余量续灌直至完工。
        done3, msg = self.irrigate.register_release(3, "RR-T3-001", 12)
        self.assertIsNotNone(done3, msg)
        self.assertEqual(done3["status"], "已完工")
        self.assertEqual(float(done3["实放水量方"]), 12.0)

        # ---- 第一田完工记录从头到尾未被成组暂停改变 ----
        t1 = self.plan(1)
        self.assertEqual(t1["status"], "已完工")
        self.assertEqual(float(t1["实放水量方"]), 15.0)
        self.assertEqual(t1["实放结束时间"], finished_at)
        progress1 = self.progress.find_by_field("T-001")
        self.assertEqual(progress1["当前阶段"], "灌溉完工")
        self.assertEqual(progress1["完成率"], "100")

        # 全渠收尾后仍判定为安全停止，看板能统计新凭单模块。
        self.assertTrue(self.irrigate.outlet_status("KQ-01")["安全停止"])
        dashboard = self.progress.aggregate_all_modules()
        self.assertIn("voucher", dashboard["modules"])

    def test_batch_pause_guard_clauses(self) -> None:
        empty = self.irrigate.batch_pause([])
        self.assertFalse(empty["ok"])
        missing = self.irrigate.batch_pause([99])
        self.assertFalse(missing["ok"])
        # 重复成组暂停：第二次没有可暂停对象。
        self.irrigate.batch_pause([2, 3])
        again = self.irrigate.batch_pause([2, 3])
        self.assertFalse(again["ok"])
        self.assertEqual({item["plan_id"] for item in again["skipped"]}, {2, 3})

    def test_reschedule_requires_stop_voucher(self) -> None:
        # T4 没有停灌凭单，不能凭空提交续作。
        result = self.voucher.submit_reschedule(4)
        self.assertFalse(result["ok"])
        self.assertIn("旧停灌凭单", result["message"])

    def test_completed_plan_never_reopens(self) -> None:
        plan, message = self.irrigate.mark_complete(1)
        self.assertIsNotNone(plan)
        self.assertIn("已实际完工", message)
        blocked, msg = self.irrigate.run_action(1, "撤回记录")
        self.assertIsNone(blocked)
        self.assertIn("不可回退", msg)


if __name__ == "__main__":
    unittest.main()
