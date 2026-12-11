"""query_mapping 写入口 schema 校验:坏映射在加载期失败,不把注入带到 SQL。"""
import inspect
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.query_mapper import QueryMapper, validate_mapping  # noqa: E402

VALID = {
    "feature": "items",
    "table": "items",
    "table_alias": "i",
    "pk": "id",
    "fixed_where": "i.tenant_id = 1 AND i.delete_status = 0",
    "param_map": {
        "name": {"column": "i.name", "op": "like", "wrap": "%{v}%"},
        "status": {"column": "i.status", "op": "in"},
        "region": {"column": "_SKIP_"},
    },
    "joins": [{"table": "regions", "alias": "r", "type": "left join", "on": "i.region_id = r.id"}],
}


def test_valid_mapping_passes_and_builds():
    validate_mapping(VALID)
    mapper = QueryMapper(VALID)
    where = mapper.build_where({"name": "abc", "status": ["a", "b"], "region": 1})
    assert "i.name LIKE :p0" in where.sql
    assert "i.status IN (:p1, :p2)" in where.sql
    assert where.params == {"p0": "%abc%", "p1": "a", "p2": "b"}
    assert "LEFT JOIN regions r ON" in mapper.from_clause


def test_validate_mapping_is_exposed_for_writers():
    assert callable(validate_mapping)
    assert "mapping" in inspect.signature(validate_mapping).parameters


@pytest.mark.parametrize("mutate,label", [
    (lambda m: m.update(param_map={"x": {"column": "c; DROP TABLE t"}}), "column"),
    (lambda m: m.update(param_map={"x": {"column": "a b"}}), "column"),
    (lambda m: m.update(param_map={"x": {"column": ""}}), "缺少 column"),
    (lambda m: m.update(param_map={"x": {"column": "c", "op": "regex"}}), "不支持的 op"),
    (lambda m: m.update(param_map={"x": {"column": "c", "op": "like", "wrap": "%v%"}}), "wrap"),
    (lambda m: m.update(param_map={"x": "oops"}), "必须是 dict"),
    (lambda m: m.update(param_map={"x": {"column": "c", "enum_translation": ["a"]}}), "enum_translation"),
    (lambda m: m.update(fixed_where="1=1; DROP TABLE t"), "fixed_where"),
    (lambda m: m.update(fixed_where="(tenant = 1"), "括号"),
    (lambda m: m.update(fixed_where="1=1 -- ignore"), "fixed_where"),
    (lambda m: m.update(joins=[{"table": "j", "on": "1=1; DELETE FROM x"}]), "不允许的 SQL 片段"),
    (lambda m: m.update(joins=[{"table": "j", "on": "1=1", "type": "CROSS APPLY"}]), "type"),
    (lambda m: m.update(joins="nope"), "joins 必须是 list"),
])
def test_invalid_mapping_rejected_at_load(mutate, label):
    mapping = {**VALID, "param_map": dict(VALID["param_map"]), "joins": list(VALID["joins"])}
    mutate(mapping)
    with pytest.raises(ValueError, match=label):
        QueryMapper(mapping)


def test_fragment_words_do_not_false_positive():
    # 列名里的 update_time / delete_status 不应被当成 SQL 关键字。
    validate_mapping({"table": "t", "pk": "id",
                      "fixed_where": "t.delete_status = 0 AND t.update_time IS NOT NULL"})
