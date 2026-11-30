"""备用观测接替单领域服务：停测主站的备用设备接替、互斥校验与接替变更留痕。

业务约束：
- 接替单只授给本次停测的站点及其覆盖时段，邻站或下个班不能复用；
- 观测接替与设备保养互斥：承担活动观测的备用设备不能同时开工保养，反之亦然；
- 接替对象变更（如 M2→M3）必须先终止原单并留存终止原因，责任交接不允许无记录回退。
"""
from __future__ import annotations

from datetime import date, datetime
from typing import Any

from app.services.base import BaseModuleService
from app.store import store

# 承担活动观测（在覆盖时段内、未终止）的接替单状态
ACTIVE_STATUSES = ("待启用", "观测中")
TERMINAL_STATUSES = ("已终止", "已结束")


class BackupSwitchService(BaseModuleService):
    MODULE = "backup_switch"
    ENTITY = "备用观测接替单"
    OPERATION_TERM = "启用接替"
    LIST_FIELDS = [
        "接替单号", "停测站点", "站点名称", "原观测设备", "接替设备",
        "覆盖开始", "覆盖结束", "值班员", "接替原因", "终止原因", "备注说明",
    ]
    REQUIRED_FIELDS = ["停测站点", "接替设备", "覆盖开始", "覆盖结束", "值班员"]
    STATUS_ORDER = ["草稿", "待启用", "观测中", "已终止", "已结束"]
    ACTION_RULES = {
        "启用接替": "观测中",
        "终止接替": "已终止",
        "结束接替": "已结束",
    }
    NEGATIVE_ACTIONS = []

    # ---------- 基础查询 ----------

    def _equipment_rows(self) -> list[dict[str, Any]]:
        return store.rows("capacity")

    def _find_equipment(self, equipment: str) -> dict[str, Any] | None:
        """按设备名称或 id 定位设备运维记录。"""
        keyword = str(equipment).strip()
        for row in self._equipment_rows():
            if str(row.get("id")) == keyword or str(row.get("设备名称", "")).strip() == keyword:
                return row
        return None

    def _find_station(self, station_code: str) -> dict[str, Any] | None:
        code = str(station_code).strip()
        for row in store.rows("station"):
            if str(row.get("站点代码", "")).strip() == code:
                return row
        return None

    @staticmethod
    def _parse_day(value: Any) -> date | None:
        text = str(value or "").strip()
        if not text:
            return None
        try:
            return date.fromisoformat(text[:10])
        except ValueError:
            return None

    def _is_in_window(self, entry: dict[str, Any], day: date | None = None) -> bool:
        """判断接替单在指定日期（默认今天）是否落在覆盖时段内；时段无法解析时按在时段内从严处理。"""
        day = day or date.today()
        start = self._parse_day(entry.get("覆盖开始"))
        end = self._parse_day(entry.get("覆盖结束"))
        if start is None or end is None:
            return True
        return start <= day <= end

    def active_orders(self, *, station_code: str | None = None,
                      equipment: str | None = None) -> list[dict[str, Any]]:
        """活动接替单：状态为待启用/观测中且当前处于覆盖时段。可按站点、设备进一步限定。"""
        equipment_name = None
        if equipment is not None:
            eq = self._find_equipment(equipment)
            # 传 id 时解析成设备名；传名称但台账查不到时按原字符串匹配
            equipment_name = str(eq.get("设备名称", "")).strip() if eq else str(equipment).strip()
        result = []
        for row in store.rows(self.MODULE):
            if row.get("status") not in ACTIVE_STATUSES:
                continue
            if not self._is_in_window(row):
                continue
            if station_code is not None and str(row.get("停测站点", "")).strip() != str(station_code).strip():
                continue
            if equipment_name is not None and str(row.get("接替设备", "")).strip() != equipment_name:
                continue
            result.append(row)
        return result

    def equipment_observation_blockers(self, equipment: str) -> list[dict[str, Any]]:
        """返回使该设备不能开工保养的活动观测接替单（互斥判定入口）。"""
        eq = self._find_equipment(equipment)
        name = str(eq.get("设备名称", "")).strip() if eq else str(equipment).strip()
        return [
            row for row in self.active_orders()
            if str(row.get("接替设备", "")).strip() == name
        ]

    # ---------- 登记 ----------

    def create_entry(self, values: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str]]:
        missing = [
            field for field in self.REQUIRED_FIELDS
            if not str(values.get(field) or "").strip()
        ]
        if missing:
            return None, missing

        station = self._find_station(str(values.get("停测站点")))
        if station is None:
            return None, [f"停测站点 {values.get('停测站点')} 不存在，接替单不能授给未知站点"]

        equipment = self._find_equipment(str(values.get("接替设备")))
        if equipment is None:
            return None, [f"接替设备 {values.get('接替设备')} 不在设备运维台账中"]
        if equipment.get("status") == "已报废":
            return None, [f"接替设备 {equipment.get('设备名称')} 已报废，无法承担观测"]
        if equipment.get("保养占用"):
            return None, [
                f"接替设备 {equipment.get('设备名称')} 已开工保养，观测接替与保养互斥，不能同时承担活动观测",
            ]

        start = self._parse_day(values.get("覆盖开始"))
        end = self._parse_day(values.get("覆盖结束"))
        if start is None or end is None:
            return None, ["覆盖开始/覆盖结束须为合法日期（YYYY-MM-DD）"]
        if end < start:
            return None, ["覆盖结束不能早于覆盖开始"]

        station_code = str(station.get("站点代码")).strip()
        # 同一站点同一覆盖时段只允许一张活动接替单，避免重复授权与邻站/跨班误用
        overlap = [
            row for row in self.active_orders(station_code=station_code)
            if self._windows_overlap(
                start, end,
                self._parse_day(row.get("覆盖开始")) or start,
                self._parse_day(row.get("覆盖结束")) or end,
            )
        ]
        if overlap:
            return None, [
                f"站点 {station_code} 在该覆盖时段已有活动接替单（单号 {overlap[0].get('接替单号')}），不能重复接替",
            ]

        blockers = self.equipment_observation_blockers(str(equipment.get("设备名称")))
        if blockers:
            return None, [
                f"设备 {equipment.get('设备名称')} 已承担站点 {blockers[0].get('停测站点')} 的活动观测，不能重复授权",
            ]

        rows = store.rows(self.MODULE)
        entry: dict[str, Any] = {"id": max((int(row.get("id", 0)) for row in rows), default=0) + 1}
        entry.update({field: values.get(field) for field in self.LIST_FIELDS})
        entry["停测站点"] = station_code
        entry["站点名称"] = station.get("站点名称", "")
        entry["接替设备"] = equipment.get("设备名称")
        order_no = str(values.get("接替单号") or "").strip() or f"JX-{station_code}-{entry['id']:04d}"
        entry["接替单号"] = order_no
        entry["接替原因"] = str(values.get("接替原因") or "").strip() or "主站停测，备用设备接替观测"
        entry["提交时间"] = datetime.now().strftime("%Y-%m-%d %H:%M")
        entry["status"] = "待启用"
        entry["pending"] = True
        entry["abnormal"] = False
        entry["办理记录"] = [f"提交接替：值班员 {entry['值班员']} 申请 {entry['接替设备']} 接替 {station_code}"]
        rows.append(entry)
        return entry, []

    @staticmethod
    def _windows_overlap(start_a: date, end_a: date, start_b: date, end_b: date) -> bool:
        return start_a <= end_b and start_b <= end_a

    # ---------- 状态流转 ----------

    def run_action(
        self,
        entry_id: int,
        action: str,
        remark: str | None = None,
    ) -> tuple[dict[str, Any] | None, str]:
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
        target = self.ACTION_RULES.get(action)
        if target is None:
            return None, f"动作「{action}」不属于{self.MODULE}可执行范围"

        if action == "终止接替":
            if entry.get("status") in TERMINAL_STATUSES:
                return None, f"接替单 {entry.get('接替单号')} 已终止/结束，不能重复终止"
            reason = (remark or "").strip() or "值班员办理终止，未填写原因"
            entry["终止原因"] = reason
            entry["终止时间"] = datetime.now().strftime("%Y-%m-%d %H:%M")
            entry["status"] = "已终止"
            entry["pending"] = False
            entry.setdefault("办理记录", []).append(f"终止接替：{reason}")
            return entry, f"接替单 {entry.get('接替单号')} 已终止，终止原因已留存：{reason}"

        if action == "启用接替":
            if entry.get("status") in TERMINAL_STATUSES:
                return None, f"接替单 {entry.get('接替单号')} 已终止/结束，不能再启用"
            blockers = self.equipment_observation_blockers(str(entry.get("接替设备", "")))
            blockers = [row for row in blockers if int(row.get("id", 0)) != entry_id]
            if blockers:
                return None, (
                    f"设备 {entry.get('接替设备')} 正承担站点 {blockers[0].get('停测站点')} 的活动观测，"
                    "互斥冲突，不能启用本接替单"
                )
            equipment = self._find_equipment(str(entry.get("接替设备", "")))
            if equipment is not None and equipment.get("保养占用"):
                return None, f"设备 {entry.get('接替设备')} 已开工保养，互斥冲突，不能启用接替"
            entry["status"] = "观测中"
            entry["pending"] = False
            entry.setdefault("办理记录", []).append(
                f"启用接替：{entry.get('接替设备')} 开始承担 {entry.get('停测站点')} 活动观测"
                + (f"（{remark}）" if remark else ""),
            )
            return entry, f"接替单 {entry.get('接替单号')} 已启用，{entry.get('接替设备')} 开始活动观测"

        if action == "结束接替":
            if entry.get("status") in TERMINAL_STATUSES:
                return None, f"接替单 {entry.get('接替单号')} 已终止/结束，不能重复结束"
            entry["status"] = "已结束"
            entry["pending"] = False
            entry.setdefault("办理记录", []).append(
                "结束接替：覆盖时段到期，观测责任按计划收回" + (f"（{remark}）" if remark else ""),
            )
            return entry, f"接替单 {entry.get('接替单号')} 已结束"

        return None, f"动作「{action}」不属于{self.MODULE}可执行范围"

    # ---------- 接替对象变更（M2→M3） ----------

    def switch_backup(
        self,
        order_id: int,
        new_equipment: str,
        *,
        operator: str,
        reason: str,
        coverage_start: str | None = None,
        coverage_end: str | None = None,
    ) -> tuple[dict[str, Any] | None, str, dict[str, Any] | None]:
        """把接替职责从原设备切到另一台备用设备。

        原单必须先终止并留存终止原因（已交接责任不允许无记录让回），
        再为同一停测站点、同一覆盖时段登记新接替单。
        """
        old = store.find(self.MODULE, order_id)
        if old is None:
            return None, f"接替单 {order_id} 不存在", None
        if old.get("status") in TERMINAL_STATUSES:
            return None, f"接替单 {old.get('接替单号')} 已终止/结束，不能再切换", None

        target = self._find_equipment(new_equipment)
        if target is None:
            return None, f"目标备用设备 {new_equipment} 不在设备运维台账中", None
        if str(target.get("设备名称", "")).strip() == str(old.get("接替设备", "")).strip():
            return None, "新接替设备与原设备相同，无需切换", None
        if target.get("status") == "已报废":
            return None, f"目标设备 {target.get('设备名称')} 已报废，不能接替", None
        if target.get("保养占用"):
            return None, f"目标设备 {target.get('设备名称')} 已开工保养，互斥冲突，不能接替", None

        terminate_reason = (
            f"接替对象变更为 {target.get('设备名称')}，经办人 {operator}；"
            f"变更原因：{reason or '未填写'}"
        )
        old["status"] = "已终止"
        old["pending"] = False
        old["终止原因"] = terminate_reason
        old["终止时间"] = datetime.now().strftime("%Y-%m-%d %H:%M")
        old.setdefault("办理记录", []).append(f"切换终止：{terminate_reason}")

        values = {
            "停测站点": old.get("停测站点"),
            "接替设备": target.get("设备名称"),
            "原观测设备": old.get("原观测设备", ""),
            "覆盖开始": coverage_start or old.get("覆盖开始"),
            "覆盖结束": coverage_end or old.get("覆盖结束"),
            "值班员": operator or old.get("值班员", ""),
            "接替原因": f"由接替单 {old.get('接替单号')} 切换而来：{reason or '原设备无法继续承担观测'}",
            "备注说明": f"原接替单 {old.get('接替单号')} 已终止后改派",
        }
        new_entry, missing = self.create_entry(values)
        if new_entry is None:
            # 新单登记失败时回滚原单终止，避免观测责任悬空
            old["status"] = "观测中"
            old["pending"] = False
            old.pop("终止原因", None)
            old.pop("终止时间", None)
            return None, "切换失败：" + "、".join(missing), None
        new_entry["原接替单"] = old.get("接替单号")
        new_entry.setdefault("办理记录", []).append(
            f"承接切换：原单 {old.get('接替单号')} 终止后由 {new_entry['接替设备']} 接替",
        )
        return new_entry, f"已切换至 {new_entry['接替设备']}，原单 {old.get('接替单号')} 终止原因已留存", old

    # ---------- 站点视角 ----------

    def station_assignment(self, station_code: str) -> dict[str, Any]:
        """供观测站点页面查询：当前承担观测的设备、活动接替单及原单终止原因。"""
        station = self._find_station(station_code)
        if station is None:
            return {"ok": False, "message": f"站点 {station_code} 不存在"}
        code = str(station.get("站点代码")).strip()
        active = self.active_orders(station_code=code)
        history = [
            {
                "接替单号": row.get("接替单号"),
                "接替设备": row.get("接替设备"),
                "status": row.get("status"),
                "覆盖开始": row.get("覆盖开始"),
                "覆盖结束": row.get("覆盖结束"),
                "终止原因": row.get("终止原因", ""),
                "终止时间": row.get("终止时间", ""),
            }
            for row in store.rows(self.MODULE)
            if str(row.get("停测站点", "")).strip() == code
            and row.get("status") in TERMINAL_STATUSES
        ]
        current = active[0] if active else None
        return {
            "ok": True,
            "station_code": code,
            "station_name": station.get("站点名称"),
            "station_status": station.get("status"),
            "current_equipment": current.get("接替设备") if current else None,
            "active_order": current,
            "active_count": len(active),
            "terminated_orders": history,
        }

    def domain_snapshot(self) -> dict[str, Any]:
        snapshot = super().domain_snapshot()
        rows = store.rows(self.MODULE)
        snapshot["active_observation"] = sum(
            1 for row in rows
            if row.get("status") in ACTIVE_STATUSES and self._is_in_window(row)
        )
        return snapshot
