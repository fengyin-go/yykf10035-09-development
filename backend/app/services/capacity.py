"""设备运维领域服务：站点设备保养、故障报修与仪器校准联动。"""
from __future__ import annotations

from datetime import datetime
from typing import Any

from app.services.base import BaseModuleService
from app.store import store


class CapacityService(BaseModuleService):
    MODULE = "capacity"
    ENTITY = "设备"
    OPERATION_TERM = "审批保养"
    LIST_FIELDS = ["设备名称", "所属站点", "上次保养", "保养周期", "故障记录", "维护人员", "设备状态",
                   "保养审批结果", "保养审批说明", "备注说明"]
    REQUIRED_FIELDS = ["设备名称", "所属站点", "上次保养"]
    STATUS_ORDER = ["草稿", "待保养", "已保养", "已报废"]
    ACTION_RULES = {"审批保养": "已保养", "报修故障": "草稿", "确认修复": "已保养"}
    NEGATIVE_ACTIONS = ["报修故障"]

    def run_action(
        self,
        entry_id: int,
        action: str,
        remark: str | None = None,
    ) -> tuple[dict[str, Any] | None, str]:
        equipment = store.find(self.MODULE, entry_id)
        if equipment is None:
            return None, f"{self.ENTITY} {entry_id} 不存在或已归档"

        if action == "审批保养":
            return self._approve_maintenance(equipment, remark)

        result, message = super().run_action(entry_id, action, remark)
        if action == "确认修复" and result is not None:
            # 修复完成意味着保养占用解除
            equipment["保养占用"] = False
            equipment.setdefault("办理记录", []).append("确认修复：设备恢复可用，保养占用解除")
        return result, message

    def _approve_maintenance(
        self,
        equipment: dict[str, Any],
        remark: str | None = None,
    ) -> tuple[dict[str, Any] | None, str]:
        """审批保养：用备用观测接替单判断批准开工还是延期，两种结果分别留痕。"""
        from app.services.backup_switch import BackupSwitchService

        switch_svc = BackupSwitchService()
        name = str(equipment.get("设备名称", "")).strip()
        blockers = switch_svc.equipment_observation_blockers(name)
        now = datetime.now().strftime("%Y-%m-%d %H:%M")
        equipment.setdefault("保养决策记录", [])

        if blockers:
            # 互斥：设备正承担活动观测，保养单只能延期，不能让已开工保养与活动观测并存
            order = blockers[0]
            reason = (
                f"设备 {name} 正承担站点 {order.get('停测站点')} 的活动观测"
                f"（接替单 {order.get('接替单号')}，覆盖 {order.get('覆盖开始')} 至 {order.get('覆盖结束')}），"
                "观测接替与保养互斥，本次保养延期"
            )
            equipment["保养占用"] = False
            equipment["保养审批结果"] = "延期"
            equipment["保养审批说明"] = reason
            equipment["保养审批时间"] = now
            equipment["保养延期次数"] = int(equipment.get("保养延期次数", 0)) + 1
            # 延期保持「待保养」状态，保养组仍持有一张可执行的待办单
            if equipment.get("status") == "草稿":
                equipment["status"] = "待保养"
            equipment["pending"] = True
            equipment["abnormal"] = True
            equipment["保养决策记录"].append(f"[{now}] 延期：{reason}" + (f"；备注：{remark}" if remark else ""))
            return equipment, f"保养审批结果：延期。{reason}"

        # 无活动观测占用：批准开工
        equipment["status"] = "已保养"
        equipment["pending"] = False
        equipment["abnormal"] = False
        equipment["保养占用"] = True
        reason = f"无活动观测接替占用，设备 {name} 批准开工保养"
        equipment["保养审批结果"] = "批准开工"
        equipment["保养审批说明"] = reason + (f"；备注：{remark}" if remark else "")
        equipment["保养审批时间"] = now
        equipment["保养决策记录"].append(f"[{now}] 批准开工：{reason}" + (f"；备注：{remark}" if remark else ""))
        return equipment, f"保养审批结果：批准开工。{reason}"

    def list_maintenance_decisions(self, equipment_id: int | None = None) -> list[dict[str, Any]]:
        """查看设备保养审批留痕（批准开工/延期分别记录）。"""
        rows = store.rows(self.MODULE)
        if equipment_id is not None:
            rows = [row for row in rows if int(row.get("id", 0)) == equipment_id]
        decisions: list[dict[str, Any]] = []
        for row in rows:
            for line in row.get("保养决策记录", []):
                decisions.append({
                    "equipment_id": row.get("id"),
                    "equipment_name": row.get("设备名称"),
                    "station": row.get("所属站点"),
                    "decision": line,
                })
        return decisions

    def get_equipment_by_station(self, station_name: str) -> list[dict[str, Any]]:
        """获取指定站点的设备清单。"""
        return [
            r for r in store.rows(self.MODULE)
            if r.get("所属站点") == station_name
        ]

    def check_maintenance_due(self, equipment_id: int) -> dict[str, Any]:
        """检查设备是否到了保养周期。"""
        equipment = self.get_entry(equipment_id)
        if equipment is None:
            return {"equipment_id": equipment_id, "due": False, "reason": "设备不存在"}
        import datetime as dt
        from datetime import timedelta
        try:
            last_maint = dt.date.fromisoformat(equipment.get("上次保养", "1970-01-01"))
        except (ValueError, TypeError):
            return {"equipment_id": equipment_id, "due": True, "reason": "保养日期无效"}
        # 解析保养周期（天）
        cycle_str = equipment.get("保养周期", "90")
        try:
            cycle_days = int(cycle_str) if cycle_str.isdigit() else 90
        except (ValueError, TypeError):
            cycle_days = 90
        next_maint = last_maint + timedelta(days=cycle_days)
        today = dt.date.today()
        due = today >= next_maint
        return {
            "equipment_id": equipment_id,
            "equipment_name": equipment.get("设备名称", ""),
            "last_maintenance": str(last_maint),
            "next_maintenance": str(next_maint),
            "cycle_days": cycle_days,
            "due": due,
            "days_overdue": (today - next_maint).days if due else 0,
        }

    def scan_maintenance_due_equipment(self) -> list[dict[str, Any]]:
        """扫描所有需要保养的设备。"""
        results = []
        for row in store.rows(self.MODULE):
            if row.get("status") not in ("已报废",):
                check = self.check_maintenance_due(row["id"])
                if check.get("due"):
                    results.append(check)
        return results

    def auto_schedule_maintenance(self) -> list[dict[str, Any]]:
        """自动为到期设备创建保养计划（修改状态为待保养）。"""
        due = self.scan_maintenance_due_equipment()
        scheduled = []
        for item in due:
            eq = self.get_entry(item["equipment_id"])
            if eq:
                if eq["status"] not in ("待保养", "已保养"):
                    eq["status"] = "待保养"
                    eq["pending"] = True
                scheduled.append({
                    "equipment_id": item["equipment_id"],
                    "name": item["equipment_name"],
                    "days_overdue": item["days_overdue"],
                })
        return scheduled