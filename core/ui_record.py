"""
UI 录制(record→page_model):录一次页面操作,蒸馏成语义 page_model 喂给 ui_actions 回放。
与"probe 自动发现写接口"对称 —— 让 UI 步骤也不用手写(借 dsh record→replay 思路)。

做法:往页面注入一段监听,把人的 input/change/click 记成带"最近标签 + 控件类型 + 值"的事件;
录完把原始事件蒸馏成 page_model(语义步骤)。蒸馏逻辑是纯函数 events_to_page_model,可离线测;
级联/网格这类点选被记成连续 click 步骤,回放端的 click(get_by_text)即可重放。
"""
from __future__ import annotations

import json
import re
import time
from pathlib import Path

from core.knowledge import KnowledgeBase
from core.browser_session import SessionOptions, open_session
from core.observability import notify
from core.workspace import kb_dir

# 注入页面的监听:记录交互事件到 window.__ccRec,带最近 form-item 标签 + 控件信息
RECORD_JS = r"""
() => {
  if (window.__ccRecInstalled) return;
  window.__ccRecInstalled = true;
  window.__ccRec = [];
  const labelOf = (el) => {
    const item = el.closest('[class*="form-item"],[class*="form_item"],.form-item');
    if (item) {
      const lab = item.querySelector('[class*="label"],label');
      if (lab) return (lab.innerText || '').replace(/[*＊]/g,'').trim();
    }
    return '';
  };
  const rec = (kind, el, value, text) => window.__ccRec.push({
    kind, tag: el.tagName.toLowerCase(), type: (el.getAttribute('type')||'').toLowerCase(),
    label: labelOf(el), value: value, text: (text||'').trim(), ts: Date.now()});
  document.addEventListener('change', (e) => {
    const el = e.target;
    if (el.tagName === 'SELECT') rec('change', el, el.options[el.selectedIndex] ? el.options[el.selectedIndex].text : el.value);
    else if (el.tagName === 'INPUT' || el.tagName === 'TEXTAREA') rec('change', el, el.value);
  }, true);
  document.addEventListener('input', (e) => {
    const el = e.target;
    if (el.tagName === 'INPUT' || el.tagName === 'TEXTAREA') rec('input', el, el.value);
  }, true);
  document.addEventListener('click', (e) => {
    const el = e.target;
    if (el.tagName === 'INPUT' || el.tagName === 'TEXTAREA' || el.tagName === 'SELECT') return; // 填类另记
    rec('click', el, '', el.innerText);
  }, true);
}
"""


def _is_date(ev: dict) -> bool:
    return ev.get("type") == "date" or any(h in (ev.get("label") or "") for h in ("日期", "date", "时间"))


def events_to_page_model(events: list[dict]) -> list[dict]:
    """原始交互事件 → 语义 page_model。纯函数(可离线测):
      input/change 文本框 → text(同标签连续输入去重取最后);日期框 → date
      select change      → select
      点选(级联/选项)   → click(按可见文本重放);点在空白/无文本的忽略
    """
    out: list[dict] = []
    for ev in events:
        kind, tag = ev.get("kind"), ev.get("tag")
        label, value, text = ev.get("label") or "", ev.get("value"), (ev.get("text") or "").strip()
        if kind in ("input", "change") and tag in ("input", "textarea"):
            if value in (None, ""):
                continue
            act = "date" if _is_date(ev) else "text"
            # 同一标签连续输入:更新最后一条,而非堆多条
            if out and out[-1].get("action") in ("text", "date") and out[-1].get("label") == label:
                out[-1]["value"] = value
                out[-1]["action"] = act
            else:
                out.append({"action": act, "label": label, "value": value})
        elif kind == "change" and tag == "select":
            if value in (None, ""):
                continue
            if out and out[-1].get("action") == "select" and out[-1].get("label") == label:
                out[-1]["value"] = value
            else:
                out.append({"action": "select", "label": label, "value": value})
        elif kind == "click":
            if not text or len(text) > 24:        # 只记短文本的语义点选(选项/按钮),忽略点空白/大块
                continue
            if out and out[-1].get("action") == "click" and out[-1].get("text") == text:
                continue                          # 去重连点
            out.append({"action": "click", "text": text})
    return out


