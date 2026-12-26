"""预期台账:业务用例的每条预期都必须有去向。

框架的目标不是"用例能跑就算过",而是让每条业务预期都能回答三个问题:

1. 有没有断言覆盖它?
2. 覆盖它的是严格断言、跨层 typed 断言,还是只能作辅助证据?
3. 没被覆盖的,属于哪一类**通用能力**缺失?

台账因此是"用例驱动框架能力增长"的接口:业务用例只提供预期文本,
台账把它折算成可排序的能力缺口;框架按缺口补能力,而不是逐条给业务用例打补丁。

本模块与业务无关:不包含任何业务字段、页面或表名,分类键是通用测试能力。
"""
from __future__ import annotations

import re
import unicodedata
from collections import Counter

from core.case_v2 import STRICT_OPERATORS
from core.evidence_model import evidence_required_for, normalize_provenance

_STEP_NUMBER = re.compile(r"^\s*(?:\d+[.、)]|[-*])\s*")
_WS = re.compile(r"\s+")
# 零宽字符/软连字符等不可见码点:人眼相同、字节不同,是台账漏配的常见来源。
_INVISIBLE = re.compile("[\\u200b-\\u200f\\u2060\\ufeff\\u00ad]")

# 通用能力类别:键、中文名、补这项能力时框架要做什么。
# 顺序即分类优先级(具体的在前,兜底在后)。
CAPABILITY_CLASSES: tuple[tuple[str, str, str], ...] = (
    ("validation_prompt", "校验提示/报错文案",
     "validation_message 断言:触发后读取提示/报错文案并比对"),
    ("input_constraint", "输入长度/格式约束",
     "输入约束断言:长度上限、格式限制与截断"),
    ("local_state", "浏览器本地状态",
     "本地存储断言:localStorage/rowKey/草稿结构"),
    ("paging", "分页与排序",
     "分页断言:页码、每页条数、排序方向"),
    ("filtering", "筛选与搜索",
     "筛选断言:按条件过滤后的结果集与条数"),
    ("numeric_formula", "数值与金额公式",
     "数值断言:解析数值并按公式/精度比较"),
    ("cross_field", "跨字段一致性",
     "关联断言:两字段按业务规则相等/一致"),
    ("table_scope", "行/列范围",
     "表格定位断言:指定行、列、表头或子表"),
    ("statistics", "数量统计",
     "计数断言:按当前筛选条件统计行/条数"),
    ("field_mapping", "字段映射/取值",
     "取值断言:页面字段与来源数据逐项对应"),
    ("state_flow", "状态流转",
     "状态断言:读取状态字段并比对流转前后值"),
    ("api_contract", "接口/事件契约",
     "接口契约断言:返回结构、必含字段、事件与幂等"),
    ("data_write", "数据写入/落库",
     "数据库断言:表/字段/行存在且内容正确"),
    ("field_linkage", "字段联动/回填",
     "联动断言:来源字段变更后目标字段值同步"),
    ("file_io", "文件导入导出",
     "文件断言:下载文件名/内容、导入结果"),
    ("comparison", "大小比较",
     "比较断言:大于/小于/区间"),
    ("display_format", "展示与格式",
     "展示断言:可见性、文本、格式化输出"),
    ("control_state", "控件可用状态",
     "控件状态断言:置灰/禁用/只读/可编辑/可点击/按钮"),
    ("permission", "权限可见性",
     "权限断言:角色下的可见/可操作范围"),
    ("persistence", "持久化恢复",
     "恢复断言:刷新/重进后的草稿与筛选条件"),
    ("data_refresh", "数据刷新/替换",
     "刷新断言:动作后列表/表格重新加载并与来源一致"),
    ("interaction", "交互结果",
     "交互断言:弹窗打开/关闭、页签切换结果"),
    ("other", "其他",
     "需人工拆解为上述通用能力之一"),
)

