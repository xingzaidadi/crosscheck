"""用例生成器:把散文用例编译成"工具可执行"的 v2 结构化用例。

与 ``core.case_compile`` 的分工:
  * case_compile 只做"能转就转、不能转就记 NOT_OBSERVABLE";
  * 本模块在此之上增加**可执行性闸门**:步骤必须落在受控动作词表且目标在页模型
    白名单内;预期必须落成 typed oracle;任何一条转不出来,用例进复核队列,
    **绝不**生成假动作、也不静默丢弃预期。

三类产物(每条用例有且只有一个 status):
  executable        : 步骤/断言全部可机判,可交给 UI 执行器
  blocked_by_data   : 用例本身没问题,但缺少前置测试数据(带 requirements 明细)
  needs_api         : 预期属于接口/代码层,UI 执行器做不了,交给接口测试
  needs_review      : 步骤或预期有无法映射的内容,需人工/LLM 补全后重生成

设计原则:生成器只认"页面可观察的事实"(文案、列名、页码、条数、URL、控件状态),
不接受"整体感觉"类描述。页模型(profile)提供路由、页签、列名、控件白名单和测试
数据夹具,让规则有据可依;没有依据就报错,而不是猜。
"""
from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Iterable

import yaml

from core.case_v2 import STRICT_OPERATORS, validate_v2
from core.fixture_registry import load_ledger, merge_fixture
from core.oracle_kinds import (HTTP_RE, JUDGEABLE_OPERATORS, clean_api_path,
                               is_destructive_api, is_readonly_api, quotes)
from core.provenance import build_provenance
from core.ui_state_patterns import ui_state_oracles
from core.vocabulary import PRESENCE_LIST, load_vocabulary

# ── 动作词表(与 core.case_execution.STEP_ACTION_MAP 对齐)────────────────
STEP_VERBS = {
    "page": ("进入", "访问", "打开", "前往"),
    "click": ("点击", "点一下", "单击"),
    "fill": ("输入", "填写", "填入"),
    "select": ("下拉选择", "选择"),
    "check": ("勾选",),
    "uncheck": ("取消勾选",),
    "switch_tabs": ("切换",),
    "go_to_page": ("翻到", "跳到", "翻页"),
    "open_first_record": ("进入第一条", "打开第一条"),
}

# 写操作关键词:只影响风险等级,不再阻断执行(需显式授权)。
WRITE_TEXT = re.compile(r"新建|保存|提交|删除|转办|复制|导入|上传|锁定|解锁|暂存|确定|发布|撤回|驳回|废弃")
DESTRUCTIVE_TEXT = re.compile(r"删除|废弃|作废|无需测算")

# 页面上可被断言为"不可见/不可用"的否定词
ABSENCE = re.compile(r"不显示|不会(?:显示|出现|展示)|不可见|不出现|不展示|隐藏|不可用|不可点击|置灰|禁用|无(?:输入框|按钮)")
# 未给具体值的动作:输入/选择但没有值
VALUE_HINT = re.compile(r"[「“\"]([^」”\"]{1,60})[」”\"]")

# 明确属于接口/代码层、UI 上不可见的描述
API_LAYER = re.compile(
    r"\b(?:GET|POST|PUT|DELETE|PATCH)\s+/|Promise\.reject|localStorage|行内存储|"
    r"返回\s*(?:true|false|\{[^}]*\}|[A-Z][A-Za-z]+\s*结构)|必含字段|响应(?:结构|体)|"
    r"请求参数|接口(?:调用|请求|返回)|幂等|eventId|rowKey|deletedRowKeys|"
    r"price_library|price_complete_data|approved_value|数据库|SDK|completeRelatedRows",
    re.I,
)

# 前置数据状态关键词 → 夹具键的业务词表在 workspace profile 的 ``data_keywords``
# (本模块只读 profile,不含任何业务词)。


@dataclass
class Issue:
    code: str
    message: str
    line: str = ""


@dataclass
class DataRequirement:
    key: str
    description: str
    status: str = "missing"      # available | missing
    refs: list[str] = field(default_factory=list)
    reason: str = ""             # missing 时的原因(fixture ledger 的 blocked 原因)


@dataclass
class GeneratedCase:
    case: dict[str, Any]
    status: str
    issues: list[Issue] = field(default_factory=list)
    data: list[DataRequirement] = field(default_factory=list)
    coverage: dict[str, Any] = field(default_factory=dict)


def _lines(text: str) -> list[str]:
    rows: list[str] = []
    for raw in str(text or "").replace("\r", "").split("\n"):
        line = re.sub(r"^\s*(?:\d+[.、)）]|[-*])\s*", "", raw).strip()
        if line:
            rows.append(line)
    return rows


def _q(text: str) -> list[str]:
    """取全角/直角引号里的字面文本(与 case_compile 共用同一正则)。"""
    return quotes(text)


class PageProfile:
    """被测系统的页面知识:路由、页签、列名、控件白名单、测试数据夹具。"""

    def __init__(self, data: dict[str, Any], base_dir: Path | None = None):
        self.data = data or {}
        self.base_dir = base_dir
        self._ledger: dict[str, Any] | None = None
        self._vocabulary: set[str] | None = None

    @classmethod
    def load(cls, path: str | Path) -> "PageProfile":
        target = Path(path)
        return cls(yaml.safe_load(target.read_text(encoding="utf-8")) or {}, target.parent)

    @property
    def base_url(self) -> str:
        return str(self.data.get("base_url") or "").rstrip("/")

    def route_for(self, module: str) -> dict[str, Any]:
        best: tuple[int, dict[str, Any]] = (0, {})
        for rule in self.data.get("routes") or []:
            match = str(rule.get("module_regex") or "")
            if match and re.search(match, module or ""):
                score = len(match)
                if score > best[0]:
                    best = (score, dict(rule))
        return best[1]

    def fixture(self, key: str) -> dict[str, Any]:
        base = dict((self.data.get("fixtures") or {}).get(key) or {})
        if base.get("present") is True:
            return base
        entry = (self.fixture_ledger().get("fixtures") or {}).get(key)
        if isinstance(entry, dict):
            base = merge_fixture(base, entry)
        return base

    def fixture_ledger(self) -> dict[str, Any]:
        """数据准备 ledger:profile 引用 workspace 生成的文件(相对 profile 目录解析)。

        引用缺失/格式不符时返回空 ledger——只认显式声明的证据,不猜数据可用。
        """
        if self._ledger is None:
            ref = self.data.get("fixture_ledger")
            ledger: dict[str, Any] = {}
            if isinstance(ref, str) and ref.strip():
                path = Path(ref)
                if not path.is_absolute() and self.base_dir is not None:
                    path = self.base_dir / path
                ledger = load_ledger(path)
            self._ledger = ledger if isinstance(ledger, dict) else {}
        return self._ledger

    def controls(self, page_kind: str = "") -> set[str]:
        controls = self.data.get("controls") or {}
        pool: set[str] = set()
        for name, values in controls.items():
            if page_kind and name not in {page_kind, "common"}:
                continue
            pool.update(str(item) for item in values or [])
        return pool

    def vocabulary_files(self) -> list[Path]:
        """profile 声明的词表文件(相对 profile 目录解析);缺失按空词表处理。"""
        refs = self.data.get("vocabulary_files") or []
        if isinstance(refs, str):
            refs = [refs]
        paths: list[Path] = []
        for ref in refs if isinstance(refs, list) else []:
            if not str(ref or "").strip():
                continue
            path = Path(str(ref))
            if not path.is_absolute() and self.base_dir is not None:
                path = self.base_dir / path
            paths.append(path)
        return paths

    def vocabulary_texts(self) -> set[str]:
        """已登记词表文案:内联 ``vocabulary`` + ``vocabulary_files``(证据学习产物)。"""
        if self._vocabulary is None:
            texts: set[str] = set()
            for item in self.data.get("vocabulary") or []:
                text = str(item.get("text") if isinstance(item, dict) else item or "").strip()
                if text:
                    texts.add(text)
            for path in self.vocabulary_files():
                texts.update(load_vocabulary(path))
            self._vocabulary = texts
        return set(self._vocabulary)

    def known_texts(self) -> set[str]:
        """页模型登记的已知文案 ∪ 已学习词表;存在性列表只对这里面的 token 下断言。"""
        return {str(item) for item in self.data.get("known_texts") or []} | self.vocabulary_texts()

    def tab_labels(self) -> list[str]:
        return [str(item) for item in self.data.get("tabs") or []]

    def row_actions(self) -> set[str]:
        """行内操作按钮:同一文案在其他行仍可见,全页可见性不能证明某行按钮消失。"""
        return {str(item) for item in self.data.get("row_actions") or []}

    def data_hooks(self) -> list[dict[str, Any]]:
        """URL 参数 → 数据集依赖。分页/筛选能否观察取决于数据量,页模型显式声明。"""
        return [dict(item) for item in self.data.get("data_hooks") or []]

    def data_keywords(self) -> list[tuple[re.Pattern, str, str]]:
        """前置数据关键词 → 夹具键。业务词表在 profile(data_keywords),core 零业务。"""
        rows: list[tuple[re.Pattern, str, str]] = []
        for item in self.data.get("data_keywords") or []:
            if not isinstance(item, dict) or not item.get("pattern") or not item.get("fixture"):
                continue
            rows.append((re.compile(str(item["pattern"])), str(item["fixture"]),
                         str(item.get("description") or item["fixture"])))
        return rows

    def status_fixtures(self) -> dict[str, str]:
        """状态码 → 夹具键。profile 显式 ``status_fixtures`` 优先,缺省从 ``*_record`` 夹具推导。"""
        mapping = {str(code): str(key)
                   for code, key in (self.data.get("status_fixtures") or {}).items()
                   if code and key}
        for key in (self.data.get("fixtures") or {}):
            if str(key).endswith("_record"):
                code = str(key)[:-len("_record")].upper()
                mapping.setdefault(code, str(key))
        return mapping

    def status_text(self) -> dict[str, str]:
        """状态码 → 页面展示文案。业务文案在 profile(status_text),缺省回落到状态码本身。"""
        return {str(code): str(text)
                for code, text in (self.data.get("status_text") or {}).items()
                if code and text}

    def normalize_path(self, url: str) -> str:
        for alias, real in (self.data.get("path_aliases") or {}).items():
            if url.startswith(str(alias)):
                return str(real) + url[len(str(alias)):]
        return url

    def cleanup_contracts(self) -> list[dict[str, Any]]:
        """写用例清理契约:profile 引用 workspace 配置文件(相对 profile 目录解析)。

        真实表名/列名只存在于 workspace 配置,core 不内置任何业务表名。引用文件
        缺失或格式不符时返回空列表——没有契约就不生成 cleanup,由 validate_v2
        报 CONTRACT_INVALID,绝不猜表名。
        """
        ref = self.data.get("cleanup_contracts")
        rows: Any = []
        if isinstance(ref, str) and ref.strip():
            path = Path(ref)
            if not path.is_absolute() and self.base_dir is not None:
                path = self.base_dir / path
            if path.is_file():
                try:
                    loaded = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
                except (OSError, yaml.YAMLError):
                    loaded = {}
                rows = loaded.get("contracts") if isinstance(loaded, dict) else loaded
        elif isinstance(ref, list):
            rows = ref
        return [dict(item) for item in (rows or []) if isinstance(item, dict)]

    def api_placeholders(self) -> dict[str, str]:
        """接口路径占位符 → 夹具键。业务映射在 profile(api_placeholders),core 零业务。"""
        return {str(key): str(value)
                for key, value in (self.data.get("api_placeholders") or {}).items()
                if key and value}


