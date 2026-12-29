"""Observe-plan-act-verify runtime with bounded recovery and evidence."""
from __future__ import annotations

import json
import re
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from core import async_completion, page_state_model
from core.observability import observe_swallowed
from core.ui_agent.observer import (NetworkActivity, observe, wait_for_network_quiet,
                                    wait_for_settle)
from core.ui_agent.planner import ObservationPlanner, PlannerDecision
from core.ui_agent.planner_facade import PlannerFacade
from core.ui_agent.recovery import recover_and_click
from core.ui_agent.risk_policy import assess_action
from core.ui_agent.verifier import verify
from core.ui_exec import execute_structured_action as _execute_structured_action
from core.ui_actions import replay
from core.ui_agent.provider import planner_provider
from core.ui_agent.capabilities import accessibility_audit, browser_quality, semantic_map, write_json
from core.wait_policy import WAIT, pause


# ── 缺陷2a:导航后置条件 ─────────────────────────────────────────────
# "点击成功"只证明按钮被点,不证明到达目标页。下列 helper 在导航意图动作后
# 验证页面是否真的改变(URL 变化 或 页面签名变化)。拿不到可比信号 → INCONCLUSIVE,
# 页面毫无变化 → FAILED。绝不把"点了没反应"当 PASSED。

_NAV_TARGET_TERMS = ("详情", "明细", "记录", "detail", "record")


# ── observe 不得单独 PASS ────────────────────────────────────────────
# 只"打开页面看一看"不能证明用例描述的操作真的发生过。审计里出现过
# "用例写着点击页签,编译后只剩观察,弱断言命中底部文字 → 判 PASSED"。
# 这里补第二道闸:没有执行过任何页面动作、且用例本身要求动作时,
# 即使严格断言全过也只能 INCONCLUSIVE——报告可以给证据,但不能给结论。
_OBSERVE_ONLY_ACTIONS = {"observe", "prepare_filter", "wait"}
_NAV_ONLY_ACTIONS = _OBSERVE_ONLY_ACTIONS | {"page", "goto"}
_ACTION_VERB = re.compile(
    r"点击|点选|单击|选择|勾选|输入|填写|筛选|查询|搜索|提交|切换|跳转|进入|上传|下载|拖拽")


# 纯页面核验(编译用例只声明打开页面)允许观察即判;散文用例只要描述了动作就必须真做。
_COMPILED_INSTRUCTION = re.compile(r"^compiled:")


# 这些动作直接交给 ui_actions.replay 回放(含 expand_row 行展开)。
_REPLAY_ACTIONS = {"goto", "text", "number", "textarea", "select", "search_select",
                   "cascader", "date", "grid_cell", "hover", "check", "uncheck",
                   "press", "fill", "upload", "download", "file_edit", "frame_click",
                   "frame_fill", "expand_row"}

# 步骤之间传递文件路径(下载 → 编辑 → 上传):动作里用 ${last_download}/${last_edit}
# 引用本次运行已产生的文件。未定义的变量原样保留,让执行层报明确错误。
_ACTION_TEMPLATE = re.compile(r"\$\{([A-Za-z0-9_]+)\}")


def _resolve_action_paths(action: dict[str, Any], context: dict[str, str]) -> dict[str, Any]:
    def substitute(value: Any) -> Any:
        if isinstance(value, str):
            return _ACTION_TEMPLATE.sub(
                lambda match: context.get(match.group(1), match.group(0)), value)
        if isinstance(value, list):
            return [substitute(item) for item in value]
        if isinstance(value, dict):
            return {key: substitute(item) for key, item in value.items()}
        return value

    return substitute(action)


def action_route(action: dict[str, Any]) -> str:
    """决定一步动作走哪条执行通道。

    - ``observe``:只记录页面状态;
    - ``click``:普通文案点击走恢复式点击;带 row_text/row_index/selector 的行内
      点击必须走 ui_actions(它支持限定到具体记录行,避免同名按钮点错行);
    - ``replay``:ui_actions 直接回放(select/fill/expand_row 等);
    - ``structured``:ui_exec 的结构化动作(翻页/切页签等)。
    """
    kind = str(action.get("action") or "")
    if kind == "observe":
        return "observe"
    if kind == "click":
        if action.get("row_text") or action.get("row_index") is not None \
                or action.get("selector"):
            return "replay"
        return "click"
    if kind in _REPLAY_ACTIONS:
        return "replay"
    return "structured"


def _action_name(row: dict) -> str:
    """row["action"] 有两种形态:计划动作 dict,或结构化执行结果回写的动作名字符串。"""
    action = row.get("action")
    if isinstance(action, dict):
        return str(action.get("action") or "")
    return str(action or "")


