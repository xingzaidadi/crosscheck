"""用例接入层:把各种格式的用例文件读成 RawCase(散文原样,不做语义解析)。

用例是业务数据,通常放 <workspace>/cases/。本模块只负责"读进来";建模成可执行规格
(ExecSpec)是 core/spec.py 的事。

格式可插拔(按扩展名分发,表头/键按名匹配,缺列容错,顺序无所谓):
  .xlsx/.xlsm —— 表头行 + 数据行
  .csv        —— 表头行 + 数据行
  .json       —— 对象数组,键用 RawCase 字段名或同义表头
列名/键名既认 RawCase 字段名(name/steps_text…),也认中文表头(用例名称/步骤描述…)。
"""
from __future__ import annotations

import re
from dataclasses import dataclass, fields as _dc_fields
from pathlib import Path
from typing import Any

# 用例编号:名字开头的 ASCII 串,允许内部含 '-'/'_'/'.'(TC-E1、TC-ORDER-001)。
_ID_HEAD = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._\-]*")

# 中文表头 → RawCase 字段(两侧空白 strip)
COLUMN_MAP = {
    "用例名称": "name",
    "用例等级": "level",
    "所属模块": "module",
    "标签": "tags",
    "前置条件": "preconditions",
    "备注": "notes",
    "步骤描述": "steps_text",
    "预期结果": "expected_text",
    "编辑模式": "edit_mode",
    "责任人(名称)": "owner_name",
    "责任人(ID)": "owner_id",
    "id": "name",
    "title": "name",
    "标题": "name",
    "priority": "level",
    "优先级": "level",
    "module": "module",
    "模块": "module",
    "precondition": "preconditions",
    "steps": "steps_text",
    "步骤": "steps_text",
    "expected": "expected_text",
    "预期": "expected_text",
    "role": "role",
    "角色": "role",
    "测试角色": "role",
    "test_data": "test_data",
    "测试数据": "test_data",
    "数据": "test_data",
    "risk": "risk",
    "风险": "risk",
    "风险点": "risk",
}


@dataclass
class RawCase:
    name: str
    level: str = ""
    module: str = ""
    tags: str = ""
    preconditions: str = ""
    notes: str = ""
    steps_text: str = ""
    expected_text: str = ""
    edit_mode: str = ""
    owner_name: str = ""
    owner_id: str = ""
    role: str = ""
    test_data: str = ""
    risk: str = ""
    row: int = 0            # 源文件行号/序号,便于回溯

    @property
    def case_id(self) -> str:
        """用例名前缀作 id:'TC01-新建...' → 'TC01';带连字符的编号整段保留。

        旧实现只按第一个 '-' 截断,'TC-E1 查看订单' 会被截成 'TC',同前缀用例
        在报告里互相覆盖。先取名字开头的 ASCII 编号串:编号里自带 '-'/'_' 时
        (如 TC-E1、TC-ORDER-001)整段保留;'TC01-新建' 这类"编号-中文描述"
        仍在中文处断开,兼容旧行为。
        """
        name = (self.name or "").strip()
        match = _ID_HEAD.match(name)
        if not match:
            return name
        head = match.group(0).rstrip("._-")
        return head or name

    @property
    def category(self) -> str:
        """所属模块路径的末两级,如 '模块/子模块'。"""
        parts = [s for s in self.module.replace("\\", "/").split("/") if s.strip()]
        return "/".join(parts[-2:]) if parts else ""


_FIELDS = {f.name for f in _dc_fields(RawCase)}


def _norm_key(h: Any) -> str | None:
    """表头/键 → RawCase 字段名:既认中文表头,也认字段名本身;认不出返回 None。"""
    if h is None:
        return None
    k = str(h).strip()
    if k in COLUMN_MAP:
        return COLUMN_MAP[k]
    if k in _FIELDS:
        return k
    return None