def _resolve_url(profile: PageProfile, route: dict[str, Any]) -> tuple[str, list[DataRequirement], list[Issue]]:
    """按路由模板和夹具生成 URL;夹具缺失 → 数据需求缺失,不编造 id。"""
    issues: list[Issue] = []
    needs: list[DataRequirement] = []
    url = str(route.get("url") or "")
    for key in route.get("requires") or []:
        fixture = profile.fixture(str(key))
        refs = [str(item) for item in fixture.get("refs") or [] if item]
        requirement = DataRequirement(
            key=str(key), description=str(fixture.get("description") or key),
            status="available" if fixture.get("present") and refs else "missing", refs=refs,
            reason=str(fixture.get("blocked_reason") or ""))
        needs.append(requirement)
        if requirement.status == "missing":
            message = f"缺少测试数据:{requirement.description}"
            if requirement.reason:
                message += f"（原因:{requirement.reason}）"
            issues.append(Issue("DATA_MISSING", message, route.get("module_regex", "")))
    if not url:
        issues.append(Issue("NAVIGATION_UNRESOLVED", "该模块没有配置页面路由", route.get("module_regex", "")))
        return "", needs, issues
    if "{" in url:
        values: dict[str, str] = {}
        for key in re.findall(r"\{(\w+)\}", url):
            fixture = profile.fixture(key)
            if fixture.get("value"):
                values[key] = str(fixture["value"])
            elif fixture.get("refs"):
                values[key] = str(fixture["refs"][0])
        try:
            url = url.format(**values)
        except KeyError as exc:
            message = f"路由占位符无夹具取值:{exc}"
            reason = str(profile.fixture(exc.args[0]).get("blocked_reason") or "") if exc.args else ""
            if reason:
                message += f"（原因:{reason}）"
            issues.append(Issue("DATA_MISSING", message, url))
            return "", needs, issues
    if url.startswith("/"):
        url = profile.base_url + url
    return url, needs, issues


def _step_target(text: str) -> str:
    quoted = _q(text)
    return quoted[0] if quoted else ""


def _compile_steps(profile: PageProfile, route: dict[str, Any], steps_text: str,
                   url: str) -> tuple[list[dict[str, Any]], list[Issue]]:
    steps: list[dict[str, Any]] = []
    issues: list[Issue] = []
    if url:
        steps.append({"action": "page", "target": url})
    page_kind = str(route.get("page") or "")
    controls = profile.controls(page_kind)
    known_texts = profile.known_texts()
    for line in _lines(steps_text):
        if re.match(r"^(查看|检查|观察|校验|确认|等待|保持|不勾选|不选择)", line):
            continue  # 观察类描述不产生动作,交给断言
        if re.search(r"(模拟|构造|重复发送|手动修改\s*localStorage|在浏览器控制台)", line):
            issues.append(Issue("EXTERNAL_INJECTION", "需要外部注入/构造,UI 动作词表不可表达", line))
            continue
        if re.search(r"(切换|依次切换).{0,4}页签", line) or re.search(r"切换到.+页签", line):
            labels = [item for item in _q(line) if item in profile.tab_labels()]
            if labels:
                steps.append({"action": "switch_tabs", "targets": labels})
            else:
                issues.append(Issue("AMBIGUOUS_STEP", "页签切换未给出页模型中的页签名", line))
            continue
        if re.search(r"(尝试|校验|验证).{0,8}(不可点击|不支持|拦截)", line):
            issues.append(Issue("EXPECTED_BLOCK_UNSUPPORTED",
                                "该步骤是『尝试被拦截』,执行器没有 attempt-and-expect-fail 语义", line))
            continue
        page_match = re.search(r"(?:访问|进入|打开|前往)\s*(/\S+)", line)
        if page_match:
            target = page_match.group(1).rstrip("，。；;")
            steps.append({"action": "page", "target": profile.base_url + profile.normalize_path(target)})
            continue
        if re.search(r"(进入|访问|打开).{0,20}(页面|页|弹框|列表)", line):
            continue  # 页面到达由 page 步骤覆盖
        page_match = re.search(r"(?:翻到|跳到)第\s*(\d+)\s*页", line)
        if page_match:
            steps.append({"action": "go_to_page", "value": int(page_match.group(1))})
            continue
        # 行内操作常写成「点击某条记录的『复制』按钮」,点击与按钮名之间隔着描述;
        # 只允许有限跨度,避免跨句误抓。
        click_match = re.search(
            r"(点击|单击|点一下)[^。；;]{0,24}?"
            r"[「“\"']?(批量删除|无需测算|新建|复制|查看|编辑|转办|删除|提交|保存|返回|"
            r"确定|取消|添加行|暂存|数据导出|模板导入|锁定|已锁定|完成|重试|查询|搜索|重置|"
            r"收起|下一页)"
            r"[」”\"']?", line)
        if click_match:
            label = click_match.group(2)
            if label in controls or label in known_texts:
                steps.append({"action": "click", "target": label})
            else:
                issues.append(Issue("AMBIGUOUS_STEP", f"控件『{label}』不在页模型白名单", line))
            continue
        # 带控件词的口语步骤:「在“X”输入框输入 Y」「在“X”下拉框中选择 Y」。
        # 不加引号的旧 inline 规则会把"输入框"的"输入"吃成动词,值落到 NEEDS_VALUE。
        control_input = re.search(
            r"(?:在|向)\s*[「“‘\"']([^「」“”‘’\"'\s，,。；]{1,20})[」”’\"']\s*"
            r"(?:输入框|搜索框|文本框|下拉框|选择框|选择器|筛选框|条件框)\s*(?:中|里|内)?\s*"
            r"(输入|填写|填入|选择)\s*[:：]?\s*"
            r"[「“‘\"']?([^「」“”‘’\"'\s，,。；]{1,80})[」”’\"']?", line)
        if control_input:
            label = control_input.group(1).strip()
            verb = control_input.group(2)
            value = control_input.group(3).strip()
            steps.append({"action": "select" if verb == "选择" else "fill",
                          "target": label, "value": value})
            continue
        # 口语步骤「在“X”输入“Y”」「在X选择Y」:没有"为/："连接词,也常不加引号。
        # 旧词表只认"输入…为…",这类真实用例步骤会落成 UNMAPPED_STEP。
        inline = re.search(
            r"(?:在|向)\s*[「“‘\"']?([^「」“”‘’\"'\s，,。；]{1,20})[」”’\"']?\s*"
            r"(?:中|里|内)?\s*(输入|填写|填入|选择)\s*[:：]?\s*"
            r"[「“‘\"']?([^「」“”‘’\"'\s，,。；]{0,80})[」”’\"']?"
            r"(?=\s*(?:[，,。；;]|$|然后|并|点击))", line)
        if inline:
            label = inline.group(1).strip()
            verb = inline.group(2)
            value = inline.group(3).strip()
            if not value:
                issues.append(Issue("NEEDS_VALUE", "输入动作没有给出具体值", line))
                continue
            steps.append({"action": "select" if verb == "选择" else "fill",
                          "target": label, "value": value})
            continue
        if re.search(r"(输入|填写|填入)", line):
            quoted = _q(line)
            label = quoted[0] if len(quoted) >= 1 else ""
            value = quoted[1] if len(quoted) >= 2 else ""
            if not value:
                issues.append(Issue("NEEDS_VALUE", "输入动作没有给出具体值", line))
                continue
            steps.append({"action": "fill", "target": label, "value": value})
            continue
        # 「勾选第一条记录」是受控动作 select_first_row(执行器在弹框/表格里取首个可见
        # checkbox),目标不是具名控件;其余勾选必须落在控件白名单上。
        if re.search(r"^(?:勾选|选中|选择)\s*(?:第\s*[一1]\s*[条行]|首[条个行]|第一个)", line):
            steps.append({"action": "select_first_row"})
            continue
        if re.search(r"(勾选|取消勾选)", line):
            label = _step_target(line)
            if label and (label in controls or label in known_texts):
                steps.append({"action": "check" if "勾选" in line and "取消" not in line else "uncheck",
                              "target": label})
            else:
                issues.append(Issue("AMBIGUOUS_STEP", "勾选目标不是页面上具名控件(行内 checkbox 无法稳定定位)", line))
            continue
        if re.search(r"(输入|选择|设置).{0,12}(为|：|:)", line):
            issues.append(Issue("AMBIGUOUS_STEP", "输入/选择缺少可定位的字段与值", line))
            continue
        if re.search(r"(在|通过|按)\S{0,12}(筛选|搜索|过滤)", line):
            issues.append(Issue("NEEDS_VALUE", "筛选条件没有给出具体字段/值", line))
            continue
        # 其余句子(纯描述)不生成动作;但若含明确动作词仍无法映射,必须记录。
        if re.search(r"(点击|输入|选择|勾选|切换|翻页|上传|下载)", line):
            issues.append(Issue("UNMAPPED_STEP", "含动作词但无法映射到受控动作", line))
    # 去重(连续同 action + target)
    deduped: list[dict[str, Any]] = []
    for step in steps:
        if deduped and deduped[-1] == step:
            continue
        if step.get("action") == "click" and any(
                prev.get("action") == "switch_tabs" and step.get("target") in (prev.get("targets") or [])
                for prev in deduped):
            continue
        deduped.append(step)
    # 查询框输入(后接「查询/搜索/筛选/重置」点击,或字段名本身是搜索条件)
    # 编译为 filter 步骤:回放时带 purpose=query,风险策略按只读输入放行,
    # 不再被当成"改表单"的写动作拦下。写入字段(后接保存/提交)保持 fill。
    from core.query_steps import normalize_query_steps
    return normalize_query_steps(deduped), issues