def record(page_url: str, *, session_file: str | None = None, feature: str = "ui_flow",
           wait_ms: int = 60000) -> list[dict]:
    """有头浏览器录一次:注入监听 → 人操作 → 收事件 → 蒸馏 page_model。需交互式环境。"""
    storage = session_file if session_file and Path(session_file).exists() else None
    with open_session(SessionOptions(headless=False, storage_state=storage)) as session:
        page = session.page
        page.goto(page_url, wait_until="domcontentloaded")
        page.evaluate(RECORD_JS)
        import sys as _sys
        if _sys.stdin and _sys.stdin.isatty():
            notify("【录制】在页面上完成一次操作,完成后回终端按回车…")
            try:
                input()
            except EOFError:
                page.wait_for_timeout(wait_ms)
        else:
            page.wait_for_timeout(wait_ms)
        events = page.evaluate("() => window.__ccRec || []")
    return events_to_page_model(events)


def save_page_model(feature: str, model: list[dict]) -> Path:
    path = kb_dir() / "page_model" / f"{feature}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(
        {"feature": feature, "updated_at": time.strftime("%Y-%m-%d %H:%M:%S"), "steps": model},
        ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def save_operating_procedure(feature: str, page_url: str, model: list[dict], *,
                             source: str = "ui_record", status: str = "pending") -> Path:
    """Persist a recorded flow as reviewable reusable project knowledge."""
    knowledge = KnowledgeBase(kb_dir().parent)
    return knowledge.write_pending({
        "knowledge_id": f"K-OP-{feature}-{abs(hash(page_url)) % 100000000:08d}",
        "type": "operating_procedure",
        "storage_kind": "operating_procedures",
        "scope": {"feature": feature},
        "statement": {"page_url": page_url, "steps": model},
        "source": {"type": source, "page_url": page_url},
        "governance": {"approval_status": status, "mandatory": False, "confidence": 0.6},
    })


# ============================================================ 录制回放 MVP(P0-1)
#
# 上面 events_to_page_model 蒸馏的是「按页面模型重新解析」的语义步骤,仍依赖页面控件
# 能被 _text/_click 认出来。P0-1 的目标是「回放完全不依赖用例文本启发式」:录制时直接
# 保存每条动作的定位链(角色+可访问名称 → label → placeholder → 文本 → CSS 兜底),
# 回放按链逐级重定位。产物带 schema_version,可 diff、可 review。

RECORDED_SCHEMA_VERSION = 1
_MAX_CLICK_TEXT = 24   # 超过这个长度的点击多半是整块容器,不是按钮/选项

