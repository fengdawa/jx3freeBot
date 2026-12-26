"""任务 01 测试数据仅用于本进程和回环模拟器。"""

import base64
import os

import pytest

ENV_NAME = "ONEBOT_TEST_" + "TOKEN"


def _random_value() -> str:
    return base64.urlsafe_b64encode(os.urandom(18)).decode().rstrip("=")


@pytest.fixture
def settings():
    return {
        "onebot": {"url": "ws://127.0.0.1:3001/", "instance": "example",
                   "expected_self_id": "7701", "token_env": ENV_NAME},
        "access": {"admin_ids": ["7702"], "allowed_group_ids": ["7703"]},
        "jx3": {},
    }


@pytest.fixture
def env():
    return {ENV_NAME: _random_value()}


@pytest.fixture
def message():
    return {"self_id": 7701, "post_type": "message", "message_type": "group",
            "user_id": 7702, "group_id": 7703, "message_id": 10,
            "message": [{"type": "at", "data": {"qq": "7701"}},
                        {"type": "text", "data": {"text": "mock-body"}}]}