# 状态码 → 页面文案的映射在 profile(status_text),core 零业务。


def _oracle(kind: str, *, value: Any, expected: Any, operator: str, source: str,
            subject: str = "", strength: str = "L1", restricted: bool = False,
            **extra: Any) -> dict[str, Any]:
    oracle = {
        "id": "", "subject": subject or str(value), "operator": operator,
        "expected": expected, "proof": "ui", "strength": strength,
        "kind": kind, "source": source,
        "exec": {"kind": kind, "value": value, "expected": expected, "source": source,
                 "fields": [], **extra},
    }
    if restricted:
        # 受限断言:只覆盖行的部分语义(公共列/控件存在性等),原行仍留在 open_questions。
        oracle["restricted"] = True
        oracle["exec"]["restricted"] = True
    return oracle


def _api_oracle(method: str, path: str, source: str) -> dict[str, Any]:
    return {
        "id": "", "subject": f"{method.upper()} {path}", "operator": "equals",
        "expected": 200, "proof": "api", "strength": "L1", "kind": "api_status",
        "source": source,
        "exec": {"kind": "api_status", "value": 200, "expected": 200,
                 "method": method.upper(), "path": path, "path_template": path,
                 "source": source, "fields": []},
    }


# ── 接口层编译(R1.3):步骤里的 HTTP 调用 → 只读 api_calls;预期行 → api 断言 ──
_API_PARAM_LINE = re.compile(r"^参数\s*[:：]\s*(.+)$")
_API_BOUNDARY_LINE = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)\s*边界值\s*[:：]\s*(.+)$")
_API_BODY_LINE = re.compile(r"^body\s*[:：]", re.I)
_API_WRITE_WORD = re.compile(r"\b(?:PUT|DELETE|PATCH|POST)\b")
_API_BLOCK_WORD = re.compile(r"拦截|报错|错误|失败|提示|拒绝|无效|异常")
_API_SUCCESS_WORD = re.compile(r"正常|默认|最大|最小|成功|有效|通过")
_API_FIELD_LIST = re.compile(r"(?:必含字段|返回字段|响应字段)\s*[:：]\s*(.+)")
_API_SLASH_FIELDS = re.compile(
    r"^([A-Za-z_]\w*(?:\s*/\s*[A-Za-z_]\w*)+)\s*(?:字段)?\s*(?:一致|正确|存在|完整|相同|匹配)\s*$")
_API_PARAM_RESULT = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(-?\d+)\s*(?:→|->|=>)\s*(.+)$")
_API_RETURN_STRUCT = re.compile(r"返回\s*(?:\{[^}]*\}|[A-Z][A-Za-z0-9_]*\s*(?:结构|响应|对象|列表))")
# "成功返回 true/false"、"转办：返回true" → api_value 断言(响应 JSON 里能查到该布尔值)。
_API_RETURN_BOOL = re.compile(r"(?:^|[，,：:])\s*(?:成功)?返回\s*(true|false)\b", re.I)
_API_PLACEHOLDER = re.compile(r"\{([A-Za-z_][A-Za-z0-9_]*)\}")


def _split_top_level(text: str) -> list[str]:
    """按顶层逗号切分,尊重引号与 []{}() 嵌套(参数/边界值行共用)。"""
    parts: list[str] = []
    depth = 0
    quote = ""
    current: list[str] = []
    for char in str(text or ""):
        if quote:
            current.append(char)
            if char == quote:
                quote = ""
            continue
        if char in {"'", '"'}:
            quote = char
            current.append(char)
        elif char in "[{(":
            depth += 1
            current.append(char)
        elif char in "]})":
            depth = max(0, depth - 1)
            current.append(char)
        elif char in ",，" and depth == 0:
            parts.append("".join(current).strip())
            current = []
        else:
            current.append(char)
    tail = "".join(current).strip()
    if tail:
        parts.append(tail)
    return [part for part in parts if part]


def _parse_literal(token: str) -> Any:
    text = str(token or "").strip()
    if len(text) >= 2 and text[0] == text[-1] and text[0] in {"'", '"'}:
        return text[1:-1]
    if text.startswith("[") and text.endswith("]"):
        inner = text[1:-1].strip()
        return [_parse_literal(item) for item in _split_top_level(inner)] if inner else []
    lowered = text.lower()
    if lowered == "true":
        return True
    if lowered == "false":
        return False
    if re.fullmatch(r"-?\d+", text):
        return int(text)
    if re.fullmatch(r"-?\d+\.\d+", text):
        return float(text)
    return text


def _parse_params(text: str) -> dict[str, Any]:
    params: dict[str, Any] = {}
    for token in _split_top_level(text):
        match = re.match(r"^([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.+)$", token)
        if match:
            params[match.group(1)] = _parse_literal(match.group(2))
    return params


# ── 请求体(body: 行)解析(W2):未加引号的标识符是 ${占位符},加引号才是字面量 ──
_API_BODY_PLACEHOLDER = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")
# 执行期注入的运行时占位符:编译期原样保留,不当作夹具去查(否则误报数据缺失)。
_API_RUNTIME_PLACEHOLDERS = {"marker"}
_BARE_IDENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


def _split_key_value(text: str) -> tuple[str, str] | None:
    """在顶层第一个冒号处切 ``key: value``(尊重引号与 []{}() 嵌套)。"""
    depth = 0
    quote = ""
    for index, char in enumerate(text):
        if quote:
            if char == quote:
                quote = ""
            continue
        if char in {"'", '"'}:
            quote = char
        elif char in "[{(":
            depth += 1
        elif char in "]})":
            depth = max(0, depth - 1)
        elif char in ":：" and depth == 0:
            return text[:index], text[index + 1:]
    return None


def _parse_body_object(inner: str) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for token in _split_top_level(inner):
        pair = _split_key_value(token)
        if pair is None:
            key = token.strip().strip("'\"")
            if key:
                result[key] = _parse_body_value(key)
            continue
        raw_key, raw_value = pair
        key = raw_key.strip().strip("'\"")
        if key:
            result[key] = _parse_body_value(raw_value)
    return result


def _parse_body_value(token: str) -> Any:
    """宽松字面量:引号内是字面量(保留 ${marker}),裸标识符是 ${占位符}。"""
    text = str(token or "").strip()
    if not text:
        return None
    if len(text) >= 2 and text[0] == text[-1] and text[0] in {"'", '"'}:
        return text[1:-1]
    if text.startswith("[") and text.endswith("]"):
        inner = text[1:-1].strip()
        return [_parse_body_value(item) for item in _split_top_level(inner)] if inner else []
    if text.startswith("{") and text.endswith("}"):
        return _parse_body_object(text[1:-1])
    lowered = text.lower()
    if lowered in {"true", "false"}:
        return lowered == "true"
    if lowered == "null":
        return None
    if re.fullmatch(r"-?\d+", text):
        return int(text)
    if re.fullmatch(r"-?\d+\.\d+", text):
        return float(text)
    if _BARE_IDENT.fullmatch(text):
        return "${" + text + "}"
    return text


def _parse_body_text(text: str) -> Any:
    """解析 ``body:`` 行内容(标准 JSON 或宽松对象文本);空 → None。"""
    stripped = str(text or "").strip()
    if not stripped:
        return None
    parsed: Any = None
    try:
        parsed = json.loads(stripped)
    except (TypeError, ValueError):
        parsed = None  # 不是严格 JSON → 走下面的宽松解析
    if parsed is not None:
        return parsed
    if stripped.startswith("{") and stripped.endswith("}"):
        return _parse_body_object(stripped[1:-1])
    return _parse_body_value(stripped)


def _body_placeholders(node: Any) -> list[str]:
    """收集请求体里出现的 ``${占位符}`` 名字(保序去重)。"""
    found: list[str] = []
    if isinstance(node, dict):
        values: list[Any] = list(node.values())
    elif isinstance(node, list):
        values = list(node)
    elif isinstance(node, str):
        values = []
        for name in _API_BODY_PLACEHOLDER.findall(node):
            if name not in found:
                found.append(name)
        return found
    else:
        return found
    for value in values:
        for name in _body_placeholders(value):
            if name not in found:
                found.append(name)
    return found


def _resolve_api_body(profile: PageProfile, body: Any, source: str,
                      requirements: list[DataRequirement]) -> Any:
    """把请求体里的 ${占位符} 换成 profile 夹具值;缺夹具 → 记数据需求缺失,不编造。"""
    names = [name for name in _body_placeholders(body)
             if name not in _API_RUNTIME_PLACEHOLDERS]
    if not names:
        return body
    placeholders = profile.api_placeholders()
    values: dict[str, str] = {}
    for name in names:
        fixture_key = placeholders.get(name, name)
        fixture = profile.fixture(fixture_key)
        refs = [str(item) for item in fixture.get("refs") or [] if item]
        value = str(fixture.get("value") or "") or (refs[0] if refs else "")
        available = fixture.get("present") is True and bool(value)
        reason = str(fixture.get("blocked_reason") or "")
        if not available and not reason:
            reason = f"profile 夹具 {fixture_key} 未提供可用取值"
        requirements.append(DataRequirement(
            key=fixture_key,
            description=str(fixture.get("description") or f"接口请求体占位符 {name} 的取值数据"),
            status="available" if available else "missing", refs=refs,
            reason="" if available else reason))
        if available:
            values[name] = value

    def walk(node: Any) -> Any:
        if isinstance(node, dict):
            return {key: walk(value) for key, value in node.items()}
        if isinstance(node, list):
            return [walk(item) for item in node]
        if isinstance(node, str):
            return _API_BODY_PLACEHOLDER.sub(
                lambda match: values.get(match.group(1), match.group(0)), node)
        return node

    return walk(body)