_PATTERNS: dict[str, re.Pattern] = {
    "validation_prompt": re.compile(
        r"提示|报错|错误(?:信息|提示)|校验(?:提示|信息|失败|不通过)|必填|不允许|不能|禁止|无效"),
    "control_state": re.compile(
        r"置灰|灰显|禁用|只读|不可编辑|可编辑|不可点击|可点击|锁定|勾选|选中"
        r"|readonly|按钮|编辑"),
    "input_constraint": re.compile(
        r"maxLength|最多\s*\d+\s*个?\s*字符|字符(?:长度|数)|长度限制|输入限制|截断"),
    "local_state": re.compile(
        r"localStorage|sessionStorage|rowKey|deletedRowKeys|deletedKeyRows|本地行"
        r"|本地新增|本地草稿|浏览器存储"),
    "paging": re.compile(
        r"分页|翻页|页码|每页|pageSize|pageNum|升序|降序|排序"),
    "filtering": re.compile(r"筛选|搜索|过滤"),
    "numeric_formula": re.compile(
        r"金额|价格|单价|合计|小计|费用|税率|运费|货物险|时长|费率|公式|计算"
        r"|四舍五入|保留\s*\d+\s*位|等于.{0,12}[×*+\-/]|[=＝].{0,20}[×*/+]"),
    "cross_field": re.compile(r"一致|相同|相等|对应|匹配|同步"),
    "table_scope": re.compile(
        r"第\s*\d+\s*行|首行|末行|行数据|每行|逐行|空白行|表头|列(?:名|值|顺序)"
        r"|单元格|子表|明细"),
    "statistics": re.compile(r"数量|条数|总数|个数|计数|统计|共\s*\d+\s*条"),
    "field_mapping": re.compile(r"字段值|取值正确|字段映射|各字段.{0,6}取"),
    "state_flow": re.compile(
        r"状态\s*(?:[=＝]|变为|更新为|切换为|改为|为|是|→)|状态流转"
        r"|审批(?:通过|驳回|流程)|驳回|撤回|作废|终态|回退|进入编辑|编辑按钮"
        r"|空(?:数据)?状态"),
    "api_contract": re.compile(
        r"接口|API|回调|事件|幂等|BPM|返回\s*[{A-Za-z]|正常返回|空数组|结构"
        r"|必含字段|类型\s*(?:[=＝]|为)"),
    "data_write": re.compile(
        r"写入|落库|入库|保存到(?:服务端|数据库)|数据库中"),
    "field_linkage": re.compile(r"联动|带出|回填|自动填充|同步到|带入"),
    "file_io": re.compile(r"导出|下载|上传|附件|文件名|Excel|excel|导入|Blob"),
    "comparison": re.compile(r"大于|小于|不低于|不高于|[><≥≤]"),
    "display_format": re.compile(
        r"显示|展示|可见|隐藏|不展示|不显示|出现|格式|精度|超长|截断|%"
        r"|滚动|列宽|宽度|高度|布局"),
    "permission": re.compile(r"权限|角色|越权|可见范围|数据范围"),
    "persistence": re.compile(r"草稿|恢复|迁移|保存后|刷新后|重新进入|重启"),
    "data_refresh": re.compile(
        r"刷新|重新加载|重新请求|初始化|全量替换|清除|不受影响|旧数据|新数据"),
    "interaction": re.compile(
        r"点击|切换|弹窗|弹框|关闭|取消|确定|页签|跳转|回到列表|返回列表"
        r"|返回按钮|返回上一页"),
}

_CLASS_BY_KEY = {key: (label, suggestion) for key, label, suggestion in CAPABILITY_CLASSES}


def split_expectations(text) -> list[str]:
    """把用例原文预期切成逐条预期,去掉步骤编号和空行。

    先做 NFKC/不可见字符清理,再剥编号:全角"１．"同样按步骤号处理,
    否则全角编号行会整行残留,既进不了台账也匹配不上断言。
    """
    lines: list[str] = []
    for line in str(text or "").splitlines():
        cleaned = _INVISIBLE.sub("", unicodedata.normalize("NFKC", line))
        stripped = _STEP_NUMBER.sub("", cleaned).strip()
        if stripped:
            lines.append(stripped)
    return lines