# 注入页面的监听 v2:除标签与值外,额外记录 role / 可访问名称 / placeholder / 文本 / CSS 路径。
RECORD_JS_V2 = r"""
() => {
  if (window.__ccRecV2Installed) return;
  window.__ccRecV2Installed = true;
  window.__ccRec = [];
  const clean = (v) => (v || '').replace(/\s+/g, ' ').trim();
  const cssPath = (el) => {
    if (!el || el.nodeType !== 1) return '';
    if (el.id) return '#' + (window.CSS && CSS.escape ? CSS.escape(el.id) : el.id);
    const parts = [];
    let node = el;
    while (node && node.nodeType === 1 && node !== document.documentElement) {
      let part = node.tagName.toLowerCase();
      const nameAttr = node.getAttribute('name');
      if (nameAttr) { parts.unshift(part + '[name="' + nameAttr.replace(/"/g, '\\"') + '"]'); break; }
      const parent = node.parentElement;
      if (parent) {
        const same = Array.from(parent.children).filter((c) => c.tagName === node.tagName);
        if (same.length > 1) part += ':nth-of-type(' + (same.indexOf(node) + 1) + ')';
      }
      parts.unshift(part);
      node = node.parentElement;
    }
    return parts.join(' > ');
  };
  const labelOf = (el) => {
    const item = el.closest('[class*="form-item"],[class*="form_item"],.form-item');
    if (item) {
      const lab = item.querySelector('label,[class*="label"]');
      if (lab) return clean(lab.innerText).replace(/[*＊:：]/g, '').trim();
    }
    if (el.id) {
      const lab = document.querySelector('label[for="' + el.id + '"]');
      if (lab) return clean(lab.innerText).replace(/[*＊:：]/g, '').trim();
    }
    return '';
  };
  const nameOf = (el) => clean(el.getAttribute('aria-label') || el.innerText || el.textContent || '');
  const roleOf = (el) => {
    const attr = el.getAttribute('role');
    if (attr) return attr;
    const tag = el.tagName.toLowerCase();
    if (tag === 'button') return 'button';
    if (tag === 'a') return 'link';
    if (tag === 'select') return 'combobox';
    if (tag === 'textarea') return 'textbox';
    if (tag === 'input') {
      const type = (el.type || '').toLowerCase();
      if (type === 'checkbox') return 'checkbox';
      if (type === 'radio') return 'radio';
      if (type === 'button' || type === 'submit' || type === 'reset') return 'button';
      return 'textbox';
    }
    return '';
  };
  const push = (kind, el, value) => {
    const item = {kind: kind, tag: el.tagName.toLowerCase(),
                  type: (el.getAttribute('type') || '').toLowerCase(),
                  role: roleOf(el), name: nameOf(el), label: labelOf(el),
                  placeholder: el.getAttribute('placeholder') || '',
                  css: cssPath(el), value: value === undefined ? '' : value,
                  checked: !!el.checked, ts: Date.now()};
    const last = window.__ccRec[window.__ccRec.length - 1];
    if (last && kind === 'input' && last.kind === 'input' && last.css === item.css) {
      window.__ccRec[window.__ccRec.length - 1] = item;   // 连续输入只留最后值
      return;
    }
    window.__ccRec.push(item);
  };
  document.addEventListener('input', (e) => {
    const el = e.target;
    if (el.tagName === 'INPUT' || el.tagName === 'TEXTAREA') push('input', el, el.value);
  }, true);
  document.addEventListener('change', (e) => {
    const el = e.target;
    if (el.tagName === 'SELECT') {
      const opt = el.options[el.selectedIndex];
      push('change', el, opt ? opt.text : el.value);
    } else if (el.tagName === 'INPUT' || el.tagName === 'TEXTAREA') {
      push('input', el, el.value);
    }
  }, true);
  document.addEventListener('click', (e) => {
    const raw = e.target;
    const el = raw && raw.closest ? (raw.closest('button,a,[role],label,input') || raw) : raw;
    if (el) push('click', el, '');
  }, true);
}
"""


def _clean(value) -> str:
    return " ".join(str(value or "").split()).strip()


def _recorded_locators(ev: dict, op: str) -> list[dict]:
    """按录制事件生成定位链:语义锚点在前,CSS 兜底在后。"""
    label = _clean(ev.get("label"))
    placeholder = _clean(ev.get("placeholder"))
    role = _clean(ev.get("role"))
    name = _clean(ev.get("name"))
    text = _clean(ev.get("text"))
    css = _clean(ev.get("css"))
    locators: list[dict] = []
    if op in ("fill", "select", "check", "uncheck"):
        if label:
            locators.append({"by": "label", "text": label})
        if placeholder:
            locators.append({"by": "placeholder", "text": placeholder})
        if role and name and role not in ("textbox", "combobox"):
            locators.append({"by": "role", "role": role, "name": name})
    else:   # click
        if role and name:
            locators.append({"by": "role", "role": role, "name": name})
        if label:
            locators.append({"by": "label", "text": label})
        if text and text != name:
            locators.append({"by": "text", "text": text})
    if css:
        locators.append({"by": "css", "selector": css})
    return locators


def _same_control(step: dict, locators: list[dict]) -> bool:
    prev = step.get("locators") or []
    prev_css = next((item.get("selector") for item in prev if item.get("by") == "css"), None)
    css = next((item.get("selector") for item in locators if item.get("by") == "css"), None)
    if prev_css and css:
        return prev_css == css
    prev_label = next((item.get("text") for item in prev if item.get("by") == "label"), None)
    label = next((item.get("text") for item in locators if item.get("by") == "label"), None)
    prev_ph = next((item.get("text") for item in prev if item.get("by") == "placeholder"), None)
    ph = next((item.get("text") for item in locators if item.get("by") == "placeholder"), None)
    return bool(label) and prev_label == label and prev_ph == ph


