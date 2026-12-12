"""跨模块业务链路 API：串联多个农事领域服务。"""
from __future__ import annotations

from fastapi import APIRouter, HTTPException, Query

from app.schemas import (
    BatchPausePayload,
    OutletPayload,
    ReleasePayload,
    ReschedulePayload,
)
from app.services import SERVICES

router = APIRouter(prefix="/api/business", tags=["跨模块业务"])


@router.get("/field-soil/{field_id}")
def field_to_soil(field_id: int):
    """地块登记 → 土壤检测匹配"""
    svc = SERVICES.get("field")
    if not svc:
        raise HTTPException(500, "field 服务未就绪")
    result = svc.match_soil_data(field_id)
    if not result.get("ok"):
        raise HTTPException(404, result.get("error", "匹配失败"))
    return result


@router.get("/field-water/{field_id}")
def field_water_sources(field_id: int):
    """地块 → 灌溉水源匹配"""
    svc = SERVICES.get("field")
    if not svc:
        raise HTTPException(500, "field 服务未就绪")
    result = svc.match_water_sources(field_id)
    if not result.get("ok"):
        raise HTTPException(404, result.get("error", "匹配失败"))
    return result


@router.get("/seed-seaplan/{seed_id}")
def seed_to_seasonplan(seed_id: int):
    """种子选型 → 种植计划关联"""
    svc = SERVICES.get("seed")
    if not svc:
        raise HTTPException(500, "seed 服务未就绪")
    result = svc.relate_seasonplan(seed_id)
    if not result.get("ok"):
        raise HTTPException(404, result.get("error", "关联失败"))
    return result


@router.get("/fertilize-quality/{fertilize_id}")
def fertilize_to_quality(fertilize_id: int):
    """施肥执行 → 质检建议"""
    svc = SERVICES.get("fertilize")
    if not svc:
        raise HTTPException(500, "fertilize 服务未就绪")
    result = svc.suggest_quality_check(fertilize_id)
    if not result.get("ok"):
        raise HTTPException(404, result.get("error", "生成失败"))
    return result


@router.get("/pesticide-quality/{pesticide_id}")
def pesticide_to_quality(pesticide_id: int):
    """农药喷洒 → 药残检测建议"""
    svc = SERVICES.get("pesticide")
    if not svc:
        raise HTTPException(500, "pesticide 服务未就绪")
    result = svc.suggest_residue_check(pesticide_id)
    if not result.get("ok"):
        raise HTTPException(404, result.get("error", "生成失败"))
    return result


@router.get("/harvest-storage/{harvest_id}")
def harvest_to_storage(harvest_id: int):
    """收割完成 → 仓储入库建议"""
    svc = SERVICES.get("harvest")
    if not svc:
        raise HTTPException(500, "harvest 服务未就绪")
    result = svc.to_storage_entry(harvest_id)
    if not result.get("ok"):
        raise HTTPException(404, result.get("error", "生成失败"))
    return result


@router.get("/drying-quality/{batch_id}")
def drying_to_quality(batch_id: int):
    """烘干完成 → 水分质检建议"""
    svc = SERVICES.get("drying")
    if not svc:
        raise HTTPException(500, "drying 服务未就绪")
    result = svc.suggest_moisture_check(batch_id)
    if not result.get("ok"):
        raise HTTPException(404, result.get("error", "生成失败"))
    return result


@router.get("/task-machine/{task_id}")
def task_to_machine(task_id: int):
    """任务调度 → 农机调配"""
    svc = SERVICES.get("task")
    if not svc:
        raise HTTPException(500, "task 服务未就绪")
    result = svc.match_machine(task_id)
    if not result.get("ok"):
        raise HTTPException(404, result.get("error", "匹配失败"))
    return result


@router.get("/change-hold-plan")
def change_hold_plan():
    """变更签收 → 种植计划 action_hold 阻塞检查"""
    svc = SERVICES.get("change")
    if not svc:
        raise HTTPException(500, "change 服务未就绪")
    return svc.check_hold_plan()