def _executed_page_actions(result: "AgentRuntimeResult") -> int:
    count = 0
    for row in result.actions:
        if not isinstance(row, dict) or not row.get("ok"):
            continue
        if _action_name(row) in _OBSERVE_ONLY_ACTIONS:
            continue
        count += 1
    return count


def _observe_only_without_action(result: "AgentRuntimeResult", plan) -> bool:
    """断言全过但整轮只有观察:这时的 PASSED 是"看页面"冒充"做用例"。"""
    if _executed_page_actions(result) > 0:
        return False
    declared = [str(item.get("action") or "") for item in (plan.actions or [])
                if isinstance(item, dict)]
    if any(name not in _NAV_ONLY_ACTIONS for name in declared):
        # 计划里声明了动作却一条都没执行成功——同样不能判绿。
        return True
    instruction = str(getattr(plan, "source_instruction", "") or "")
    if _COMPILED_INSTRUCTION.match(instruction):
        # 编译产物:steps 是唯一契约,只有 page 步骤时打开页面核验就是用例本身。
        return False
    return bool(_ACTION_VERB.search(instruction))


def _navigation_intent(decision) -> bool:
    """该决策是否带"到达某页/某目标"的导航意图。

    认两类:desired_action 为 reach;或 click 的目标像页面/菜单导航(由 planner 的
    desired_action.action 标注)。纯 in-page 操作(筛选、勾选、输入)不在此列,避免误伤。
    """
    desired = getattr(decision, "desired_action", None) or {}
    action = str(desired.get("action") or "")
    # observe 本身不改变页面,对它做"导航是否到达"的前后签名比对没有意义,只会把
    # "已经在目标页、仅核验一次"误判成"点了没反应"。观察动作一律不算导航意图;
    # 真正的到达验证发生在 click/open_first_record 等会引发页面转移的动作上。
    actual = getattr(decision, "action", None) or {}
    if str(actual.get("action") or "") == "observe":
        return False
    if action == "reach":
        return True
    if action == "open_first_record":
        return True
    # click 明确声明要进入目标页(target/text 含页面语义词)时也算导航意图
    if action == "click":
        target = str(desired.get("target") or desired.get("text") or "")
        if any(term in target for term in _NAV_TARGET_TERMS):
            return True
    return False


def _navigation_target_text(decision) -> str:
    """取导航意图的目标文本(用于幂等导航判定)。

    优先 desired_action.target,其次 desired_action.text,再退回实际 action 的 text/label。
    这是"该到达哪个视图"的人类可读标签,与页面 headings 做包含比对。
    """
    desired = getattr(decision, "desired_action", None) or {}
    for key in ("target", "text", "label"):
        value = str(desired.get(key) or "").strip()
        if value:
            return value
    action = getattr(decision, "action", None) or {}
    for key in ("text", "label", "target"):
        value = str(action.get(key) or "").strip()
        if value:
            return value
    return ""


def _navigation_key(decision) -> str:
    """导航动作的稳定标识(用于识别"同一导航被重复下发")。

    = 目标文本(若有)| 否则取 desired_action.action 名(如 open_first_record)。
    planner 常把同一逻辑导航连下两次:首次真到达,次次是对已打开目标的幂等重点击。
    用这个 key 记"哪些导航已成功到达",次次无变化时据此判幂等而非假 FAILED。
    """
    text = _navigation_target_text(decision)
    if text:
        return f"text:{text}"
    desired = getattr(decision, "desired_action", None) or {}
    action_name = str(desired.get("action") or "").strip()
    if action_name:
        return f"action:{action_name}"
    return ""


def _page_signature(page) -> dict:
    """抓一个轻量页面签名:URL + 正文长度 + 可见标题文本集合。防御性,任何异常都降级。"""
    sig = {"url": "", "body_len": -1, "headings": ""}
    try:
        sig["url"] = page.url
    except Exception as exc:
        observe_swallowed("runtime._page_signature", exc)
    try:
        body = page.locator("body")
        text = body.inner_text(timeout=2000) if body.count() else ""
        sig["body_len"] = len(text.strip())
    except Exception as exc:
        observe_swallowed("runtime._page_signature", exc)
    try:
        headings = page.locator("h1,h2,h3,[role='heading']").all_inner_texts()
        sig["headings"] = "|".join(sorted(str(h).strip() for h in headings))[:2000]
    except Exception as exc:
        observe_swallowed("runtime._page_signature", exc)
    return sig


def _settle_and_reacquire(page, activity=None):
    """点击后等待稳定,并在开新标签页时切到最新页。"""
    try:
        pause(page, WAIT.tick)
        pages = page.context.pages
        if pages and pages[-1] != page:
            page = pages[-1]
            page.wait_for_load_state("domcontentloaded", timeout=10000)
        wait_for_network_quiet(page, activity)
        wait_for_settle(page)
    except Exception as exc:
        observe_swallowed("runtime._settle_and_reacquire", exc)
    return page


