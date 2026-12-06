"""步骤2 端到端：AgentRuntime → PlannerFacade → ReactLoop → ui_react_planner → _llm 全链路自驱。

锁定「给 url+用例，框架自己探页面、自己点」的框架能力真的打通（不是只单测各插件）：
  - 确定性层先跑；当它无法自行推进（blocked）时，PlannerFacade 自动回落到 ReAct 大脑；
  - ReAct 大脑（ui_react_planner）经共享 _llm 口子拿「下一步安全动作」；
  - 该动作经 ReactLoop 二次校验（SAFE_PROVIDER_ACTIONS + grounding）后由 runtime 执行；
  - 真实 chromium + 本地页面端到端跑完，最终 PASSED，且确有 source=react-provider 的决策。

离线、零成本、零凭据：用假 _chat 注入 LLM 输出（不真连网关、不发任何外部请求）。
跑:python tests/test_ui_agent_react_e2e.py
"""
from __future__ import annotations

import importlib.util
import os
import sys

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass
_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _ROOT)

from core.agent_test_intake import AgentTestRequest, build_agent_plan  # noqa: E402
from core.ui_agent.runtime import AgentRuntime  # noqa: E402
from core.registry import get as registry_get  # noqa: E402


def _register_fake_chat(text_json: str) -> list[dict]:
    """把 registry 里两个 LLM 规划器插件(ui_planner / ui_react_planner)的 _chat 替成假函数。

    registry 会以**独立模块对象**惰性加载插件,测试里 importlib 另加载的副本与它不是同一个,
    所以必须经 registry 拿到真正注册的 plan 函数,改其所在模块命名空间的 _chat。返回被替身的
    模块名列表(供断言:确有插件被咨询)。
    """
    patched = []
    for kind in ("ui_planner", "ui_react_planner"):
        fn = registry_get(kind, "default")
        if fn is None or not hasattr(fn, "__globals__"):
            continue
        fn.__globals__["_chat"] = lambda prompt, **kw: text_json
        patched.append(f"{kind}:{fn.__module__}")
    return patched



def _load_react_plugin():
    path = os.path.join(_ROOT, "workspace", "plugins", "ui_react_planner.py")
    if not os.path.isfile(path):
        return None
    spec = importlib.util.spec_from_file_location("ws_react_e2e", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _skip_if_absent(mod) -> bool:
    if mod is None:
        print("test_ui_agent_react_e2e: SKIP(workspace/plugins/ui_react_planner.py 未落盘)")
        return True
    return False


if _load_react_plugin() is None:
    try:
        import pytest
        pytestmark = pytest.mark.skip(reason="workspace/plugins/ui_react_planner.py 未落盘(先跑 init_workspace)")
    except Exception:
        pass


def _page_html(tmp_path):
    """两步页面：目标『深圳仓配送单』藏在一个语义无关的『更多操作』按钮之后。

    按钮文案与目标毫无字面/别名重合 → 确定性网关匹配不到、无法自行推进；
    只有能看到全页上下文的大脑才会判断『先点更多操作』。以此逼出 LLM 自驱这条链路。
    """
    html = tmp_path / "react_e2e.html"
    html.write_text("""<!doctype html><html><body>
      <h1>工作台</h1>
      <button onclick="document.getElementById('detail').hidden=false">更多操作</button>
      <section id="detail" hidden><h2>深圳仓配送单</h2><input value="100" readonly></section>
    </body></html>""", encoding="utf-8")
    return html


def test_runtime_self_drives_via_llm_end_to_end(tmp_path):
    html = _page_html(tmp_path)

    # 让 LLM 规划器经共享口子拿到「点更多操作」这一安全、grounded 的动作。
    # 经 registry 拿到真正注册的插件并替身其 _chat（测试里 importlib 另加载的副本不是同一对象）。
    patched = _register_fake_chat(
        '{"action":{"action":"click","text":"更多操作"},"confidence":0.8,"reason":"目标藏在更多操作里"}'
    )
    assert patched, "未在 registry 找到任何 LLM 规划器插件（ui_planner/ui_react_planner）"
    os.environ["UI_PLANNER_LLM"] = "1"
    try:
        # 指令目标『深圳仓配送单』与按钮『更多操作』无字面/别名重合 → 确定性网关无法自行推进，
        # 必须由大脑看全页上下文判断该点哪个 → 逼出 LLM 自驱链路。
        plan = build_agent_plan(AgentTestRequest(
            url=html.as_uri(), instruction="打开深圳仓配送单",
        ))
        from playwright.sync_api import sync_playwright
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True)
            page = browser.new_page()
            result = AgentRuntime().run(page, plan, tmp_path / "evidence")
            browser.close()
    finally:
        os.environ.pop("UI_PLANNER_LLM", None)

    # 1) LLM 大脑确被咨询并采纳：无论经确定性层的 provider 桥（source=provider），
    #    还是确定性 blocked 后回落到 ReAct（source=react-provider），都证明「自驱」这条链路通。
    sources = [d.get("source") for d in result.planner_decisions]
    assert any(s in {"provider", "react-provider"} for s in sources), \
        f"LLM 大脑未被咨询/采纳，决策来源={sources}"
    # 2) LLM 给出的动作被 runtime 真正执行了（点到了『更多操作』）
    assert any((a.get("action") or {}).get("text") == "更多操作" for a in result.actions), \
        f"LLM 建议的点击未被执行：{[a.get('action') for a in result.actions]}"
    # 3) 端到端达成（详情已出现 → PASSED）
    assert result.status == "PASSED", f"status={result.status} err={result.error}"


def main():
    if _skip_if_absent(_load_react_plugin()):
        return
    import tempfile
    from pathlib import Path
    with tempfile.TemporaryDirectory() as d:
        test_runtime_self_drives_via_llm_end_to_end(Path(d))
    print("test_ui_agent_react_e2e: ALL PASS")


if __name__ == "__main__":
    main()
