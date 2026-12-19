# -*- coding: utf-8 -*-
"""Tasks router migration contract (R1, audit 09 item 6).

Background-task and stream-control endpoints moved from server.py to
py/routers/tasks.py. S394: /v1 now requires Bearer <session token> by
default — requests carry it. Deep resume/cancel behaviour is already
covered by test_contract_sse (runs through these routes end-to-end);
here we pin route presence, model validation and the unknown-id guard
paths.
"""
import requests

from test_token import tok


class TestTasksRouterContract:
    def test_tasks_list_answers(self, sap):
        r = requests.get(f"{sap}/v1/tasks/list",
                         headers={"Authorization": f"Bearer {tok(sap)}"}, timeout=10)
        assert r.status_code == 200

    def test_moved_models_still_validate(self, sap):
        h = {"Authorization": f"Bearer {tok(sap)}"}
        r = requests.post(f"{sap}/v1/tasks/create", json={}, headers=h, timeout=10)
        assert r.status_code == 422
        r = requests.post(f"{sap}/v1/chat/resume", json={}, headers=h, timeout=10)
        assert r.status_code == 422

    def test_unknown_id_guards(self, sap):
        h = {"Authorization": f"Bearer {tok(sap)}"}
        r = requests.post(f"{sap}/v1/tasks/cancel/nope", headers=h, timeout=10)
        assert r.status_code < 500 and r.status_code != 401
        r = requests.delete(f"{sap}/v1/tasks/nope", headers=h, timeout=10)
        assert r.status_code < 500 and r.status_code != 401
        assert not (r.status_code == 404 and r.json().get("detail") == "Not Found")
        r = requests.post(f"{sap}/v1/streams/cancel/nope", headers=h, timeout=10)
        assert r.status_code < 500 and r.status_code != 401
        assert not (r.status_code == 404 and r.json().get("detail") == "Not Found")

    def test_v1_tasks_reject_without_token(self, sap):
        # S394：免 token 后台子代理创建（曾=无鉴权代码执行）必须 401
        r = requests.post(f"{sap}/v1/tasks/create",
                          json={"prompt": "x", "agent": "default"}, timeout=10)
        assert r.status_code == 401