def _expected_blocks(expected_lines: list[str], key: str, literal: Any) -> bool:
    """该参数值在预期里被显式描述为被拦截/报错 → 属于负向边界,不发请求。"""
    pattern = re.compile(r"^" + re.escape(str(key)) + r"\s*=\s*"
                         + re.escape(str(literal)) + r"\s*(?:→|->|=>)\s*(.+)$")
    for line in expected_lines:
        match = pattern.match(line.strip())
        if match and _API_BLOCK_WORD.search(match.group(1)):
            return True
    return False


def _resolve_api_path(profile: PageProfile, path: str, source: str,
                      requirements: list[DataRequirement],
                      issues: list[Issue],
                      fixture_refs: list[str] | None = None) -> str:
    """把 {placeholder} 换成 profile 夹具值;夹具缺失 → 记数据需求缺失,不编造 id。

    用到夹具的路径占位符记入 ``fixture_refs``:写调用打在这些记录上时,契约必须
    声明还原方式(restore),否则编译期拒绝执行。
    """
    keys = _API_PLACEHOLDER.findall(path or "")
    if not keys:
        return path
    placeholders = profile.api_placeholders()
    values: dict[str, str] = {}
    for key in keys:
        fixture_key = placeholders.get(key, key)
        fixture = profile.fixture(fixture_key)
        refs = [str(item) for item in fixture.get("refs") or [] if item]
        value = str(fixture.get("value") or "") or (refs[0] if refs else "")
        available = fixture.get("present") is True and bool(value)
        reason = str(fixture.get("blocked_reason") or "")
        if not available and not reason:
            reason = f"profile 夹具 {fixture_key} 未提供可用取值"
        requirements.append(DataRequirement(
            key=fixture_key,
            description=str(fixture.get("description") or f"接口路径占位符 {key} 的取值数据"),
            status="available" if available else "missing", refs=refs,
            reason="" if available else reason))
        if not available:
            return ""
        values[key] = value
        if fixture_refs is not None and fixture_key not in fixture_refs:
            fixture_refs.append(fixture_key)
    try:
        return path.format(**values)
    except (KeyError, IndexError, ValueError):
        issues.append(Issue("API_ENDPOINT_UNRESOLVED", f"接口路径占位符无法解析:{path}", source))
        return ""


def _api_calls_from_steps(profile: PageProfile, steps_text: str,
                          expected_text: str) -> tuple[list[dict[str, Any]], list[DataRequirement], list[Issue]]:
    """把接口层步骤编译成 api_calls:方法+路径(+参数变体/边界值/请求体)。"""
    calls: list[dict[str, Any]] = []
    requirements: list[DataRequirement] = []
    issues: list[Issue] = []
    expected_lines = _lines(expected_text)
    base_index = -1
    base_extended = False
    for line in _lines(steps_text):
        http = HTTP_RE.search(line)
        if http:
            calls.append({"method": http.group(1).upper(), "path": clean_api_path(http.group(2)),
                          "params": {}, "source": line})
            base_index = len(calls) - 1
            base_extended = False
            continue
        if base_index < 0:
            continue
        body_line = _API_BODY_LINE.match(line)
        if body_line:
            body = _parse_body_text(line[body_line.end():])
            if body is not None:
                calls[base_index]["body"] = body
            continue
        base = calls[base_index]
        variants: list[tuple[dict[str, Any], str]] | None = None
        param_line = _API_PARAM_LINE.match(line)
        boundary_line = _API_BOUNDARY_LINE.match(line)
        if param_line:
            raw = param_line.group(1).strip()
            variants = [(_parse_params(raw), line)] if "=" in raw else [({}, line)]
        elif boundary_line:
            key = boundary_line.group(1)
            variants = []
            for token in _split_top_level(boundary_line.group(2)):
                literal = _parse_literal(token)
                if _expected_blocks(expected_lines, key, literal):
                    continue
                variants.append(({key: literal}, line))
        if variants is None:
            continue
        built = [dict(base, params=dict(params), source=source) for params, source in variants]
        if not base_extended:
            if built:
                calls[base_index:base_index + 1] = built
            else:
                calls.pop(base_index)
                base_index = -1
            base_extended = True
        else:
            calls.extend(built)
    resolved: list[dict[str, Any]] = []
    seen: set[str] = set()
    for call in calls:
        source = str(call.get("source") or "")
        refs: list[str] = []
        path = _resolve_api_path(profile, str(call.get("path") or ""), source,
                                 requirements, issues, fixture_refs=refs)
        if not path:
            continue
        item = {"method": call["method"], "path": path,
                "params": dict(call.get("params") or {}), "source": source}
        if call.get("body") is not None:
            item["body"] = _resolve_api_body(profile, call.get("body"), source, requirements)
        if refs and not is_readonly_api(call["method"], path):
            # 只读调用的形状保持 R1.3 原样;写调用记下打到了哪些夹具记录。
            item["fixture_refs"] = refs
        key = json.dumps([item["method"], item["path"], item["params"], item.get("body")],
                         sort_keys=True, default=str)
        if key in seen:
            continue
        seen.add(key)
        resolved.append(item)
    return resolved, requirements, issues


def _api_field_oracle(method: str, path: str, field: str, source: str) -> dict[str, Any]:
    # exec 里绝不放 "path" 键:api_field 的 path 是 JSON 字段路径(validate_v2 校验)。
    return {
        "id": "", "subject": f"响应字段 {field}", "operator": "exists", "expected": "*",
        "proof": "api", "strength": "L2", "kind": "api_field", "source": source,
        "exec": {"kind": "api_field", "method": method.upper(), "path_template": path,
                 "field_path": field, "present_only": True, "value": "*", "expected": "*",
                 "source": source, "fields": []},
    }


def _api_status_oracle(method: str, path: str, *, expected: int, source: str,
                       request_match: dict[str, Any] | None = None, match_all: bool = False,
                       subject: str = "") -> dict[str, Any]:
    exec_shape: dict[str, Any] = {"kind": "api_status", "method": method.upper(),
                                  "path_template": path, "value": expected, "expected": expected,
                                  "source": source, "fields": []}
    if request_match:
        exec_shape["request_match"] = dict(request_match)
    if match_all:
        exec_shape["match"] = "all"
    return {"id": "", "subject": subject or f"{method.upper()} {path}", "operator": "equals",
            "expected": expected, "proof": "api", "strength": "L1", "kind": "api_status",
            "source": source, "exec": exec_shape}


def _api_request_oracle(method: str, path: str, source: str, *, match_all: bool = True) -> dict[str, Any]:
    exec_shape: dict[str, Any] = {"kind": "api_request", "method": method.upper(),
                                  "path_template": path, "expect_success": True,
                                  "value": True, "expected": True, "source": source, "fields": []}
    if match_all:
        exec_shape["match"] = "all"
    return {"id": "", "subject": f"{method.upper()} {path}", "operator": "equals",
            "expected": True, "proof": "api", "strength": "L1", "kind": "api_request",
            "source": source, "exec": exec_shape}


def _api_value_oracle(method: str, path: str, *, value: Any, source: str) -> dict[str, Any]:
    # api_value 的 exec 不能放 "path" 键(会与字段路径校验冲突);用 path_template。
    return {
        "id": "", "subject": f"{method.upper()} {path} 返回 {value}", "operator": "equals",
        "expected": value, "proof": "api", "strength": "L1", "kind": "api_value",
        "source": source,
        "exec": {"kind": "api_value", "method": method.upper(), "path_template": path,
                 "value": value, "expected": value, "source": source, "fields": []},
    }


def _api_line_oracles(line: str, calls: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[Issue], bool]:
    """接口层预期行 → api 断言(api_request/api_status/api_field);返回 (oracles, issues, partial)。"""
    if not calls:
        return [], [], False
    method = str(calls[0].get("method") or "").upper()
    path = str(calls[0].get("path") or "")
    found: list[dict[str, Any]] = []
    partial = False
    http = HTTP_RE.search(line)
    if http:
        found.append(_api_oracle(http.group(1), clean_api_path(http.group(2)), line))
    if not found:
        field_list = _API_FIELD_LIST.search(line)
        if field_list:
            for token in re.split(r"[、,，/\s]+", field_list.group(1)):
                field = token.strip()
                if (field and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_.]*", field)
                        and field not in {o["exec"]["field_path"] for o in found}):
                    found.append(_api_field_oracle(method, path, field, line))
    if not found:
        slash = _API_SLASH_FIELDS.match(line.strip())
        if slash:
            for field in [item.strip() for item in slash.group(1).split("/") if item.strip()]:
                found.append(_api_field_oracle(method, path, field, line))
            # 只证明了字段存在,等值/正确性语义未覆盖 → 记部分覆盖。
            partial = bool(re.search(r"一致|正确|相同|匹配", line))
    if not found:
        result = _API_PARAM_RESULT.match(line.strip())
        if result:
            key, raw_value, rhs = result.group(1), result.group(2), result.group(3)
            if _API_SUCCESS_WORD.search(rhs) and not _API_BLOCK_WORD.search(rhs):
                matched_calls = [call for call in calls
                                 if str((call.get("params") or {}).get(key)) == raw_value]
                if matched_calls:
                    found.append(_api_status_oracle(
                        method, path, expected=200, source=line,
                        request_match={key: int(raw_value)}, match_all=True,
                        subject=f"{key}={raw_value} → HTTP 200"))
    if not found:
        if _API_RETURN_STRUCT.search(line):
            found.append(_api_request_oracle(method, path, line))
    if not found:
        returned = _API_RETURN_BOOL.search(line)
        if returned:
            found.append(_api_value_oracle(method, path,
                                           value=returned.group(1).lower() == "true",
                                           source=line))
    if not found:
        return [], [], False
    issues = [Issue("INTERFACE_LEVEL", "该预期属于接口层,已路由到 API 断言", line)]
    if partial:
        issues.append(Issue("PARTIAL_LINE_COVERAGE", "该行仅部分可判读,剩余语义未覆盖", line))
    return found, issues, partial


