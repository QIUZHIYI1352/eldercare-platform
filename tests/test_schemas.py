"""请求模型（backend.schemas）与校验错误出口（backend.validation）的测试。

覆盖三层：
1. 模型层：字段校验器是否按预期接受/拒绝（不依赖 app）。
2. 出口层：ValidationError → 400 + 中文 detail（不依赖 app，直接调 handler）。
3. 接口层：真实路由的校验失败响应与旧手写校验**语义对齐**。
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest
from pydantic import ValidationError

from backend.schemas import actions as act_s
from backend.schemas import assessment as asm_s
from backend.schemas import auth as auth_s
from backend.schemas import classes as cls_s
from backend.schemas import dashboard as dash_s
from backend.schemas import monitoring as mon_s
from backend.schemas import tasks as task_s
from backend.schemas import training as train_s


# ------------------------------------------------------------ 1. 模型层

class TestRegisterRequest:
    def test_minimal_ok(self):
        m = auth_s.RegisterRequest(username="abcd", password="123456")
        assert m.username == "abcd"
        # 旧代码默认角色是养老护理员
        assert m.role == "elderly_caregiver"

    def test_strips_whitespace(self):
        m = auth_s.RegisterRequest(username="  abcd  ", password="123456")
        assert m.username == "abcd"

    @pytest.mark.parametrize("username", ["ab", "a" * 65])
    def test_username_length_rejected(self, username):
        with pytest.raises(ValidationError):
            auth_s.RegisterRequest(username=username, password="123456")

    def test_username_with_space_rejected(self):
        with pytest.raises(ValidationError):
            auth_s.RegisterRequest(username="a bcd", password="123456")

    def test_short_password_rejected(self):
        with pytest.raises(ValidationError):
            auth_s.RegisterRequest(username="abcd", password="123")

    def test_admin_self_registration_rejected(self):
        """开放注册禁止自助开管理员号——这是安全边界，不能松。"""
        with pytest.raises(ValidationError):
            auth_s.RegisterRequest(username="abcd", password="123456", role="admin")

    def test_business_role_self_registration_allowed(self):
        m = auth_s.RegisterRequest(username="abcd", password="123456",
                                   role="nursing_student")
        assert m.role == "nursing_student"

    def test_only_student_roles_can_self_register(self):
        """公开注册只开放学员角色，教师账号需由管理员创建。"""
        from backend.roles import STUDENT_ROLES
        from config import ROLES
        for role in STUDENT_ROLES:
            m = auth_s.RegisterRequest(username="abcd", password="123456", role=role)
            assert m.role == role
        for role in set(ROLES) - set(STUDENT_ROLES):
            with pytest.raises(ValidationError):
                auth_s.RegisterRequest(username="abcd", password="123456", role=role)

    def test_long_phone_rejected(self):
        with pytest.raises(ValidationError):
            auth_s.RegisterRequest(username="abcd", password="123456", phone="1" * 33)

    def test_extra_fields_ignored(self):
        """前端回填时可能把整行原样 POST 回来，含 id/created_at 等。"""
        m = auth_s.RegisterRequest(username="abcd", password="123456",
                                   id="user_1", created_at="2026-01-01")
        assert not hasattr(m, "id")


class TestActionPayload:
    def test_rule_requires_conditions(self):
        with pytest.raises(ValidationError):
            act_s.ActionPayload(name="x", template_type="rule")

    def test_rule_with_condition_ok(self):
        m = act_s.ActionPayload(name="x", template_type="rule",
                                conditions=[{"joint": "head_height"}])
        assert m.resolved_template_type == "rule"
        assert m.conditions[0].joint == "head_height"

    def test_unknown_joint_rejected(self):
        with pytest.raises(ValidationError):
            act_s.ActionPayload(name="x", template_type="rule",
                                conditions=[{"joint": "bogus_joint"}])

    def test_all_declared_joints_accepted(self):
        """JOINT_FIELDS 里每个 key 都要能写进规则（防止两处特征集漂移）。"""
        for key in act_s.VALID_JOINT_KEYS:
            act_s.ActionPayload(name="x", template_type="rule",
                                conditions=[{"joint": key}])

    def test_sequence_requires_two_vectors(self):
        with pytest.raises(ValidationError):
            act_s.ActionPayload(name="x", template_type="sequence",
                                template_data={"vectors": [[1, 2]]})

    def test_sequence_fills_defaults(self):
        m = act_s.ActionPayload(name="x", template_type="sequence",
                                template_data={"vectors": [[1, 2], [3, 4]]})
        assert m.template_data["threshold"] == 8.0
        assert m.template_data["frames"] == 2

    def test_duration_must_be_positive(self):
        """旧代码漏了这个校验：duration<=0 会让持续判定永远不成立。"""
        with pytest.raises(ValidationError):
            act_s.ActionPayload(name="x", duration=0)

    def test_default_template_type_is_rule(self):
        m = act_s.ActionPayload(name="x", conditions=[{"joint": "body_height"}])
        assert m.resolved_template_type == "rule"


class TestTaskPayloads:
    def test_create_requires_deadline(self):
        with pytest.raises(ValidationError):
            task_s.TaskCreate(class_id="c", process_id="p", title="t", deadline=0)

    def test_create_requires_title(self):
        with pytest.raises(ValidationError):
            task_s.TaskCreate(class_id="c", process_id="p", title="", deadline=1)

    def test_update_rejects_bad_status(self):
        with pytest.raises(ValidationError):
            task_s.TaskUpdate(status="whatever")

    def test_update_allows_blank_status(self):
        """空 status = 不修改，由路由层回填原值。"""
        assert task_s.TaskUpdate(status="").status == ""


class TestThresholdsUpdate:
    def test_provided_only_lists_sent_fields(self):
        assert dash_s.ThresholdsUpdate(step_warn=20).provided() == {"step_warn": 20}

    def test_partial_update_ok(self):
        m = dash_s.ThresholdsUpdate(step_warn=10, off=3)
        assert m.provided() == {"step_warn": 10, "off": 3}

    @pytest.mark.parametrize("kw", [{"step_warn": -1}, {"step_crit": 0},
                                    {"off": 99999}])
    def test_out_of_range_rejected(self, kw):
        """旧代码没校验阈值范围，误填 -1 会让看板瞬间刷满预警。"""
        with pytest.raises(ValidationError):
            dash_s.ThresholdsUpdate(**kw)

    def test_empty_payload_is_noop(self):
        assert dash_s.ThresholdsUpdate().provided() == {}


class TestOtherPayloads:
    def test_add_members_dedupes_and_strips(self):
        m = cls_s.AddMembersRequest(usernames=[" a ", "a", "", "  ", "b"])
        assert m.cleaned == ["a", "b"]

    def test_segments_changes_indexed_by_order(self):
        m = asm_s.SegmentsUpdate(segments=[
            {"order": 1, "start_ts": 0.5, "end_ts": 1.5},
            {"order": 3, "start_ts": 2.0, "end_ts": 3.0},
        ])
        assert set(m.changes) == {1, 3}
        assert m.changes[1].start_ts == 0.5

    def test_segment_negative_order_rejected(self):
        with pytest.raises(ValidationError):
            asm_s.SegmentsUpdate(segments=[{"order": -1, "start_ts": 0, "end_ts": 1}])

    def test_monitor_session_requires_process(self):
        with pytest.raises(ValidationError):
            mon_s.MonitorSessionStart(process_id="")

    def test_training_score_clamped(self):
        assert train_s.TrainingRecordCreate(score=150).score_on_hundred == 100.0
        assert train_s.TrainingRecordCreate(score=-5).score_on_hundred == 0.0
        assert train_s.TrainingRecordCreate(score=88).score_on_hundred == 88.0


# ------------------------------------------------------------ 2. 出口层

class TestValidationErrorRendering:
    """直接调用 handler，确认渲染结果与旧手写 400 的文案风格一致。"""

    @staticmethod
    def _render(model, payload):
        from backend.validation import validation_error_handler
        import asyncio
        import json
        try:
            model(**payload)
        except ValidationError as e:
            coro = validation_error_handler(None, e)
            resp = asyncio.run(coro)
            return resp.status_code, json.loads(resp.body)["detail"]
        raise AssertionError("payload 未触发校验错误")

    def test_written_chinese_message_is_preserved(self):
        code, detail = self._render(auth_s.RegisterRequest,
                                    {"username": "a bcd", "password": "123456"})
        assert code == 400
        assert "用户名不能包含空格" in detail

    def test_builtin_constraint_gets_chinese_hint(self):
        code, detail = self._render(auth_s.RegisterRequest,
                                    {"username": "ab", "password": "123456"})
        assert code == 400
        assert detail == "用户名至少 3 位"

    def test_multiple_errors_joined(self):
        code, detail = self._render(auth_s.RegisterRequest, {})
        assert code == 400
        assert "；" in detail

    def test_never_returns_english_pydantic_template(self):
        """核心回归：不能把 Pydantic 的英文模板直接吐给前端。"""
        code, detail = self._render(auth_s.RegisterRequest,
                                    {"username": "ab", "password": "123456"})
        assert "should have at least" not in detail
        assert "Value error" not in detail


# ------------------------------------------------------------ 3. 接口层
#
# S8 的关键风险：FastAPI 默认把校验失败渲染成 422 + 英文错误数组，而前端读的是
# 扁平的中文 detail。这一层就是钉住「换模型之后对外契约没变」。

ENG_MARKERS = ("should have", "field required", "Input should",
               "Value error", "type=")


def _assert_chinese_400(r):
    assert r.status_code == 400, f"期望 400，实际 {r.status_code}: {r.text}"
    detail = r.json()["detail"]
    assert isinstance(detail, str), f"detail 应为字符串，实际 {type(detail)}"
    for m in ENG_MARKERS:
        assert m not in detail, f"detail 出现英文模板残留 {m!r}: {detail}"
    return detail


class TestEndpointValidation:
    """真实路由的校验失败必须仍是 400 + 中文 detail。"""

    def test_register_short_username(self, client):
        detail = _assert_chinese_400(
            client.post("/api/auth/register",
                        json={"username": "ab", "password": "123456"}))
        assert "用户名" in detail

    def test_register_short_password(self, client):
        detail = _assert_chinese_400(
            client.post("/api/auth/register",
                        json={"username": "newuser", "password": "123"}))
        assert "密码" in detail

    def test_register_username_with_space(self, client):
        detail = _assert_chinese_400(
            client.post("/api/auth/register",
                        json={"username": "a bcd", "password": "123456"}))
        assert "空格" in detail

    def test_register_admin_role_refused(self, client):
        detail = _assert_chinese_400(
            client.post("/api/auth/register",
                        json={"username": "hacker", "password": "123456",
                              "role": "admin"}))
        assert "角色" in detail

    def test_register_missing_fields(self, client):
        detail = _assert_chinese_400(client.post("/api/auth/register", json={}))
        assert "必填" in detail

    def test_login_missing_fields_is_400_not_401(self, client):
        """形状不对是 400；形状对但认证失败才是 401。两者不能混。"""
        _assert_chinese_400(client.post("/api/auth/login", json={}))
        r = client.post("/api/auth/login", json={"username": "nobody", "password": "x"})
        assert r.status_code == 401

    def test_login_empty_strings_still_401(self, client):
        """空串是「形状合法但认证失败」，与旧代码一致（走 401 而非 400）。"""
        r = client.post("/api/auth/login", json={"username": "", "password": ""})
        assert r.status_code == 401

    def test_extra_fields_accepted(self, client):
        """前端回填会把整行 POST 回来，多余字段必须被忽略而非拒绝。"""
        r = client.post("/api/auth/register",
                        json={"username": "extrauser", "password": "123456",
                              "id": "user_x", "created_at": 123, "junk": [1, 2]})
        assert r.status_code == 200, r.text

    def test_create_class_requires_name(self, client):
        from tests.conftest import as_teacher
        h = as_teacher(client)
        detail = _assert_chinese_400(
            client.post("/api/classes", json={"name": ""}, headers=h))
        assert "长度不足" in detail or "name" in detail

    def test_create_action_rule_without_conditions(self, client):
        from tests.conftest import as_teacher
        h = as_teacher(client)
        detail = _assert_chinese_400(
            client.post("/api/actions",
                        json={"name": "抬手", "template_type": "rule"}, headers=h))
        assert "条件" in detail

    def test_create_action_unknown_joint(self, client):
        from tests.conftest import as_teacher
        h = as_teacher(client)
        detail = _assert_chinese_400(
            client.post("/api/actions",
                        json={"name": "抬手", "template_type": "rule",
                              "conditions": [{"joint": "not_a_joint"}]}, headers=h))
        assert "关节特征" in detail

    def test_unknown_joint_message_is_accepted_as_business_400(self, client):
        """语义断言：'未知关节特征' 是业务校验文案，必须原样透出，不带字段前缀污染。"""
        from tests.conftest import as_teacher
        h = as_teacher(client)
        detail = _assert_chinese_400(
            client.post("/api/actions",
                        json={"name": "抬手", "template_type": "rule",
                              "conditions": [{"joint": "not_a_joint"}]}, headers=h))
        assert "not_a_joint" in detail

    def test_create_task_requires_deadline(self, client):
        from tests.conftest import as_teacher
        h = as_teacher(client)
        _assert_chinese_400(
            client.post("/api/tasks",
                        json={"class_id": "c1", "process_id": "p1",
                              "title": "任务", "deadline": 0}, headers=h))

    def test_update_thresholds_rejects_negative(self, client):
        from tests.conftest import as_teacher
        h = as_teacher(client)
        detail = _assert_chinese_400(
            client.put("/api/dashboard/thresholds",
                       json={"step_warn": -1}, headers=h))
        assert "step_warn" in detail

    def test_update_thresholds_partial_ok(self, client):
        from tests.conftest import as_teacher
        h = as_teacher(client)
        r = client.put("/api/dashboard/thresholds",
                       json={"step_warn": 25}, headers=h)
        assert r.status_code == 200
        assert r.json()["step_warn"] == 25


class TestFrontendContractCompatibility:
    """钉住「为什么必须有 backend/validation.py」这件事本身。

    frontend/js/app.js:18 的写法是：
        if (!res.ok) throw new Error(data.detail || "请求失败");

    它**要求 detail 是字符串**。FastAPI 对校验失败的默认响应是
    422 + `detail: [ {...}, ... ]`（数组），`new Error(数组)` 会得到
    "[object Object]" —— 界面上每条校验错误都会退化成这个。
    这两条测试就是防止有人「顺手删掉看起来多余的 handler」。
    """

    def test_default_fastapi_would_break_the_frontend(self):
        """对照组：不装 handler 时，detail 是数组（即前端拿不到可读信息）。"""
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from backend.schemas.auth import RegisterRequest

        bare = FastAPI()

        @bare.post("/r")
        def _r(p: RegisterRequest):
            return {"ok": True}

        resp = TestClient(bare).post(
            "/r", json={"username": "ab", "password": "123456"})
        assert resp.status_code == 422
        assert isinstance(resp.json()["detail"], list), \
            "Pydantic 默认行为变了：detail 不再是数组，本组测试的前提需重新评估"

    def test_real_app_detail_is_always_a_string(self, client):
        """真实 app：任何校验失败，detail 都必须是字符串。"""
        bodies = [{}, {"username": "ab"}, {"username": "a bcd", "password": "123456"}]
        for b in bodies:
            r = client.post("/api/auth/register", json=b)
            assert r.status_code == 400, (b, r.status_code)
            assert isinstance(r.json()["detail"], str), (b, r.json())

    def test_no_endpoint_returns_422(self, client):
        """全项目不应出现 422——422 意味着绕过了统一出口。"""
        probes = [
            ("post", "/api/auth/login", {"x": 1}),
            ("post", "/api/auth/register", {"username": 123}),
            ("post", "/api/actions", {"name": None}),
        ]
        for method, url, body in probes:
            r = getattr(client, method)(url, json=body)
            assert r.status_code != 422, f"{method} {url} 返回了 422: {r.text}"