def _key(value) -> str:
    """归一化匹配键:只折叠编码/空白差异,不做语义模糊。

    NFKC 把全角数字/字母/标点折成半角(ＵＡＴ０３７ → UAT037)，
    全角空格(\\u3000)与零宽字符清理后按空白折叠。整行仍要求完全相等:
    改一个词依旧判"不可判定",否则真实差异会被归一化掩盖。
    """
    text = unicodedata.normalize("NFKC", str(value or ""))
    text = _INVISIBLE.sub("", text)
    return _WS.sub(" ", text).strip()


def classify_expectation(line: str) -> dict:
    """把一条未被严格覆盖的预期归到通用能力类别。"""
    text = str(line or "")
    for key, _label, _suggestion in CAPABILITY_CLASSES:
        pattern = _PATTERNS.get(key)
        if pattern is not None and pattern.search(text):
            label, suggestion = _CLASS_BY_KEY[key]
            return {"class": key, "label": label, "suggestion": suggestion}
    label, suggestion = _CLASS_BY_KEY["other"]
    return {"class": "other", "label": label, "suggestion": suggestion}


def _kind(oracle: dict) -> str:
    exec_shape = oracle.get("exec") if isinstance(oracle.get("exec"), dict) else {}
    return str(exec_shape.get("kind") or oracle.get("kind") or "")


def _status(matched: list[dict]) -> str:
    """一条预期的最佳去向。优先级:严格 > 跨层 typed > 弱 > 仅观测 > 人工 > 无。"""
    ui = [o for o in matched if str(o.get("proof") or "") == "ui"]
    if any(str(o.get("operator") or "") in STRICT_OPERATORS for o in ui):
        return "strict"
    typed_layer = [o for o in matched
                   if str(o.get("proof") or "") in {"api", "db"}
                   and _kind(o) not in {"api_observed", "db_observed"}]
    if typed_layer:
        return "cross_layer"
    if ui:
        return "weak"
    if any(str(o.get("proof") or "") in {"api", "db"} for o in matched):
        return "observed"
    if matched:
        return "manual"
    return "unmatched"