_REMAINDER_PUNCT = re.compile(r"[\s，,。；;：:、]+")


def _pattern_oracles(profile: PageProfile, line: str) -> tuple[list[dict[str, Any]], list[Issue], bool]:
    """把通用 UI 状态句式(页签选中/行数下限/输入框为空/地址包含/空态/弹框开合)
    编译成可判 oracle;返回 (oracles, issues, partial)。

    页签选中态只认页模型登记过的页签,否则不猜;行内除匹配片段外还挂着别的内容
    (如"弹框已打开并显示 选择数据")时记部分覆盖交人工,不静默吞掉。
    """
    drafts = ui_state_oracles(line)
    if not drafts:
        return [], [], False
    oracles: list[dict[str, Any]] = []
    sources: list[str] = []
    for draft in drafts:
        kind = str(draft.get("kind") or "")
        value = draft.get("value")
        source = str(draft.get("source") or "")
        if kind == "tab_selected":
            if str(value) not in profile.tab_labels():
                continue
            oracle = _oracle("tab_selected", value=str(value), expected=True,
                             operator="equals", source=line, subject=f"页签 {value}")
        elif kind == "grid_row_count":
            oracle = _oracle("grid_row_count", value=int(value), expected=True,
                             operator="gte", source=line, subject=f"表格行数≥{value}")
        elif kind == "field_value_equals":
            oracle = _oracle("field_value_equals", value=str(value), expected="",
                             operator="equals", source=line, subject=str(value), strength="L2")
        elif kind == "url_contains":
            oracle = _oracle("url_contains", value=profile.normalize_path(str(value)),
                             expected=True, operator="equals", source=line,
                             subject="当前 URL", strength="L2")
        elif kind == "dialog_open":
            oracle = _oracle("dialog_open", value="dialog",
                             expected=bool(draft.get("expected", True)),
                             operator="equals", source=line, subject="弹框")
        elif kind == "visibility":
            oracle = _oracle("visibility", value=str(value),
                             expected=bool(draft.get("expected", True)),
                             operator="equals", source=line, subject=str(value))
        else:
            continue
        oracles.append(oracle)
        if source:
            sources.append(source)
    if not oracles:
        return [], [], False
    remainder = line
    for source in sources:
        remainder = remainder.replace(source, "", 1)
    # "弹框已打开并显示 X":弹框开合已覆盖;后面挂的展示短语 X 若已在页模型/词表
    # 登记,补严格 visibility 关闭这一行;X 未登记时仍留部分覆盖交人工(不猜)。
    if remainder and any(o.get("kind") == "dialog_open" for o in oracles):
        show = re.search(r"(?:并且|并同时|同时|并|且)?\s*(?:显示|展示|出现|可见|包含)\s*[:：]?\s*(.+)$",
                         remainder)
        if show:
            tokens = [t.strip() for t in re.split(r"\s*[、,，/]\s*", show.group(1)) if t.strip()]
            known = profile.known_texts() | profile.controls("") | profile.row_actions()
            leftover = _REMAINDER_PUNCT.sub("", remainder[:show.start()])
            leftover = re.sub(r"^(?:并且|并同时|同时|并|且|然后|随后|之后|后|再)+$", "", leftover)
            if tokens and not leftover and all(t in known for t in tokens):
                for token in dict.fromkeys(tokens):
                    if any(o.get("kind") == "visibility" and o.get("expected") is True
                           and (o.get("exec") or {}).get("value") == token for o in oracles):
                        continue
                    oracles.append(_oracle("visibility", value=token, expected=True,
                                           operator="equals", source=line, subject=token))
                remainder = ""
    partial = bool(_REMAINDER_PUNCT.sub("", remainder))
    issues: list[Issue] = []
    if partial:
        issues.append(Issue("PARTIAL_LINE_COVERAGE", "该行仅部分可判读,剩余语义未覆盖", line))
    return oracles, issues, partial