def _case_from_dict(d: dict, row: int) -> RawCase | None:
    """{RawCase字段: 值} → RawCase(name 必填);非字段键已在上游过滤。"""
    name = str(d.get("name", "") or "").strip()
    if not name:
        return None
    vals = {k: (str(v).strip() if v is not None else "") for k, v in d.items() if k in _FIELDS and k != "row"}
    vals["name"] = name
    vals["row"] = row
    return RawCase(**vals)


def _read_xlsx(path: str | Path, sheet: str | None = None) -> list[RawCase]:
    import openpyxl
    wb = openpyxl.load_workbook(path, data_only=True, read_only=True)
    ws = wb[sheet] if sheet else wb.worksheets[0]
    rows = ws.iter_rows(values_only=True)
    header = next(rows, None)
    if not header:
        wb.close()
        return []
    idx = {}
    for i, h in enumerate(header):
        key = _norm_key(h)
        if key:
            idx[key] = i
    if "name" not in idx:
        wb.close()
        raise ValueError(f"用例文件缺必需列 '用例名称'/name;实际表头={list(header)}")
    out = []
    for rn, row in enumerate(rows, start=2):
        d = {k: (row[i] if i < len(row) else None) for k, i in idx.items()}
        c = _case_from_dict(d, rn)
        if c:
            out.append(c)
    wb.close()
    return out


def _read_csv(path: str | Path, sheet: str | None = None) -> list[RawCase]:
    import csv
    out = []
    with open(path, encoding="utf-8-sig", newline="") as f:
        reader = csv.reader(f)
        header = next(reader, None)
        if not header:
            return []
        idx = {}
        for i, h in enumerate(header):
            key = _norm_key(h)
            if key:
                idx[key] = i
        if "name" not in idx:
            raise ValueError(f"CSV 缺必需列 '用例名称'/name;实际表头={header}")
        for rn, row in enumerate(reader, start=2):
            d = {k: (row[i] if i < len(row) else None) for k, i in idx.items()}
            c = _case_from_dict(d, rn)
            if c:
                out.append(c)
    return out


def _read_json(path: str | Path, sheet: str | None = None) -> list[RawCase]:
    import json
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if isinstance(data, dict):
        data = data.get("cases") or data.get("data") or []
    out = []
    for rn, item in enumerate(data or [], start=1):
        if not isinstance(item, dict):
            continue
        d = {}
        for k, v in item.items():
            nk = _norm_key(k)
            if nk:
                d[nk] = v
        if item.get("id") and item.get("title") and not item.get("name"):
            d["name"] = f"{item['id']} {item['title']}"
        c = _case_from_dict(d, rn)
        if c:
            out.append(c)
    return out


def _read_yaml(path: str | Path, sheet: str | None = None) -> list[RawCase]:
    import yaml
    data = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    if isinstance(data, dict):
        data = data.get("cases") or data.get("data") or []
    out = []
    for rn, item in enumerate(data or [], start=1):
        if not isinstance(item, dict):
            continue
        normalized = {}
        for key, value in item.items():
            normalized_key = _norm_key(key)
            if normalized_key:
                normalized[normalized_key] = value
        if item.get("id") and item.get("title") and not item.get("name"):
            normalized["name"] = f"{item['id']} {item['title']}"
        case = _case_from_dict(normalized, rn)
        if case:
            out.append(case)
    return out


# 读取器收口到通用注册表的 "case_reader" kind(按扩展名分发);
# 加格式只需 registry.register("case_reader", ".md", fn),或 workspace/plugins 追加,不改本文件。
from core import registry  # noqa: E402

for _ext, _fn in ((".xlsx", _read_xlsx), (".xlsm", _read_xlsx), (".xltx", _read_xlsx),
                  (".csv", _read_csv), (".json", _read_json), (".yaml", _read_yaml), (".yml", _read_yaml)):
    registry.register("case_reader", _ext, _fn)


def read_cases(path: str | Path, sheet: str | None = None) -> list[RawCase]:
    """按扩展名分发读用例 → RawCase 列表。未知扩展名按 Excel 尝试(向后兼容)。"""
    reader = registry.get("case_reader", Path(path).suffix.lower(), _read_xlsx)
    return reader(path, sheet)
