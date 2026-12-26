"""独立服务与离线迁移共用的数据目录和进程锁。"""

from contextlib import contextmanager
import os
from pathlib import Path
from typing import Iterator


class StateBusy(RuntimeError):
    """同一状态目录不得同时运行服务或执行迁移。"""


def platform_id(instance: str, self_id: str) -> str:
    # 配置限定了实例名字符集，禁止冒号，账号在连接握手时核对。
    return f"{instance}:{self_id}"


@contextmanager
def exclusive_state(directory: Path) -> Iterator[Path]:
    """内核锁在异常退出时自动释放。保留锁文件，防止重建产生两把锁。"""
    directory.mkdir(parents=True, mode=0o700, exist_ok=True)
    with (directory / ".jx3-bot.lock").open("a+b") as lock:
        try:
            if os.name == "nt":
                import msvcrt
                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise StateBusy("状态目录已占用或不支持文件锁") from exc
        yield directory / "state.db"