def _verify_navigation(page, before: dict | None, target_text: str = "",
                       already_reached: bool = False) -> dict:
    """比对导航前后签名,返回 {status, reason}。

    - URL 变化 或 页面签名(正文长度/标题)变化 → PASSED(确实跳转/切换视图)。
    - 没变,但目标视图已在页面标题中(幂等导航:目标此前已被打开,再点无新变化)
      → PASSED(到达即成功,不因重复点击而假 FAILED)。
    - 没变,且本次运行里**同一导航此前已成功到达过**(planner 把同一导航重复下发)
      → PASSED(幂等重点击,非假通过)。
    - 既没变、目标视图也不在页面上、此前也没到达过 → FAILED(点击等于空操作)。
    - 拿不到有效的 before/after 签名 → INCONCLUSIVE(不凭空判成功)。

    『目标在页面标题中』只认 h1/h2/h3/role=heading 这类**内容视图**标志,
    不认仍挂在导航区的可点控件——审计假通过场景(点"订单中心"仍停在工作台、
    页面只剩"工作台"标题)里目标并不会出现在 headings,故仍如实判 FAILED。
    """
    if not before:
        return {"status": "INCONCLUSIVE", "reason": "navigation baseline unavailable; cannot confirm arrival"}
    after = _page_signature(page)
    if before.get("url") and after.get("url") and before["url"] != after["url"]:
        return {"status": "PASSED", "reason": f"url changed: {before['url']} -> {after['url']}"}
    # URL 未变(SPA 内切换):看页面签名是否变化
    before_body = before.get("body_len", -1)
    after_body = after.get("body_len", -1)
    headings_changed = (before.get("headings") or "") != (after.get("headings") or "")
    body_changed = before_body >= 0 and after_body >= 0 and before_body != after_body
    if headings_changed or body_changed:
        return {"status": "PASSED", "reason": "page view changed after navigation click"}
    # 幂等导航:页面没变,但目标内容视图已经在标题里(此前已到达)。
    target_text = (target_text or "").strip()
    after_headings = after.get("headings") or ""
    if target_text and after_headings and target_text in after_headings:
        return {"status": "PASSED",
                "reason": f"target view '{target_text}' already present (idempotent navigation, already arrived)"}
    # 幂等导航:同一导航本次运行此前已成功到达过,planner 又重复下发同一动作。
    if already_reached:
        return {"status": "PASSED",
                "reason": "navigation already reached earlier this run; redundant re-trigger produced no new change"}
    if after_body < 0 and after.get("url") in ("", None):
        return {"status": "INCONCLUSIVE", "reason": "post-click page signature unavailable; cannot confirm arrival"}
    return {"status": "FAILED",
            "reason": "navigation click had no effect: still on same URL and page view unchanged (did not reach target)"}


# ── Phase 2 二.3 接入:async_completion ───────────────────────────────
# 动作可带 async_completion 规格 {"strategy","expect","timeout_s","interval_s"}:
# act 之后按策略轮询完成判定(COMPLETED 继续 / FAILED → FAILED / 超时无终态信号 → INCONCLUSIVE)。
# response 回调只记元数据,body 在主循环 probe 里懒解析(回调内不做 round-trip)。
def _record_http_response(records: list[dict[str, Any]], response) -> None:
    try:
        request = response.request
        resource_type = str(getattr(request, "resource_type", "") or "").lower()
        if resource_type not in {"xhr", "fetch"}:
            return
        url = str(response.url or "")
        records.append({
            "url": url,
            "path": urlparse(url).path,
            "method": str(getattr(request, "method", "") or ""),
            "status": int(response.status),
            "response": response,
        })
    except Exception as exc:
        observe_swallowed("runtime._record_http_response", exc)


def _http_call_payload(entry: dict[str, Any]) -> dict[str, Any]:
    payload = {key: entry[key] for key in ("url", "path", "method", "status") if key in entry}
    if "body" not in entry and not entry.get("body_checked"):
        entry["body_checked"] = True
        body = None
        response = entry.get("response")
        if response is not None:
            try:
                text = response.text()
            except Exception as exc:
                observe_swallowed("runtime._http_call_payload", exc)
                text = ""
            try:
                parsed = json.loads(text)
            except Exception:
                parsed = None
            if isinstance(parsed, dict):
                body = parsed
        entry["body"] = body
    if isinstance(entry.get("body"), dict):
        payload["body"] = entry["body"]
    return payload


