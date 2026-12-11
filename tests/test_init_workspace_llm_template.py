"""init_workspace 把共享 _llm 口子模板装进 workspace/plugins 的回归测试。

锁死可复现性契约:workspace/plugins/_llm.py 是部署本地文件(被 .gitignore),
于是「换其他模型 key / 厂商只改 env」这层能力本身,必须由**已跟踪的模板**
templates/_llm.example.py 经 init_workspace 落成 workspace/plugins/_llm.py,
新克隆方能 `python scripts/init_workspace.py <ws>` 一键具备,而不是丢失。

验证点:
  1. init_workspace 后 workspace/plugins/_llm.py 存在。
  2. 其内容即模板内容(忠实落盘,不篡改)。
  3. 该文件以下划线开头 → registry 惰性加载会跳过它(不被当插件注册),
     但同目录插件可直接 import——即「口子」的加载语义不被破坏。

跑:python tests/test_init_workspace_llm_template.py
"""
from __future__ import annotations

import os
import sys
import tempfile

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass
_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _ROOT)

from scripts.init_workspace import init_workspace  # noqa: E402


def test_init_workspace_lands_shared_llm_plugin():
    with tempfile.TemporaryDirectory() as tmp:
        ws = os.path.join(tmp, "ws")
        init_workspace(__import__("pathlib").Path(ws))
        landed = os.path.join(ws, "plugins", "_llm.py")
        assert os.path.isfile(landed), "init_workspace 必须落下 workspace/plugins/_llm.py"
        got = open(landed, encoding="utf-8").read()
        tmpl = open(os.path.join(_ROOT, "templates", "_llm.example.py"), encoding="utf-8").read()
        assert got == tmpl, "落盘内容须与已跟踪模板一致(忠实复制,不篡改)"
        assert os.path.basename(landed).startswith("_"), \
            "下划线开头:registry 不把它当插件注册,但同目录插件可 import"


def main():
    test_init_workspace_lands_shared_llm_plugin()
    print("test_init_workspace_llm_template: ALL PASS")


if __name__ == "__main__":
    main()