def build_expectation_ledger(case: dict) -> dict:
    """逐行对账一份 v2 用例的预期与断言。

    ``status`` 取值:
      strict       UI 严格算子断言(唯一能独立让用例通过)
      cross_layer  API/DB typed 断言(可判定,但不参与 UI 门禁)
      weak         UI 弱断言(contains/exists,只作辅助证据)
      observed     API/DB 仅有观测型断言(不知道预期值)
      manual       只有人工观察项
      unmatched    没有任何断言
    """
    case = case or {}
    source = case.get("source") if isinstance(case.get("source"), dict) else {}
    lines = split_expectations(source.get("expected"))
    if not lines and isinstance(case.get("expected"), list):
        lines = [str(item).strip() for item in case["expected"] if str(item).strip()]

    by_source: dict[str, list[dict]] = {}
    by_id: dict[str, dict] = {}
    for oracle in case.get("oracles") or []:
        if not isinstance(oracle, dict):
            continue
        key = _key(oracle.get("source"))
        if key:
            by_source.setdefault(key, []).append(oracle)
        if oracle.get("id"):
            by_id[str(oracle["id"])] = oracle

    # 显式映射:用例对文字对不齐时,source.expected_map 把"原文预期行"指向
    # oracle id 或 oracle.source 原文;仍是精确(归一后)匹配,不是模糊关联。
    override = source.get("expected_map") if isinstance(source.get("expected_map"), dict) else {}

    def _override_match(line: str) -> list[dict]:
        for raw_line, target in override.items():
            if _key(raw_line) != _key(line):
                continue
            name = str(target or "").strip()
            if name in by_id:
                return [by_id[name]]
            return by_source.get(_key(name), [])
        return []

    rows: list[dict] = []
    status_counts: Counter = Counter()
    demand_counts: Counter = Counter()
    demand_status: dict[str, Counter] = {}
    for line in lines:
        matched = by_source.get(_key(line), []) or _override_match(line)
        status = _status(matched)
        status_counts[status] += 1
        row = {
            "line": line,
            "status": status,
            "oracle_ids": [str(o.get("id") or "") for o in matched if o.get("id")],
            "proofs": sorted({str(o.get("proof") or "") for o in matched} - {""}),
            "kinds": sorted({_kind(o) for o in matched} - {""}),
        }
        if matched:
            # 一.1:预期行带上判定标准的来源(谁定、依据什么)与证据要求。
            evidence: list[str] = []
            for oracle in matched:
                for item in evidence_required_for(oracle):
                    if item not in evidence:
                        evidence.append(item)
            row["evidence_required"] = evidence
            for oracle in matched:
                raw_prov = oracle.get("provenance")
                if isinstance(raw_prov, dict):
                    try:
                        row["provenance"] = normalize_provenance(raw_prov)
                    except ValueError:
                        row["provenance"] = None
                    break
        if status not in {"strict", "cross_layer"}:
            row.update(classify_expectation(line))
            demand_counts[row["class"]] += 1
            demand_status.setdefault(row["class"], Counter())[status] += 1
        rows.append(row)

    total = len(rows)
    covered = sum(count for status, count in status_counts.items() if status != "unmatched")
    judgeable = status_counts["strict"] + status_counts["cross_layer"]
    unresolved = status_counts["manual"] + status_counts["unmatched"]
    demand = []
    for key, label, suggestion in CAPABILITY_CLASSES:
        count = demand_counts.get(key, 0)
        if not count:
            continue
        examples = [row["line"] for row in rows if row.get("class") == key][:2]
        demand.append({"class": key, "label": label, "suggestion": suggestion,
                       "count": count, "examples": examples,
                       "by_status": dict(demand_status.get(key) or {})})

    return {
        "total": total,
        "covered": covered,
        "strict_covered": status_counts["strict"],
        "cross_layer_covered": status_counts["cross_layer"],
        "weak_covered": status_counts["weak"],
        "observed": status_counts["observed"],
        "manual": status_counts["manual"],
        "unresolved": unresolved,
        "judgeable": judgeable,
        "coverage": round(covered / total, 3) if total else None,
        "strict_coverage": round(judgeable / total, 3) if total else None,
        "by_status": dict(status_counts),
        "capability_demand": demand,
        "demand_total": sum(demand_counts.values()),
        "rows": rows,
    }


def aggregate_expectation_ledgers(ledgers: list[dict]) -> dict:
    """把多份用例台账汇总成编译/运行级能力缺口。"""
    ledgers = [item for item in ledgers if isinstance(item, dict)]
    total = sum(int(item.get("total") or 0) for item in ledgers)
    covered = sum(int(item.get("covered") or 0) for item in ledgers)
    judgeable = sum(int(item.get("judgeable") or 0) for item in ledgers)
    unresolved = sum(int(item.get("unresolved") or 0) for item in ledgers)
    status_counts: Counter = Counter()
    demand_counts: Counter = Counter()
    demand_status: dict[str, Counter] = {}
    examples: dict[str, list[str]] = {}
    for ledger in ledgers:
        status_counts.update(ledger.get("by_status") or {})
        for item in ledger.get("capability_demand") or []:
            key = str(item.get("class") or "other")
            demand_counts[key] += int(item.get("count") or 0)
            demand_status.setdefault(key, Counter()).update(item.get("by_status") or {})
            bucket = examples.setdefault(key, [])
            for line in item.get("examples") or []:
                if len(bucket) < 2 and line not in bucket:
                    bucket.append(line)

    demand = []
    for key, label, suggestion in CAPABILITY_CLASSES:
        count = demand_counts.get(key, 0)
        if not count:
            continue
        demand.append({"class": key, "label": label, "suggestion": suggestion,
                       "count": count, "examples": examples.get(key, []),
                       "by_status": dict(demand_status.get(key) or {})})

    return {
        "cases": len(ledgers),
        "total": total,
        "covered": covered,
        "judgeable": judgeable,
        "unresolved": unresolved,
        "coverage": round(covered / total, 3) if total else None,
        "strict_coverage": round(judgeable / total, 3) if total else None,
        "by_status": dict(status_counts),
        "capability_demand": demand,
        "demand_total": sum(demand_counts.values()),
    }