def _compile_oracles(profile: PageProfile, expected_text: str, url: str, *,
                     api_ctx: dict[str, Any] | None = None) -> tuple[list[dict[str, Any]], list[Issue], list[str], list[dict[str, Any]]]:
    oracles: list[dict[str, Any]] = []
    issues: list[Issue] = []
    unmapped: list[str] = []
    # 条件分支(步骤未触发)的状态等值只登记到 conditional_oracles(不参与判绿/不执行),
    # 供人审或后续补分支步骤时参考;绝不能混进 oracles 造成误报。
    conditional_oracles: list[dict[str, Any]] = []
    columns = [str(item) for item in profile.data.get("columns") or []]
    # 条件分支(未由步骤触发)、状态断言(需要读激活态而非"文本存在")不猜断言:
    # 宁可记为未覆盖,也不把"页面上恰好有这行字"冒充成业务行为已验证。
    conditional = re.compile(r"^(?:正常|若|当|如果|仅|已驳回|已撤回|部分|全量|没有历史|无历史|匹配不到|"
                             r"未锁定|锁定后|解锁后|审批通过后|BPM|模拟|重复|第一次|第二次|首次|再次|"
                             r"另一单|无效参数|超过\s*200|超长|DEMAND|MANUAL)")
    state_words = re.compile(r"恢复为|激活|选中|默认|保留|对应刷新|连续|一致|相同|生效|过滤|被过滤|不生效|正确")
    presence_words = re.compile(r"展示|显示|出现|可见|包含|可见列")
    for line in _lines(expected_text):
        line_oracles: list[dict[str, Any]] = []
        if conditional.match(line):
            unmapped.append(line)
            issues.append(Issue("CONDITIONAL_BRANCH", "条件分支未由步骤触发,不生成断言", line))
            branch_status = re.search(r"状态(?:变为|更新为|切换为)\s*([A-Z_]{4,})", line)
            if branch_status:
                code = branch_status.group(1)
                text = profile.status_text().get(code, code)
                conditional_oracles.append({
                    "line": line, "kind": "field_value_equals", "subject": "状态",
                    "operator": "equals", "expected": text, "code": code,
                    "reason": "条件分支未由步骤触发,仅登记受限断言供人审/补步骤",
                })
                issues.append(Issue("RESTRICTED_ORACLE",
                                    "条件分支仅登记受限断言(不参与判绿),分支语义未覆盖", line))
            continue
        # "xxx 是否正常"是疑问句,不是可观察的期望值;曾把它当提示文案生成 contains
        # 断言,必然误报。整行转未覆盖,交人工补成具体断言。
        if re.search(r"是否(?:正常|正确|一致|符合|成功|完整|可用|有效)", line):
            unmapped.append(line)
            issues.append(Issue("UNMAPPED_EXPECTATION", "疑问句预期没有可观察的期望值", line))
            continue
        if api_ctx is not None:
            # 只读接口用例:预期只走 API 断言编译,不混入 UI 断言(页面根本没打开)。
            api_oracles, api_issues, api_partial = _api_line_oracles(line, api_ctx["calls"])
            if api_oracles:
                oracles.extend(api_oracles)
                issues.extend(api_issues)
                if api_partial:
                    unmapped.append(line)
            else:
                unmapped.append(line)
                issues.append(Issue("UNMAPPED_EXPECTATION", "预期无法转成可机判断言", line))
            continue
        http = HTTP_RE.search(line)
        if http:
            line_oracles.append(_api_oracle(http.group(1), http.group(2), line))
            issues.append(Issue("INTERFACE_LEVEL", "该预期属于接口层,已路由到 API 断言", line))
        url_match = re.search(r"(?:跳转到|地址为|URL\s*[:：]?)\s*[「“]?(/[^\s，。；”]+)", line)
        if url_match:
            line_oracles.append(_oracle("url_contains",
                                        value=profile.normalize_path(url_match.group(1).rstrip("）」")),
                                        expected=True, operator="equals", source=line,
                                        subject="当前 URL", strength="L2"))
        status_match = re.search(r"状态(?:变为|更新为|切换为|为)\s*([A-Z_]{4,})", line)
        if status_match:
            code = status_match.group(1)
            text = profile.status_text().get(code, code)
            line_oracles.append(_oracle("field_value_equals", value="状态", expected=text,
                                        operator="equals", source=line, subject="状态", strength="L2"))
        total_match = re.search(r"共\s*(\d+)\s*条|total\s*=\s*0", line)
        if total_match:
            if total_match.group(1) is not None:
                # "共 N 条"是分页总数,断言数字而不是整段文案。真实回归:用例写
                # 148 条、页面 149 条,visibility 只能给出 {'共 148 条': False};
                # list_total 直接给 expected/actual,并区分"计数漂移"与"量测不到"。
                line_oracles.append(_oracle("list_total", value=total_match.group(1),
                                            expected=int(total_match.group(1)),
                                            operator="equals", source=line, subject="分页总数"))
            else:
                line_oracles.append(_oracle("visibility", value="共 0 条", expected=True,
                                            operator="equals", source=line, subject="分页总数"))
        page_match = re.search(r"第\s*(\d+)\s*页", line)
        if re.search(r"分页|翻页|页码", line) and page_match:
            line_oracles.append(_oracle("pagination_page", value=page_match.group(1), expected=True,
                                        operator="equals", source=line, subject="当前页码"))
        size_match = re.search(r"每页\s*(\d+)\s*条", line)
        if size_match:
            line_oracles.append(_oracle("page_size", value=size_match.group(1), expected=True,
                                        operator="equals", source=line, subject="每页条数"))
        if re.search(r"勾选状态(?:清空|重置|为空)|无勾选", line):
            line_oracles.append(_oracle("selected_row_count", value=0, expected=True,
                                        operator="equals", source=line, subject="已勾选行数"))
        if re.search(r"只读|readonly|不可编辑", line) and not ABSENCE.search(line):
            line_oracles.append(_oracle("readonly", value="page", expected=True,
                                        operator="equals", source=line, subject="页面只读", strength="L2"))
        # 按钮状态:区分"不显示/隐藏"(应为不可见)与"不可用/置灰/禁用"(仍在但不可用)。
        # 行内操作(查看/编辑/删除/复制…)在其他行仍存在,全页级状态断言无法证明
        # "该行按钮消失/置灰",只能转人工或补行级定位。
        absent_labels: list[str] = []
        row_blocked: list[str] = []
        if ABSENCE.search(line):
            controls_all = profile.controls("")
            quoted = [label for label in _q(line)
                      if label in controls_all or label in profile.row_actions()]
            fallback = re.findall(r"(提交|保存|添加行|批量删除|模板导入|删除|编辑)按钮", line)
            if re.search(r"不显示|不可见|不出现|不展示|隐藏", line):
                for label in dict.fromkeys([*quoted, *fallback]):
                    if label in profile.row_actions():
                        row_blocked.append(label)
                        issues.append(Issue(
                            "NEEDS_ACTIVE_STATE_ORACLE",
                            f"『{label}』是行内操作,其他行仍可见;全页可见性无法证明该行按钮消失", line))
                        continue
                    absent_labels.append(label)
                    line_oracles.append(_oracle("visibility", value=label, expected=False,
                                                operator="equals", source=line, subject=label))
            if re.search(r"不可用|不可点击|置灰|禁用", line):
                for label in dict.fromkeys([*quoted, *fallback]):
                    if label in profile.row_actions():
                        row_blocked.append(label)
                        issues.append(Issue(
                            "NEEDS_ACTIVE_STATE_ORACLE",
                            f"『{label}』是行内操作,多行同名按钮无法唯一判定 enabled=false", line))
                        continue
                    absent_labels.append(label)
                    line_oracles.append(_oracle("enabled", value=label, expected=False,
                                                operator="equals", source=line, subject=f"按钮 {label}"))
            # "不会显示#N/A或ERROR" 这类不带引号的否定预期:按 或/、/斜杠 切出字面
            # token,逐个断言为不可见(exact 文本匹配);按钮/引号文案仍走上面的分支。
            plain = re.search(r"(?:不会|不)(?:显示|出现|展示)([^，。；\n]+)", line)
            if plain and not _q(plain.group(1)):
                chunk = re.sub(r"[（(].*?[）)]", "", plain.group(1)).strip()
                for token in re.split(r"或|、|,|，", chunk):
                    token = token.strip().strip("。；;")
                    if not token or len(token) > 20 or re.search(r"[\s「」“”\"']", token):
                        continue
                    if token.endswith(("按钮", "控件", "输入框", "选择器")) or token in {"任何", "内容"}:
                        continue
                    if any(o.get("kind") == "visibility" and o.get("expected") is False
                           and (o.get("exec") or {}).get("value") == token
                           for o in [*oracles, *line_oracles]):
                        continue
                    line_oracles.append(_oracle("visibility", value=token, expected=False,
                                                operator="equals", source=line, subject=token))
        enabled_match = re.search(r"「([^」]{1,20})」按钮(可切换|可用|可点击)", line)
        if enabled_match:
            line_oracles.append(_oracle("enabled", value=enabled_match.group(1), expected=True,
                                        operator="equals", source=line,
                                        subject=f"按钮 {enabled_match.group(1)}"))
        column_hit = [c for c in columns if c in line]
        if re.search(r"(?:展示|显示|包含)", line) and len(column_hit) >= 3:
            line_oracles.append(_oracle("visible_fields", value=", ".join(column_hit),
                                        expected=True, operator="equals", source=line,
                                        subject="表格列", fields=column_hit))
        prompt = re.search(r"(?:提示|报错|弹出)\s*[「“\"]([^」”\"]{1,60})[」”\"]", line)
        if prompt:
            # 提示文案按"整段文本节点相等"判定(ui_exec.validation_message),算子记 equals
            # 才进 STRICT_OPERATORS:可门禁、可判绿,同时不把子串恰好出现当成通过。
            line_oracles.append(_oracle("validation_message", value=prompt.group(1), expected=True,
                                        operator="equals", source=line,
                                        subject=prompt.group(1), strength="L1"))
        # 通用 UI 状态句式(共享 ui_state_patterns;与自然语言入参解析器同一套规则):
        # 页签选中态 / 表格行数下限 / 输入框为空 / 地址包含 / 空态文案 / 弹框开合。
        pattern_covered = False
        if not line_oracles:
            pattern_oracles, pattern_issues, pattern_partial = _pattern_oracles(profile, line)
            if pattern_oracles:
                line_oracles.extend(pattern_oracles)
                issues.extend(pattern_issues)
                pattern_covered = True
                if pattern_partial:
                    unmapped.append(line)
        # 无引号的"页面显示 A、B"存在性列表:token 命中页模型登记(列名/控件/文案)才做
        # equals 可见性断言;混入未登记 token 时只对已知部分做受限断言,整行仍进 open_questions。
        if not line_oracles:
            presence = PRESENCE_LIST.search(line)
            if presence:
                tokens = [t.strip() for t in re.split(r"\s*[、,，]\s*", presence.group(1))
                          if t.strip()]
                known = (profile.controls("") | profile.row_actions()
                         | profile.known_texts() | set(columns))
                unknown = [t for t in tokens if t not in known]
                emitted = 0
                for token in dict.fromkeys(tokens):
                    if token not in known:
                        continue
                    if any(o.get("kind") == "visibility" and o.get("expected") is True
                           and (o.get("exec") or {}).get("value") == token
                           for o in [*oracles, *line_oracles]):
                        continue
                    line_oracles.append(_oracle("visibility", value=token, expected=True,
                                                operator="equals", source=line, subject=token,
                                                restricted=bool(unknown)))
                    emitted += 1
                if unknown and emitted:
                    issues.append(Issue("RESTRICTED_ORACLE",
                                        "存在性列表仅对已登记 token 做受限断言,未登记:"
                                        + "、".join(unknown), line))
                    unmapped.append(line)
        # 引号文本的"存在性"断言仅用于"展示/提供/出现"这类存在语义;
        # "恢复为/变为/激活"等状态语义没有对应 oracle,记为未覆盖而不是假绿。
        quote = _q(line)
        # "不显示/不可用"里也含"显示"二字,做存在性判断前先剥掉否定短语,
        # 否则刚被拒绝的行级断言又会从另一条路生成一条假断言。
        positive = re.sub(r"不显示|不可见|不出现|不展示|隐藏|不可用|不可点击|置灰|禁用", "", line)
        # "<前置状态>显示：动作A/动作B/动作C": 列出的全是 profile 登记的控件/
        # 行内操作 → 只做存在性受限断言;行级状态语义无法证明,原行仍进 open_questions。
        action_list = re.search(
            r"^(.{1,24}?)(?:显示|展示)[:：]\s*([^\s，。；:：]+(?:\s*/\s*[^\s，。；:：]+)+)\s*$", line)
        if action_list and not quote:
            tokens = [t.strip() for t in re.split(r"/", action_list.group(2)) if t.strip()]
            known = profile.controls("") | profile.row_actions() | profile.known_texts()
            if tokens and all(t in known for t in tokens):
                for token in dict.fromkeys(tokens):
                    if any(o.get("kind") == "visibility" and o.get("expected") is True
                           and (o.get("exec") or {}).get("value") == token
                           for o in [*oracles, *line_oracles]):
                        continue
                    line_oracles.append(_oracle("visibility", value=token, expected=True,
                                                operator="equals", source=line, subject=token,
                                                restricted=True))
                issues.append(Issue("RESTRICTED_ORACLE",
                                    "操作列表仅做控件存在性受限断言,行级状态语义未覆盖", line))
                unmapped.append(line)
        if quote and presence_words.search(positive) and not state_words.search(positive):
            for text in quote:
                if text in absent_labels or text in row_blocked or text in columns:
                    continue
                if re.fullmatch(r"[A-Z]{2,}\d{6,}", text) or len(text) >= 2:
                    line_oracles.append(_oracle("visibility", value=text, expected=True,
                                                operator="equals", source=line, subject=text))
        elif (quote and state_words.search(line) and not presence_words.search(line)
              and not pattern_covered):
            issues.append(Issue("NEEDS_ACTIVE_STATE_ORACLE",
                                "状态/激活态断言缺少可量测信号(oracle 词表无 active_tab 等)", line))
            issues.append(Issue("UNMAPPED_EXPECTATION", "预期无法转成可机判断言", line))
        formula = re.search(r"([一-龥A-Za-z]{2,12})\s*=\s*([^，。；]+)", line)
        if re.search(r"公式|计算", line) and formula and len(line_oracles) == 0:
            issues.append(Issue("FORMULA_NEEDS_BINDING", "公式类预期需绑定目标列与操作数", line))
        if API_LAYER.search(line) and not line_oracles:
            issues.append(Issue("INTERFACE_LEVEL", "该预期属于接口/代码层,UI 上不可观察", line))
            issues.append(Issue("ROUTED_API", "已路由到接口测试(需要接口层执行器)", line))
        if line_oracles:
            oracles.extend(line_oracles)
            if (state_words.search(line) and not presence_words.search(line)
                    and not pattern_covered):
                issues.append(Issue("PARTIAL_LINE_COVERAGE", "该行仅部分可判读,剩余语义未覆盖", line))
        else:
            unmapped.append(line)
            if not any(i.line == line and i.code == "UNMAPPED_EXPECTATION" for i in issues):
                issues.append(Issue("UNMAPPED_EXPECTATION", "预期无法转成可机判断言", line))
    # 同一用例里"需求触发的列集合 / 手工测算的列集合"是互斥页签的断言;
    # 单次执行只落在最后一页,全部断言必然有一组误报。不猜整组,改为保留各视图
    # 列集合的交集作受限断言,其余列与视图绑定语义留在 open_questions 交人审。
    view_sets = [o for o in oracles if str(o.get("kind")) == "visible_fields"]
    if len(view_sets) > 1 and len({tuple(o.get("exec", {}).get("fields") or []) for o in view_sets}) > 1:
        field_sets = [list(o.get("exec", {}).get("fields") or []) for o in view_sets]
        common = [field for field in field_sets[0]
                  if all(field in fields for fields in field_sets[1:])]
        for oracle in view_sets:
            if oracle in oracles:
                oracles.remove(oracle)
            unmapped.append(str(oracle.get("source") or ""))
            issues.append(Issue("MULTI_VIEW_ORACLE",
                                "同一用例断言了互斥视图的列集合,单次执行只能覆盖一个视图",
                                str(oracle.get("source") or "")))
        if common:
            restricted_oracle = _oracle("visible_fields", value=", ".join(common),
                                        expected=True, operator="equals",
                                        source="多视图公共列: " + ", ".join(common),
                                        subject="表格公共列", fields=common, restricted=True)
            oracles.append(restricted_oracle)
            issues.append(Issue("RESTRICTED_ORACLE",
                                f"互斥视图仅保留 {len(common)} 个公共列的受限断言: "
                                + ", ".join(common), restricted_oracle["source"]))
    for index, oracle in enumerate(oracles, 1):
        oracle["id"] = f"A-{index:03d}"
        oracle["exec"]["id"] = oracle["id"]
    return oracles, issues, unmapped, conditional_oracles