@router.get("/progress-dashboard")
def progress_dashboard():
    """进度看板 → 汇总所有模块状态"""
    svc = SERVICES.get("progress")
    if not svc:
        raise HTTPException(500, "progress 服务未就绪")
    return svc.aggregate_all_modules()


@router.get("/handover-freeze")
def handover_freeze():
    """农事交接 → 冻结未完成项"""
    svc = SERVICES.get("handover")
    if not svc:
        raise HTTPException(500, "handover 服务未就绪")
    return svc.freeze_incomplete()


# ---- 灌溉批量暂停 / 停灌续作凭单链路 ----
def _irrigate_service():
    svc = SERVICES.get("irrigate")
    if not svc:
        raise HTTPException(500, "irrigate 服务未就绪")
    return svc


def _voucher_service():
    svc = SERVICES.get("voucher")
    if not svc:
        raise HTTPException(500, "voucher 服务未就绪")
    return svc


def _progress_service():
    svc = SERVICES.get("progress")
    if not svc:
        raise HTTPException(500, "progress 服务未就绪")
    return svc


@router.post("/irrigate/batch-pause")
def irrigate_batch_pause(payload: BatchPausePayload):
    """暴雨 → 同一渠口多田成组暂停，逐田出停灌续作凭单。"""
    return _irrigate_service().batch_pause(payload.plan_ids, payload.reason)


@router.post("/irrigate/{plan_id}/releases")
def irrigate_register_release(plan_id: int, payload: ReleasePayload):
    """实放上报：回执幂等，已实放部分不能再作为剩余水量发出。"""
    entry, message = _irrigate_service().register_release(
        plan_id, payload.receipt_no, payload.amount)
    return {"ok": entry is not None, "message": message, "entry": entry}


@router.post("/irrigate/{plan_id}/complete")
def irrigate_mark_complete(plan_id: int):
    """实际完工：保留真实结束时间与实放量，完工记录不回退。"""
    entry, message = _irrigate_service().mark_complete(plan_id)
    return {"ok": entry is not None, "message": message, "entry": entry}


@router.post("/irrigate/{plan_id}/reopen")
def irrigate_reopen(plan_id: int):
    """解除停灌窗口后重开原待办，按实际剩余量继续。"""
    entry, message = _irrigate_service().reopen_plan(plan_id)
    return {"ok": entry is not None, "message": message, "entry": entry}


@router.get("/irrigate/outlet/{outlet}")
def irrigate_outlet_status(outlet: str):
    """渠口全景：安全停止判定，未核读数显式标注、不当作无实放。"""
    result = _irrigate_service().outlet_status(outlet)
    if not result.get("ok"):
        raise HTTPException(404, result.get("message", "渠口不存在"))
    return result


@router.post("/voucher/outlet-gate")
def voucher_confirm_outlet_gate(payload: OutletPayload):
    """现场整口关闸确认：把该渠口全部待关闸停灌凭单一次性确认。"""
    return _voucher_service().confirm_outlet_gate(payload.outlet)


@router.post("/voucher/reschedule")
def voucher_submit_reschedule(payload: ReschedulePayload):
    """持原凭据提交重排：关联旧停灌、实放与新核准用途，按渠口安全状态受理或挂起。"""
    return _voucher_service().submit_reschedule(
        payload.plan_id, payload.new_purpose, payload.receipt_nos)


@router.post("/voucher/{voucher_id}/accept")
def voucher_accept_resume(voucher_id: int):
    """关闸确认到达后实际受理挂起的续作凭单，回写田管进度本田下一步。"""
    result = _voucher_service().accept_resume(voucher_id)
    if not result.get("ok"):
        raise HTTPException(409, result.get("message", "续作受理失败"))
    return result


@router.get("/progress/field-next-step/{field_code}")
def progress_field_next_step(field_code: str):
    """田管进度核对本田下一步：展示续作可领的具体依据。"""
    result = _progress_service().field_next_step(field_code)
    if not result.get("ok"):
        raise HTTPException(404, result.get("message", "进度记录不存在"))
    return result