def events_to_recorded_steps(events: list[dict]) -> list[dict]:
    """原始交互事件 → ``recorded`` 动作序列(纯函数,可离线测)。

    - 每次点击/输入都保存完整定位链,回放不再依赖用例散文。
    - 同一控件连续输入去重,取最后值。
    - 忽略点空白/整块容器(无文本、无名称或文本过长)与空输入。
    - checkbox/radio 记 check/uncheck;下拉记 select(按可见文本)。
    """
    out: list[dict] = []
    for ev in events or []:
        kind = _clean(ev.get("kind"))
        tag = _clean(ev.get("tag"))
        type_ = _clean(ev.get("type")).lower()
        if kind == "click":
            if tag in ("input", "textarea", "select"):
                continue   # 控件点击由 input/change 记录
            name = _clean(ev.get("name"))
            text = _clean(ev.get("text"))
            if not (name or text):
                continue
            if len(name) > _MAX_CLICK_TEXT or (not name and len(text) > _MAX_CLICK_TEXT):
                continue
            locators = _recorded_locators(ev, "click")
            if not locators:
                continue
            step = {"action": "recorded", "op": "click",
                    "target": name or text, "locators": locators}
            if out and out[-1].get("op") == "click" and out[-1].get("locators") == locators:
                continue   # 去重连点
            out.append(step)
            continue
        if kind not in ("input", "change"):
            continue
        if tag == "select":
            value = _clean(ev.get("value"))
            if not value:
                continue
            op = "select"
        elif tag == "input" and type_ in ("checkbox", "radio"):
            op = "check" if ev.get("checked") else "uncheck"
            value = ""
        elif tag in ("input", "textarea"):
            value = ev.get("value")
            value = "" if value is None else str(value)
            if value == "":
                continue
            op = "fill"
        else:
            continue
        locators = _recorded_locators(ev, op)
        if not locators:
            continue
        step = {"action": "recorded", "op": op,
                "target": _clean(ev.get("label") or ev.get("placeholder") or ev.get("name")),
                "locators": locators}
        if op in ("fill", "select"):
            step["value"] = value
        if (out and out[-1].get("action") == "recorded" and out[-1].get("op") == op
                and _same_control(out[-1], locators)):
            if op in ("fill", "select"):
                out[-1]["value"] = value
            out[-1]["locators"] = locators
            continue
        out.append(step)
    return out


def record_raw(page_url: str, *, session_file: str | None = None, wait_ms: int = 60000,
               headed: bool = True) -> list[dict]:
    """有头浏览器录一次,返回原始交互事件(交给 events_to_recorded_steps 蒸馏)。"""
    storage = session_file if session_file and Path(session_file).exists() else None
    with open_session(SessionOptions(headless=not headed, storage_state=storage)) as session:
        page = session.page
        page.goto(page_url, wait_until="domcontentloaded")
        page.evaluate(RECORD_JS_V2)
        import sys as _sys
        if headed and _sys.stdin and _sys.stdin.isatty():
            notify("【录制】在页面上完成一次操作,完成后回终端按回车…")
            try:
                input()
            except EOFError:
                page.wait_for_timeout(wait_ms)
        else:
            page.wait_for_timeout(wait_ms)
        return page.evaluate("() => window.__ccRec || []")


def _safe_feature(feature: str) -> str:
    return re.sub(r"[^0-9A-Za-z_\-一-鿿]+", "_", _clean(feature)) or "flow"


def save_recorded(feature: str, steps: list[dict], *, page_url: str = "",
                  output_dir: str | Path | None = None, write_risk: bool = False) -> Path:
    """保存录制资产(schema_version + steps)到 output_dir,默认 knowledge_base/recorded/。"""
    base = Path(output_dir) if output_dir else (kb_dir() / "recorded")
    base.mkdir(parents=True, exist_ok=True)
    path = base / f"{_safe_feature(feature)}.json"
    path.write_text(json.dumps({
        "schema_version": RECORDED_SCHEMA_VERSION,
        "feature": feature,
        "page_url": page_url,
        "updated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "write_risk": bool(write_risk),
        "steps": list(steps or []),
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def load_recorded(path: str | Path) -> dict:
    """读取并校验录制资产;版本不符或结构损坏时明确报错,不静默回放。"""
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not isinstance(data.get("steps"), list):
        raise ValueError(f"录制资产格式不正确（缺 steps）：{path}")
    version = data.get("schema_version")
    if version != RECORDED_SCHEMA_VERSION:
        raise ValueError(f"不支持的录制 schema_version={version!r}"
                         f"（期望 {RECORDED_SCHEMA_VERSION}）：{path}")
    return data