def _cleanup_for(profile: PageProfile, module: str, steps_text: str) -> dict[str, Any] | None:
    """按 profile 的 cleanup 契约生成写用例清理声明;无匹配返回 None(不猜表名)。

    契约先按 module_regex 匹配模块,再按可选 steps_regex 收窄动作(如破坏性操作);
    取第一条命中的契约。声明形状即 core.write_cleanup 的校验契约。
    """
    for contract in profile.cleanup_contracts():
        module_regex = str(contract.get("module_regex") or "")
        if module_regex and not re.search(module_regex, module or ""):
            continue
        steps_regex = str(contract.get("steps_regex") or "")
        if steps_regex and not re.search(steps_regex, steps_text or ""):
            continue
        targets = [
            {"table": str(item.get("table") or ""), "column": str(item.get("column") or "")}
            for item in contract.get("targets") or []
            if isinstance(item, dict)
        ]
        cleanup: dict[str, Any] = {
            "allowed_tables": [str(table) for table in contract.get("allowed_tables") or []],
            "targets": targets,
            "marker": str(contract.get("marker") or ""),
        }
        if contract.get("db"):
            cleanup["db"] = str(contract["db"])
        if contract.get("id"):
            cleanup["contract"] = str(contract["id"])
        # 契约可选声明:写请求里注入 marker 的顶层字段名(W2 执行器用)。
        if isinstance(contract.get("marker_field"), str) and contract["marker_field"].strip():
            cleanup["marker_field"] = contract["marker_field"].strip()
        # 契约可选声明:作用于已有夹具记录的写用例如何还原(W3 执行器用)。
        if isinstance(contract.get("restore"), dict) and contract["restore"]:
            cleanup["restore"] = dict(contract["restore"])
        # 契约可选声明:可执行的清理方式(API 清理优先 / DB 直删显式开启)与行数上限。
        if isinstance(contract.get("api"), dict) and contract["api"]:
            cleanup["api"] = dict(contract["api"])
        if contract.get("db_delete") is True:
            cleanup["db_delete"] = True
        if isinstance(contract.get("max_rows"), int) and not isinstance(contract.get("max_rows"), bool) \
                and contract["max_rows"] > 0:
            cleanup["max_rows"] = int(contract["max_rows"])
        # 契约可选声明:残留判定口径(api=按清理接口只读复核为权威,只读库计数仅作旁证;
        # 缺省 db)与"必须按 marker 命中至少一条才允许判通过"。原样透传,合法性由
        # cleanup_contract_errors 收口(非法值/缺 api.query.path → CONTRACT_INVALID)。
        if isinstance(contract.get("residue_via"), str) and contract["residue_via"].strip():
            cleanup["residue_via"] = contract["residue_via"].strip().lower()
        if contract.get("require_marker_hit") is True:
            cleanup["require_marker_hit"] = True
        return cleanup
    return None


def _data_requirements(profile: PageProfile, raw, steps: list[dict[str, Any]]) -> list[DataRequirement]:
    # 数据需求只从"前置条件/步骤"读:预期结果里出现"已完成/需求触发"等词是在描述
    # 断言对象,不代表执行前需要那类数据;混进来会误报 DATA_MISSING。
    text = "\n".join([getattr(raw, "preconditions", "") or "",
                      getattr(raw, "test_data", "") or ""])
    found: dict[str, DataRequirement] = {}
    for pattern, key, description in profile.data_keywords():
        if not pattern.search(text):
            continue
        fixture = profile.fixture(key)
        refs = [str(item) for item in fixture.get("refs") or [] if item]
        found[key] = DataRequirement(
            key=key,
            description=str(fixture.get("description") or description),
            status="available" if fixture.get("present") and refs else "missing",
            refs=refs,
            reason=str(fixture.get("blocked_reason") or ""),
        )
    return list(found.values())