def _page_loading(page) -> bool:
    try:
        body = page.locator("body")
        text = body.inner_text(timeout=1500) if body.count() else ""
    except Exception:
        return False
    return any(marker in text for marker in ("加载中", "Loading", "loading"))


def _read_ui_flag(page, selector: str) -> str | None:
    if not selector:
        return None
    try:
        locator = page.locator(selector)
        if not locator.count():
            return None
        first = locator.first
        text = ""
        try:
            text = first.inner_text(timeout=1500)
        except Exception:
            text = ""
        if not str(text or "").strip():
            try:
                text = first.input_value(timeout=1500)
            except Exception:
                text = ""
        value = str(text or "").strip()
        return value or None
    except Exception as exc:
        observe_swallowed("runtime._read_ui_flag", exc)
        return None


def _async_spec(action: dict[str, Any]) -> dict[str, Any] | None:
    raw = action.get("async_completion")
    if isinstance(raw, dict) and str(raw.get("strategy") or "").strip():
        return raw
    return None


def _as_float(value: Any, default: float) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _wait_async_completion(page, spec: dict[str, Any],
                           records: list[dict[str, Any]]) -> dict[str, Any]:
    strategy = str(spec.get("strategy") or "").strip()
    expect = spec.get("expect") if isinstance(spec.get("expect"), dict) else {}
    timeout_s = _as_float(spec.get("timeout_s"), 30.0)
    interval_s = _as_float(spec.get("interval_s"), 1.0)

    def probe() -> dict[str, Any]:
        observed: dict[str, Any] = {
            "calls": [_http_call_payload(entry) for entry in list(records)],
            "loading": _page_loading(page),
        }
        if strategy == "ui_flag":
            observed["flag"] = _read_ui_flag(page, str(expect.get("selector") or ""))
        return observed

    def sleep(seconds: float) -> None:
        # sync playwright 下必须用 page.wait_for_timeout 泵事件循环,否则 response 回调不会投递。
        try:
            page.wait_for_timeout(max(1, int(float(seconds) * 1000)))
        except Exception:
            time.sleep(seconds)

    return async_completion.wait_for_completion(
        probe, strategy=strategy, expect=expect,
        timeout_s=timeout_s, interval_s=interval_s, sleep=sleep)


@dataclass
class AgentRuntimeResult:
    status: str
    actions: list[dict[str, Any]] = field(default_factory=list)
    assertions: list[dict[str, Any]] = field(default_factory=list)
    recovery_events: list[dict[str, Any]] = field(default_factory=list)
    observations: list[dict[str, Any]] = field(default_factory=list)
    planner_decisions: list[dict[str, Any]] = field(default_factory=list)
    evidence: list[str] = field(default_factory=list)
    page_maps: list[dict[str, Any]] = field(default_factory=list)
    accessibility: dict[str, Any] = field(default_factory=dict)
    quality: dict[str, Any] = field(default_factory=dict)
    error: str = ""
    # 启用 state_model 时的最终页面状态(dialog:create / normal:<key> ...);未启用为空串。
    final_state: str = ""

    def to_dict(self) -> dict:
        return asdict(self)


