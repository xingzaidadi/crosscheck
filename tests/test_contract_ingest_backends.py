"""Python/Node 后端源码 → canonical 契约:FastAPI/Flask 路由、Pydantic 字段、
Express 路由注册与挂载前缀。"""
from __future__ import annotations

from core import contract_ingest as ci


def _endpoints(contract) -> dict[str, object]:
    return {f"{ep.http} {ep.path}": ep for ep in contract.endpoints}


def test_fastapi_routes_prefix_and_pydantic_fields(tmp_path):
    package = tmp_path / "svc"
    package.mkdir()
    (package / "app.py").write_text(
        """
from fastapi import APIRouter, FastAPI
from pydantic import BaseModel, Field

app = FastAPI()
router = APIRouter(prefix="/api/v1")


class ItemCreate(BaseModel):
    name: str = Field(max_length=20)
    amount: int


@router.get("/items/{item_id}")
async def get_item(item_id: int):
    ...


@router.post("/items")
def create_item(payload: ItemCreate):
    ...


app.include_router(router, prefix="/svc")


@app.delete("/items/{item_id}")
def delete_item(item_id: int):
    ...
""",
        encoding="utf-8",
    )
    contract = ci.ingest("python_http", str(package), site="svc")
    endpoints = _endpoints(contract)
    assert contract.source == "python_http"
    assert set(endpoints) == {
        "GET /svc/api/v1/items/{item_id}",
        "POST /svc/api/v1/items",
        "DELETE /items/{item_id}",
    }
    get_item = endpoints["GET /svc/api/v1/items/{item_id}"]
    assert get_item.method_name == "get_item"
    assert [(f.name, f.type, f.required) for f in get_item.fields] == [
        ("item_id", "integer", True)]
    create = endpoints["POST /svc/api/v1/items"]
    assert create.request_dto == "ItemCreate"
    fields = {f.name: f for f in create.fields}
    assert fields["amount"].required is True
    assert fields["name"].required is False
    assert [(r["ann"], r["arg"]) for r in fields["name"].rules] == [("Size", "max=20")]


def test_flask_blueprint_and_path_template(tmp_path):
    (tmp_path / "web.py").write_text(
        """
from flask import Blueprint, Flask

app = Flask(__name__)
bp = Blueprint("api", __name__, url_prefix="/api")


@bp.route("/orders/<int:order_id>", methods=["GET", "DELETE"])
def order_detail(order_id):
    ...


@app.route("/health")
def health():
    ...


app.register_blueprint(bp, url_prefix="/svc")
""",
        encoding="utf-8",
    )
    endpoints = _endpoints(ci.ingest("python_http", str(tmp_path)))
    assert set(endpoints) == {
        "GET /svc/api/orders/<int:order_id>",
        "DELETE /svc/api/orders/<int:order_id>",
        "GET /health",
    }
    order = endpoints["GET /svc/api/orders/<int:order_id>"]
    assert [(f.name, f.type, f.required) for f in order.fields] == [
        ("order_id", "integer", True)]


def test_dynamic_paths_and_broken_files_are_skipped(tmp_path):
    (tmp_path / "good.py").write_text(
        """
app = FastAPI()


@app.get("/ok")
def ok():
    ...
""",
        encoding="utf-8",
    )
    (tmp_path / "dynamic.py").write_text(
        """
PREFIX = "/api"


@app.get(PREFIX + "/items")
def items():
    ...


@app.get(f"{PREFIX}/raw")
def raw():
    ...
""",
        encoding="utf-8",
    )
    (tmp_path / "broken.py").write_text("def broken(:\n", encoding="utf-8")
    endpoints = _endpoints(ci.ingest("python_http", str(tmp_path)))
    # 变量拼接/f-string 路径解析不了就跳过;语法错误文件不影响其他文件。
    assert set(endpoints) == {"GET /ok"}


def test_python_contract_reaches_negative_drafts(tmp_path):
    (tmp_path / "api.py").write_text(
        """
from pydantic import BaseModel, Field

app = FastAPI()


class CreateReq(BaseModel):
    name: str = Field(max_length=10)
    amount: int


@app.post("/items")
def create(payload: CreateReq):
    ...
""",
        encoding="utf-8",
    )
    contract = ci.ingest("python_http", str(tmp_path), site="svc")
    drafts = ci.contract_to_drafts(contract)
    assert drafts["endpoint_count"] == 1
    # amount 必填(缺字段) + name 超长(Size)= 至少 2 条负例草稿。
    assert drafts["negative_count"] >= 2
    for spec in drafts["specs"]:
        assert spec["happy"]["verify_status"] == "draft"
        assert all(item["verify_status"] == "draft" for item in spec["negatives"])


def test_express_routes_and_mounted_prefix(tmp_path):
    (tmp_path / "routes.js").write_text(
        """
const express = require('express');
const router = express.Router();
const app = express();

app.use('/api', router);
router.get('/items/:id', getItem);
router.post("/items", createItem);
axios.get('/api/other');
app.get('env');
""",
        encoding="utf-8",
    )
    contract = ci.ingest("express", str(tmp_path), site="node")
    endpoints = _endpoints(contract)
    assert contract.source == "express"
    # axios 不是 Express 路由对象;app.get('env') 没有路径:都不能被当成路由。
    assert set(endpoints) == {"GET /api/items/:id", "POST /api/items"}
    assert endpoints["GET /api/items/:id"].method_name == "getItem"


def test_fastapi_api_route_method_list(tmp_path):
    (tmp_path / "multi.py").write_text(
        """
app = FastAPI()


@app.api_route("/items", methods=["GET", "POST"])
def items():
    ...
""",
        encoding="utf-8",
    )
    endpoints = _endpoints(ci.ingest("python_http", str(tmp_path)))
    assert set(endpoints) == {"GET /items", "POST /items"}
    assert {ep.method_name for ep in endpoints.values()} == {"items"}


def test_express_router_without_mount_uses_as_written(tmp_path):
    (tmp_path / "app.ts").write_text(
        """
import { Router } from 'express';
const api = Router();

api.delete('/items/:id', removeItem);
""",
        encoding="utf-8",
    )
    endpoints = _endpoints(ci.ingest("express", str(tmp_path)))
    assert set(endpoints) == {"DELETE /items/:id"}


def test_new_providers_are_registered():
    assert {"python_http", "express"} <= set(ci.providers())