def generate_case(raw, profile: PageProfile, *, source_file: str = "",
                  commit: str = "") -> GeneratedCase:
    module = str(getattr(raw, "module", "") or "")
    route = profile.route_for(module)
    issues: list[Issue] = []
    steps_text = str(getattr(raw, "steps_text", "") or "")
    expected_text = str(getattr(raw, "expected_text", "") or "")
    api_layer = str(route.get("layer") or "") == "api"
    api_calls: list[dict[str, Any]] = []
    if api_layer:
        # 接口层用例没有页面路由:URL 只作为请求 base,步骤即接口调用清单。
        url, requirements = profile.base_url, []
        steps, step_issues = [], []
        api_calls, api_requirements, api_issues = _api_calls_from_steps(
            profile, steps_text, expected_text)
        requirements.extend(api_requirements)
        issues.extend(api_issues)
    else:
        url, requirements, url_issues = _resolve_url(profile, route)
        issues.extend(url_issues)
        steps, step_issues = _compile_steps(profile, route, steps_text, url)
        issues.extend(step_issues)
    # 有 api_calls 就按接口层编译预期(读/写同一套):写用例的 api_calls 只在
    # 通过清理契约/还原守卫后才会进 case,执行器再按写策略决定是否真发。
    api_ctx = {"calls": api_calls} if api_calls else None
    oracles, oracle_issues, unmapped, conditional_oracles = _compile_oracles(
        profile, expected_text, url, api_ctx=api_ctx)
    issues.extend(oracle_issues)

    # "预期按钮不可点击"的拦截类用例:执行器没有 attempt-and-expect-fail 语义,
    # 保留死点击只会得到一个假的 FAILED。移除该点击并转人工复核。
    if re.search(r"不可点击|不支持提交|不显示.{0,4}(?:提交|保存)", expected_text):
        kept: list[dict[str, Any]] = []
        for step in steps:
            if step.get("action") == "click" and str(step.get("target")) in {"提交", "保存"}:
                issues.append(Issue("EXPECTED_BLOCK_UNSUPPORTED",
                                    "预期按钮不可点击,执行器缺少 attempt-and-expect-fail 语义,已移除该死点击",
                                    str(step.get("target"))))
                continue
            kept.append(step)
        steps = kept

    data = _data_requirements(profile, raw, steps)
    # URL 参数驱动的可观察性取决于数据集:分页/筛选结果不足时组件不渲染,
    # 断言会变成 INCONCLUSIVE。页模型用 data_hooks 声明这类依赖,提前标数据缺失。
    for step in steps:
        if step.get("action") != "page":
            continue
        target = str(step.get("target") or "")
        for hook in profile.data_hooks():
            pattern = str(hook.get("pattern") or "")
            key = str(hook.get("fixture") or "")
            if not key or not pattern or not re.search(pattern, target):
                continue
            fixture = profile.fixture(key)
            refs = [str(item) for item in fixture.get("refs") or [] if item]
            data.append(DataRequirement(
                key=key,
                description=str(fixture.get("description") or key),
                status="available" if fixture.get("present") and refs else "missing",
                refs=refs,
                reason=str(fixture.get("blocked_reason") or ""),
            ))
    # 步骤里显式点名的状态码(REJECTED/REVOKED/...)同样需要对应记录:
    # "分别进入 7 种状态"这类用例只在步骤里列状态码,不扫就会误判为可执行。
    status_fixtures = profile.status_fixtures()
    status_tokens = sorted(status_fixtures, key=len, reverse=True)
    if status_tokens:
        token_re = re.compile(r"\b(" + "|".join(re.escape(token) for token in status_tokens) + r")\b")
        step_text = str(getattr(raw, "steps_text", "") or "")
        for code in sorted(set(token_re.findall(step_text))):
            key = status_fixtures.get(code)
            if not key:
                continue
            fixture = profile.fixture(key)
            refs = [str(item) for item in fixture.get("refs") or [] if item]
            data.append(DataRequirement(
                key=key,
                description=str(fixture.get("description") or f"状态为 {code} 的测试记录"),
                status="available" if fixture.get("present") and refs else "missing",
                refs=refs,
                reason=str(fixture.get("blocked_reason") or ""),
            ))
    merged: list[DataRequirement] = []
    for item in [*requirements, *data]:
        if item.key not in {row.key for row in merged}:
            merged.append(item)
    missing_data = [item for item in merged if item.status == "missing"]
    for item in missing_data:
        message = f"缺少测试数据:{item.description}"
        if item.reason:
            message += f"（原因:{item.reason}）"
        issues.append(Issue("DATA_MISSING", message, item.key))

    # 同一问题可能从 URL 解析和关键词扫描各报一次,去重后再进报告。
    deduped_issues: list[Issue] = []
    seen_issues: set[tuple[str, str, str]] = set()
    for issue in issues:
        key = (issue.code, issue.message, issue.line)
        if key in seen_issues:
            continue
        seen_issues.add(key)
        deduped_issues.append(issue)
    issues = deduped_issues

    # 写判定:步骤文字命中写动词,或接口调用里出现非只读方法(以方法为准最可靠)。
    # 破坏性:步骤文字命中删除/废弃类词,或接口调用是 DELETE/删除类路径。
    write = bool(WRITE_TEXT.search(steps_text)) or any(
        not is_readonly_api(call["method"], call["path"]) for call in api_calls)
    destructive = bool(DESTRUCTIVE_TEXT.search(steps_text)) or any(
        is_destructive_api(call["method"], call["path"]) for call in api_calls)
    cleanup = _cleanup_for(profile, module, steps_text) if write else None
    has_api = any(str(o.get("proof")) == "api" for o in oracles)
    has_ui = any(str(o.get("proof")) == "ui" for o in oracles)
    judgeable = [o for o in oracles if str(o.get("proof")) == "ui"
                 and str(o.get("operator")) in {"equals", "not_equals", "matches", "gte", "lte", "in"}]
    step_bad = any(i.code in {"UNMAPPED_STEP", "AMBIGUOUS_STEP", "NEEDS_VALUE",
                              "EXPECTED_BLOCK_UNSUPPORTED"} for i in issues)

    write_calls = [call for call in api_calls if not is_readonly_api(call["method"], call["path"])]
    strict_api = [o for o in oracles if str(o.get("proof")) == "api"
                  and str(o.get("operator")) in STRICT_OPERATORS]
    if api_layer:
        # 接口层:方法/路径可解析 + 数据齐 + 有严格 API 断言才可交给执行器。
        # 写调用额外要求:清理契约齐(缺则由 validate_v2 补 CONTRACT_INVALID),
        # 且作用于已有夹具记录时契约必须声明 restore(否则不执行,不污染共享夹具)。
        if step_bad:
            status = "needs_review"
        elif missing_data:
            status = "blocked_by_data"
        elif not api_calls:
            if _API_WRITE_WORD.search(steps_text):
                issues.append(Issue("API_ENDPOINT_UNRESOLVED",
                                    "步骤含写接口方法(PUT/POST/DELETE/PATCH)但未给出可调用路径",
                                    module))
            else:
                issues.append(Issue("API_ENDPOINT_UNRESOLVED", "接口层用例未给出可调用的 HTTP 方法与路径", module))
            status = "needs_api"
        elif write_calls and not cleanup:
            status = "needs_review"  # 契约缺失由 validate_v2 报 CONTRACT_INVALID
        elif (write_calls and any(call.get("fixture_refs") for call in write_calls)
              and not (cleanup or {}).get("restore")):
            issues.append(Issue(
                "WRITE_RESTORE_REQUIRED",
                "写接口作用于已有夹具记录,清理契约未声明 restore,拒绝执行以免污染共享夹具",
                module))
            status = "needs_review"
        elif not strict_api:
            issues.append(Issue("NO_JUDGEABLE_ORACLE",
                                "没有严格算子断言(equals/not_equals/matches),执行也无法判绿"))
            status = "needs_review"
        else:
            status = "executable"
            if unmapped:
                issues.append(Issue("PARTIAL_COVERAGE",
                                    f"{len(unmapped)} 行预期未覆盖,仅执行已机判的断言"))
    elif route.get("layer") == "api" or (has_api and not has_ui):
        status = "needs_api"
    elif step_bad:
        status = "needs_review"
    elif missing_data:
        status = "blocked_by_data"
    elif not judgeable:
        issues.append(Issue("NO_JUDGEABLE_ORACLE",
                            "没有严格算子断言(equals/not_equals/matches),执行也无法判绿"))
        status = "needs_review"
    else:
        status = "executable"
        if unmapped:
            issues.append(Issue("PARTIAL_COVERAGE",
                                f"{len(unmapped)} 行预期未覆盖,仅执行已机判的断言"))

    case_id = str(getattr(raw, "case_id", "") or getattr(raw, "name", ""))
    case = {
        "schema_version": 2,
        "case_id": case_id,
        "title": str(getattr(raw, "name", "") or case_id),
        "priority": str(getattr(raw, "level", "") or ""),
        "traceability": {"requirements": [], "rules": [], "risks": []},
        "intent": {
            "target_object": module,
            "target_action": next((s["action"] for s in steps if s["action"] != "page"), "verify"),
            "scenario": "write" if write else "read_only",
            "under_test": case_id,
        },
        "preconditions": [{"object": line}
                          for line in _lines(getattr(raw, "preconditions", "") or "")],
        "actors": ["operator"],
        "action": {"capability": "ui_run", "inputs": {"url": url}},
        "steps": steps,
        "oracles": oracles,
        "wait": {},
        "open_questions": unmapped,
        "issues": [asdict(i) for i in issues],
        "risk": "write" if write else "read_only",
        "write_risk": write,
        "destructive_risk": destructive,
        "data_requirements": [asdict(item) for item in merged],
        "generator": {
            "name": "casegen", "version": 1, "page_profile": profile.data.get("site", ""),
            "status": status, "source_row": int(getattr(raw, "row", 0) or 0),
        },
        "provenance": build_provenance(
            "casegen", source_file=source_file,
            source_row=int(getattr(raw, "row", 0) or 0), commit=commit,
            page_profile=str(profile.data.get("site", "")),
        ),
        "source": {
            "module": module,
            "steps": str(getattr(raw, "steps_text", "") or ""),
            "expected": str(getattr(raw, "expected_text", "") or ""),
        },
    }
    # 结构化格式本身必须过合同校验;不过就在 issues 里写明,不允许带病执行。
    if cleanup:
        case["cleanup"] = cleanup
    if conditional_oracles:
        case["conditional_oracles"] = conditional_oracles
    if status == "executable" and api_calls:
        # API 执行清单:仅 executable 的接口层用例携带,执行器按它真实发请求。
        # 写调用能否真发由执行期写策略(allow_write/write_scope/allow_destructive)决定。
        case["api_calls"] = api_calls
    errors = validate_v2(case)
    if errors:
        issues.extend(Issue("CONTRACT_INVALID", err) for err in errors)
        case["issues"] = [asdict(i) for i in issues]
        status = "needs_review"
        case["generator"]["status"] = status

    expected_lines = _lines(str(getattr(raw, "expected_text", "") or ""))
    coverage = {
        "expected_lines": len(expected_lines),
        "mapped_lines": len(expected_lines) - len(unmapped),
        "unmapped_lines": len(unmapped),
        "steps": len(steps),
        "ambiguous_steps": sum(1 for i in issues if i.code in {"UNMAPPED_STEP", "AMBIGUOUS_STEP", "NEEDS_VALUE"}),
        "oracles": len(oracles),
        "judgeable_oracles": sum(1 for o in oracles if str(o.get("operator")) in {"equals", "not_equals", "matches"}),
    }
    return GeneratedCase(case=case, status=status, issues=issues, data=merged, coverage=coverage)


def generate_all(raw_cases: Iterable[Any], profile: PageProfile, *,
                 source_file: str = "", commit: str = "") -> list[GeneratedCase]:
    return [generate_case(raw, profile, source_file=source_file, commit=commit)
            for raw in raw_cases]


def _strict_count(oracles: list[dict[str, Any]]) -> int:
    """严格断言数:UI/API 层且算子属于 STRICT_OPERATORS(能单独判绿)。"""
    return sum(1 for o in oracles
               if str(o.get("proof")) in {"ui", "api"} and str(o.get("operator")) in STRICT_OPERATORS)


def _ui_strict_count(oracles: list[dict[str, Any]]) -> int:
    """UI 层严格断言数(单独口径,便于对比跨层断言加入前后的 UI 覆盖)。"""
    return sum(1 for o in oracles
               if str(o.get("proof")) == "ui" and str(o.get("operator")) in STRICT_OPERATORS)


def report(results: list[GeneratedCase]) -> dict[str, Any]:
    by_status: dict[str, int] = {}
    by_issue: dict[str, int] = {}
    by_data: dict[str, list[str]] = {}
    rows: list[dict[str, Any]] = []
    oracles_total = strict_total = 0
    ui_oracles_total = ui_strict_total = 0
    for item in results:
        by_status[item.status] = by_status.get(item.status, 0) + 1
        for issue in item.issues:
            by_issue[issue.code] = by_issue.get(issue.code, 0) + 1
        for requirement in item.data:
            if requirement.status == "missing":
                by_data.setdefault(requirement.key, []).append(item.case["case_id"])
        oracles = list(item.case.get("oracles") or [])
        strict = _strict_count(oracles)
        ui_oracles = [o for o in oracles if str(o.get("proof")) == "ui"]
        ui_strict = _ui_strict_count(ui_oracles)
        oracles_total += len(oracles)
        strict_total += strict
        ui_oracles_total += len(ui_oracles)
        ui_strict_total += ui_strict
        rows.append({
            "case_id": item.case["case_id"],
            "title": item.case["title"],
            "status": item.status,
            "coverage": item.coverage,
            "oracles": len(oracles),
            "strict_oracles": strict,
            "strict_ratio": round(strict / len(oracles), 4) if oracles else 0.0,
            "ui_oracles": len(ui_oracles),
            "ui_strict_oracles": ui_strict,
            "data_missing": [r.key for r in item.data if r.status == "missing"],
            "issues": [asdict(i) for i in item.issues],
        })
    return {
        "total": len(results),
        "by_status": by_status,
        "by_issue": by_issue,
        "data_blocked": by_data,
        "oracles_total": oracles_total,
        "strict_oracles_total": strict_total,
        "strict_ratio": round(strict_total / oracles_total, 4) if oracles_total else 0.0,
        "ui_oracles_total": ui_oracles_total,
        "ui_strict_oracles_total": ui_strict_total,
        "ui_strict_ratio": round(ui_strict_total / ui_oracles_total, 4) if ui_oracles_total else 0.0,
        "cases_with_strict_oracles": sum(1 for row in rows if row["strict_oracles"]),
        "cases": rows,
    }


def write_outputs(results: list[GeneratedCase], out_dir: str | Path) -> dict[str, str]:
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    written: dict[str, str] = {}
    for item in results:
        path = out / f"{item.case['case_id']}.yaml"
        path.write_text(yaml.safe_dump(item.case, allow_unicode=True, sort_keys=False), encoding="utf-8")
        written[item.case["case_id"]] = str(path)
    report_path = out / "_casegen-report.json"
    report_path.write_text(json.dumps(report(results), ensure_ascii=False, indent=2), encoding="utf-8")
    written["_report"] = str(report_path)
    return written