class AgentRuntime:
    def __init__(self, *, policy: str = "read_only", allow_write: bool = False,
                 write_scope: str = "", allow_destructive: bool = False,
                 max_steps: int = 20, collector=None,
                 state_model: dict | None = None):
        self.policy = policy
        self.allow_write = allow_write
        self.write_scope = write_scope
        self.allow_destructive = allow_destructive
        self.max_steps = max_steps
        # 可选:统一网络证据采集器(ui_test/agent_test 共用),按动作打 step_id。
        self.collector = collector
        # Phase 2 二.3:可选页面状态机(page_state_model 产物);也接受 plan.state_model。
        self.state_model = state_model if isinstance(state_model, dict) else None

    @staticmethod
    def _assertions_complete(result: AgentRuntimeResult) -> bool:
        # 只有门禁断言(严格操作符,如 equals/matches)能决定 PASS。
        # 弱断言(contains/exists)只作辅助证据:全部通过也不算完成,
        # 全部失败也不阻塞——绝不靠"页面某处出现这串字"判绿。
        gating = [item for item in result.assertions if item.get("gating", True)]
        return bool(gating) and all(item.get("passed") is True for item in gating)

    def run(self, page, plan, evidence_dir: str | Path) -> AgentRuntimeResult:
        output = Path(evidence_dir)
        output.mkdir(parents=True, exist_ok=True)
        result = AgentRuntimeResult(status="RUNNING")
        console_errors: list[dict[str, Any]] = []
        page_errors: list[dict[str, Any]] = []
        failed_requests: list[dict[str, Any]] = []
        try:
            page.on("console", lambda message: console_errors.append({
                "type": message.type, "text": message.text[:500]
            }) if message.type == "error" else None)
            page.on("pageerror", lambda error: page_errors.append({"text": str(error)[:500]}))
            page.on("requestfailed", lambda request: failed_requests.append({
                "method": request.method, "url": request.url, "failure": str(request.failure)
            }))
            # Phase 2 二.3:记录 xhr/fetch 响应元数据,供 async_completion 的 api_poll 策略判定。
            http_records: list[dict[str, Any]] = []
            page.on("response", lambda response: _record_http_response(http_records, response))
            # 跟踪在途 XHR/fetch:文本稳定不代表接口已返回(保存/删除类动作常见),
            # 每次 settle 前先等网络静默,避免下一步在响应到达前执行。
            activity = NetworkActivity().attach(getattr(page, "context", None))
            if page.url != plan.url:
                if self.collector is not None:
                    self.collector.begin_step("page-load", {"action": "page", "target": plan.url})
                page.goto(plan.url, wait_until="domcontentloaded", timeout=20000)
            pause(page, WAIT.settle)
            # 等微前端/SPA 子应用挂载稳定后再观察,否则只能快照到"加载中"外壳(确定性、
            # 零业务;超时不阻断,照常观察)。
            wait_for_network_quiet(page, activity)
            wait_for_settle(page)
            current_observation = observe(page)
            current_observation["screenshot"] = str(output / "before.png")
            result.observations.append(current_observation)
            result.page_maps.append(semantic_map(current_observation))
            self._capture(page, output, "before", result)
            # ReAct(LLM 自主)优先、确定性兜底的统一规划façade:provider 默认未注册/未开时
            # 行为与改造前完全一致(全程确定性),开启后则"给自然语言就自己探页面、自己决定下一步"。
            planner = PlannerFacade(plan.source_instruction, plan.actions,
                                    resolver=planner_provider(),
                                    allow_write=self.allow_write)
            reached_nav_keys: set[str] = set()
            nav_progress_made = False
            file_context: dict[str, str] = {}
            pending_checkpoint_step: Any = None
            # Phase 2 二.3:页面状态机 guard。模型来自构造参数或 plan.state_model;
            # 未提供/无迁移时全程不介入(state_model 为 None,行内不加任何 state 键)。
            state_model = self.state_model
            if not (isinstance(state_model, dict) and state_model.get("transitions")):
                plan_model = getattr(plan, "state_model", None)
                state_model = (plan_model if isinstance(plan_model, dict)
                               and plan_model.get("transitions") else None)
            current_state: Any = (page_state_model.initial_state_for(
                state_model, getattr(plan, "url", "")) if state_model is not None else None)
            for index in range(1, self.max_steps + 1):
                if not planner.state.pending_actions:
                    break
                decision = planner.decide(current_observation)
                result.planner_decisions.append(decision.to_dict())
                if decision.kind == "blocked" or not decision.action:
                    if planner.mark_blocked(decision, current_observation):
                        continue
                    result.status = "BLOCKED"
                    result.error = decision.reason
                    break
                action = _resolve_action_paths(decision.action, file_context)
                # step checkpoint 标记:动作来自带 checkpoint 的 v2 步骤时,把原始
                # 步骤下标随观察一起落盘,报告侧按步取 page_health/url/dialog 证据。
                checkpoint_step = action.get("step_index")
                if checkpoint_step is None and isinstance(decision.desired_action, dict):
                    checkpoint_step = decision.desired_action.get("step_index")
                if self.collector is not None:
                    self.collector.begin_step(f"step-{index}", action)
                # 缺陷2a:导航意图动作必须有"到达目标"的后置条件。点击只能证明"点了",
                # 不能证明"到了"。先快照导航前的 URL+页面签名,点击后比对是否真的跳转。
                nav_intent = _navigation_intent(decision)
                nav_before = _page_signature(page) if nav_intent else None
                nav_target = _navigation_target_text(decision) if nav_intent else ""
                nav_key = _navigation_key(decision) if nav_intent else ""
                # 本步动作之后的响应才归属本步的 async_completion 判定。
                response_start = len(http_records)
                # async_completion 规格是判定元数据,不参与风险词扫描(避免 expect 文本误触发写词)。
                risk_action = ({key: value for key, value in action.items()
                                if key != "async_completion"}
                               if "async_completion" in action else action)
                decision = assess_action(risk_action, policy=self.policy, allow_write=self.allow_write,
                                         write_scope=self.write_scope,
                                         allow_destructive=self.allow_destructive)
                row = {"step": index, "action": action, "plan_kind": result.planner_decisions[-1]["kind"],
                       "risk": asdict(decision), "ok": False}
                if not decision.allowed:
                    row["error"] = decision.reason
                    result.actions.append(row)
                    result.status = "BLOCKED"
                    result.error = decision.reason
                    break
                # Phase 2 二.3:act 前校验状态机 guard。错序 → 不执行动作,判 BLOCKED,绝不盲点。
                guard: dict[str, Any] | None = None
                if state_model is not None:
                    guard = page_state_model.check_action(state_model, action, current_state)
                    row["state_guard"] = guard
                    if guard.get("verdict") == page_state_model.BLOCKED:
                        row["error"] = str(guard.get("reason") or "state guard blocked")
                        result.actions.append(row)
                        result.status = "BLOCKED"
                        result.error = f"state guard blocked: {guard.get('reason')}"
                        break
                route = action_route(action)
                if route == "observe":
                    row["ok"] = True
                elif route == "click":
                    recovery = recover_and_click(
                        page, str(action.get("text") or ""),
                        record=lambda event: result.recovery_events.append({"step": index, **event}),
                    )
                    row.update({"ok": recovery["ok"], "strategy": recovery["strategy"]})
                    if not recovery["ok"]:
                        row["error"] = recovery.get("error")
                elif route == "replay":
                    runtime_action = dict(action)
                    if runtime_action.get("action") == "download":
                        runtime_action.setdefault("output_dir", str(output / "downloads"))
                    replayed = replay(page, [runtime_action])
                    executed = replayed[0] if replayed else {"ok": False, "error": "action produced no result"}
                    row.update(executed)
                else:
                    try:
                        executed = _execute_structured_action(page, action)
                    except Exception as exc:
                        executed = {"ok": False, "error": str(exc)[:300], "recovery_attempted": True}
                    row.update(executed)
                result.actions.append(row)
                if row.get("ok") and row.get("file"):
                    if row.get("action") == "download":
                        file_context["last_download"] = str(row["file"])
                    elif row.get("action") == "file_edit":
                        file_context["last_edit"] = str(row["file"])
                if not row.get("ok"):
                    # 可选动作(如场景描述里补出的"查询")点不到时不阻断主流程:
                    # 如实留痕 ok=False + skipped_optional,继续执行后续选择/确定。
                    if action.get("optional") and row.get("plan_kind") != "explore":
                        row["skipped_optional"] = True
                        planner.mark_success(PlannerDecision(
                            kind=result.planner_decisions[-1]["kind"], action=action,
                            reason="optional action not found; continue",
                            confidence=result.planner_decisions[-1]["confidence"],
                            desired_action=result.planner_decisions[-1].get("desired_action"),
                            source=result.planner_decisions[-1].get("source", ""),
                        ))
                        pause(page, WAIT.tick)
                        continue
                    result.status = "BLOCKED" if row.get("plan_kind") == "explore" else "FAILED"
                    result.error = str(row.get("error") or "action failed")
                    break
                # Phase 2 二.3:act 后推进状态机(仅当 guard ALLOWED 且有匹配迁移)。
                if (state_model is not None and guard is not None
                        and guard.get("verdict") == page_state_model.ALLOWED
                        and guard.get("transition_id")):
                    applied = page_state_model.apply_transition(
                        state_model, str(guard["transition_id"]), current_state)
                    current_state = applied["state"]
                    row["state_after"] = current_state
                # 缺陷2a:导航意图动作在 mark_success 前必须验证"确实到达"。
                # 先让页面稳定,再比对导航前后的 URL+页面签名:都没变 → 点击等于空操作,
                # 判 FAILED(不是 PASSED);拿不到可比信号 → INCONCLUSIVE,绝不冒充成功。
                # 但**仅对必测(非 explore)导航**硬判:探索性探针(plan_kind==explore)点到
                # 死胡同(如面板已打开、再点无变化)不是"假通过",只记录证据不连累整体,
                # 与下方 line『explore 失败→BLOCKED 不 FAILED』的既有尺度一致。
                if nav_intent:
                    page = _settle_and_reacquire(page, activity)
                    already_reached = bool(nav_key) and nav_key in reached_nav_keys
                    verdict = _verify_navigation(page, nav_before, nav_target, already_reached)
                    row["navigation_check"] = verdict
                    # 导航后置条件是堵『零进展假通过』的闸:审计里"点订单中心→毫无反应→仍判 PASSED"
                    # 正是全程零导航进展。一旦本次运行已有任一导航真正到达过内容(nav_progress_made),
                    # 后续同类动作的无变化多为 planner 对已到达目标的幂等重触发——不再由导航闸硬判,
                    # 交给结尾的 oracle 断言做权威判定(断言不达照样 FAILED,不漏)。
                    is_required_nav = row.get("plan_kind") != "explore"
                    if is_required_nav and verdict["status"] == "FAILED" and not nav_progress_made:
                        result.status = "FAILED"
                        result.error = verdict["reason"]
                        break
                    if is_required_nav and verdict["status"] == "INCONCLUSIVE" and not nav_progress_made:
                        result.status = "INCONCLUSIVE"
                        result.error = verdict["reason"]
                        break
                    if verdict["status"] == "PASSED":
                        nav_progress_made = True
                        if nav_key:
                            reached_nav_keys.add(nav_key)
                planner.mark_success(PlannerDecision(
                    kind=result.planner_decisions[-1]["kind"], action=action,
                    reason=result.planner_decisions[-1]["reason"],
                    confidence=result.planner_decisions[-1]["confidence"],
                    desired_action=result.planner_decisions[-1].get("desired_action"),
                    source=result.planner_decisions[-1].get("source", ""),
                ))
                if action.get("action") == "observe" and not planner.state.pending_actions:
                    # 仅观察的最后一步不会走到下方重观察:把 checkpoint 标记留给结尾的
                    # final observation(它此刻就是该步之后的页面状态)。
                    pending_checkpoint_step = checkpoint_step
                    break
                pause(page, WAIT.tick)
                pages = page.context.pages
                if pages and pages[-1] != page:
                    page = pages[-1]
                    page.wait_for_load_state("domcontentloaded", timeout=10000)
                wait_for_network_quiet(page, activity)
                wait_for_settle(page)
                if state_model is not None:
                    settled_state = page_state_model.advance_settled(state_model, current_state)
                    if settled_state != current_state:
                        current_state = settled_state
                        row["state_after"] = current_state
                # Phase 2 二.3:async_completion —— 动作之后按策略轮询完成判定。
                async_spec = _async_spec(action)
                if async_spec is not None:
                    completion = _wait_async_completion(
                        page, async_spec, http_records[response_start:])
                    row["async_completion"] = {
                        key: completion.get(key)
                        for key in ("status", "attempts", "elapsed_s", "timeout", "reason")
                    }
                    if completion["status"] != async_completion.COMPLETED:
                        result.status = ("FAILED"
                                         if completion["status"] == async_completion.FAILED
                                         else "INCONCLUSIVE")
                        result.error = (f"async completion {completion['status']}: "
                                        f"{completion.get('reason') or 'not completed'}")
                        break
                current_observation = observe(page)
                result.page_maps.append(semantic_map(current_observation))
                step_screenshot = output / f"step-{index:02d}.png"
                page.screenshot(path=str(step_screenshot), full_page=True)
                result.evidence.append(str(step_screenshot))
                current_observation["screenshot"] = str(step_screenshot)
                if checkpoint_step is not None:
                    current_observation["checkpoint_step"] = checkpoint_step
                result.observations.append(current_observation)
            if state_model is not None:
                result.final_state = str(current_state or "")
            # Always capture a final state, including BLOCKED/FAILED runs.  A
            # stopped action must not suppress the evidence needed to explain
            # the failure or diagnose the application itself.
            try:
                pause(page, WAIT.micro)
                wait_for_network_quiet(page, activity)
                current_observation = observe(page)
                if pending_checkpoint_step is not None:
                    current_observation["checkpoint_step"] = pending_checkpoint_step
                result.observations.append(current_observation)
                result.page_maps.append(semantic_map(current_observation))
            except Exception as exc:
                result.error = result.error or f"final observation failed: {exc}"
            result.assertions = verify(page, plan.oracles, plan.source_instruction,
                                       files=file_context)
            result.accessibility = accessibility_audit(page)
            result.quality = browser_quality(
                page, console_errors=console_errors, page_errors=page_errors,
                failed_requests=failed_requests,
                thresholds=getattr(plan, "quality_thresholds", {}) or {},
            )
            map_path = write_json(output / "semantic-map.json", result.page_maps)
            quality_path = write_json(output / "quality.json", {
                "accessibility": result.accessibility, "quality": result.quality,
            })
            decisions_path = write_json(output / "planner-decisions.json",
                                        self._decision_log(result))
            result.evidence.extend([map_path, quality_path, decisions_path])
            final_decision = planner.decide(
                current_observation,
                assertions_passed=all(item.get("passed") is True for item in result.assertions),
            )
            result.planner_decisions.append(final_decision.to_dict())
            self._capture(page, output, "after", result)
            goals_complete = not planner.state.pending_actions and final_decision.kind in {"complete", "verify"}
            assertions_passed = self._assertions_complete(result)
            if result.quality.get("threshold_failures"):
                assertions_passed = False
            if result.status in {"BLOCKED", "FAILED", "INCONCLUSIVE"}:
                result.error = result.error or "execution stopped before all goals completed"
            elif plan.unresolved_expectations:
                result.status = "INCONCLUSIVE"
            elif not result.assertions:
                result.status = "INCONCLUSIVE"
                result.error = result.error or "no objective UI assertions were executed"
            elif not any(item.get("gating", True) for item in result.assertions):
                result.status = "INCONCLUSIVE"
                result.error = result.error or (
                    "no strict (gating) UI assertion was executed; "
                    "weak checks are auxiliary evidence only")
            elif goals_complete and assertions_passed and _observe_only_without_action(result, plan):
                result.status = "INCONCLUSIVE"
                result.error = result.error or (
                    "observe-only run: strict assertions passed but no page action was "
                    "executed, so the result cannot be attributed to the case steps")
            elif goals_complete and assertions_passed:
                result.status = "PASSED"
            else:
                result.status = "FAILED"
            if plan.unresolved_expectations:
                result.error = "unresolved expectations: " + "; ".join(plan.unresolved_expectations)
        except Exception as exc:
            result.status = "ENV_ERROR"
            result.error = str(exc)[:500]
        trace = output / "trace.json"
        trace.write_text(json.dumps(result.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")
        result.evidence.append(str(trace))
        # P2:只有真 PASSED 的 run 才把"自主探出的路径"固化成**候选** spec(verify_status=candidate,
        # 绝不 human_verified → promote 脚本不会自动晋级,人审闸不被绕过)。失败/阻塞的 run 不产候选。
        if result.status == "PASSED":
            self._emit_explored_spec(result, plan, output)
        return result

    @staticmethod
    def _emit_explored_spec(result: "AgentRuntimeResult", plan, output: Path) -> None:
        """把本次成功 run 里已执行 ok 的 UI 动作导出成候选 spec yaml(explored-path.yaml)。

        纯旁路产物:不影响判定、不改状态;供人工复核后晋级为可复现 binding。导出失败不连累 run。
        """
        try:
            import yaml

            from core.ui_agent.path_codifier import build_explored_spec

            ok_actions = [row.get("action") for row in result.actions
                          if isinstance(row, dict) and row.get("ok") and isinstance(row.get("action"), dict)]
            final_url = ""
            if result.observations:
                final_url = str(result.observations[-1].get("url") or "")
            spec = build_explored_spec(
                goal=str(getattr(plan, "source_instruction", "") or ""),
                actions=ok_actions,
                final_url=final_url,
                base_url=str(getattr(plan, "url", "") or ""),
            )
            if spec is None:
                return
            spec_path = output / "explored-path.yaml"
            spec_path.write_text(yaml.safe_dump(spec, allow_unicode=True, sort_keys=False), encoding="utf-8")
            result.evidence.append(str(spec_path))
        except Exception as exc:  # noqa: BLE001  旁路导出绝不炸主流程
            observe_swallowed("runtime._emit_explored_spec", exc)
            return

    @staticmethod
    def _decision_log(result: AgentRuntimeResult) -> list[dict[str, Any]]:
        """把每步 planner 决策整理成可复盘的明细:选了哪个控件、为什么、
        候选都打了几分、判定来源(确定性/同义/provider)。这是"打开 planner
        黑盒"的单独产物,与 trace.json 互补。"""
        log: list[dict[str, Any]] = []
        for index, decision in enumerate(result.planner_decisions, 1):
            action = decision.get("action") or {}
            chosen = str(action.get("text") or action.get("label") or action.get("target") or "")
            candidates = decision.get("candidates") or []
            top = candidates[0] if candidates else None
            # 判定来源:优先用 planner 显式标注的 source(provider=可选插件/LLM),
            # 缺失时按确定性候选打分回推(精确/别名 vs 子串 vs 弱词重合)。
            top_score = float((top or {}).get("score") or 0)
            if decision.get("source") == "provider":
                source = "provider"
            elif decision.get("kind") == "explore" and decision.get("confidence", 0) and not candidates:
                source = "provider"
            elif top_score >= 100.0:
                source = "exact_or_alias"
            elif top_score >= 70.0:
                source = "substring"
            else:
                source = "deterministic"
            log.append({
                "step": index,
                "kind": decision.get("kind"),
                "chosen": chosen,
                "reason": decision.get("reason"),
                "confidence": decision.get("confidence"),
                "desired": decision.get("desired_action"),
                "candidates": candidates,
                "source": source,
            })
        return log

    @staticmethod
    def _capture(page, output: Path, name: str, result: AgentRuntimeResult) -> None:
        screenshot = output / f"{name}.png"
        dom = output / f"{name}.html"
        page.screenshot(path=str(screenshot), full_page=True)
        dom.write_text(page.content(), encoding="utf-8")
        result.evidence.extend([str(screenshot), str(dom)])
