"""在临时目录中仅放独立包，实际启动模块并检查退出状态。"""

import asyncio
import os
from pathlib import Path
import shutil
import sys

from .mock_onebot import MockOneBot


def test_clean_module_start_and_stop(tmp_path, env):
    package = Path(__file__).resolve().parents[3] / "jx3_bot"
    shutil.copytree(package, tmp_path / "jx3_bot",
                    ignore=shutil.ignore_patterns("tests", "__pycache__", "deploy", "*.db", "logs"))
    token = env["ONEBOT_TEST_TOKEN"]
    child_env = dict(os.environ, **env, JX3_DATA_DIR=str(tmp_path / "state"))
    child_env.pop("PYTHONPATH", None)

    async def launch(*options):
        return await asyncio.create_subprocess_exec(
            sys.executable, "-s", "-B", "-X", "utf8", "-W", "error", "-m", "jx3_bot", *options,
            cwd=tmp_path, env=child_env, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
        )

    async def exercise():
        async with asyncio.timeout(15), MockOneBot(token) as server:
            config = tmp_path / "config.toml"
            config.write_text(f"""
[onebot]
url = "{server.url}"
token_env = "ONEBOT_TEST_TOKEN"
instance = "offline"
expected_self_id = "7701"
[access]
admin_ids = ["7702"]
allowed_group_ids = ["7703"]
""", encoding="utf-8")
            check = await launch("--check")
            output, _ = await check.communicate()
            assert check.returncode == 0 and server.handshakes == 0, output
            service = await launch()
            try:
                ws, login = await server.logins.get()
                assert login["action"] == "get_login_info"
                # 模拟端主动终止授权，让 CLI 走完整的停止流程。
                await ws.close(code=1008, reason="private-test-reason")
                output, _ = await service.communicate()
            finally:
                if service.returncode is None:
                    service.kill()
                    await service.wait()
            assert service.returncode == 3, output
            assert server.handshakes == 1 and server.actions.empty()
            logs = b"".join(p.read_bytes() for p in tmp_path.rglob("*.jsonl"))
            for hidden in (token, "Authorization", "private-test-reason", "7701",
                           "7702", "7703", "Traceback", "ResourceWarning", "Task was destroyed"):
                assert hidden.encode() not in output + logs
    asyncio.run(exercise())
