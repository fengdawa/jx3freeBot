"""python -m jx3_bot 入口。"""
from __future__ import annotations

import argparse
import asyncio
import logging
from pathlib import Path
import signal

from .bot import IndependentBot
from .config import ConfigError, load_config
from .onebot import AuthenticationError
from .persistence import StateBusy


async def _serve(bot: IndependentBot) -> None:
    try:
        asyncio.get_running_loop().add_signal_handler(signal.SIGTERM, asyncio.current_task().cancel)
    except NotImplementedError:  # Windows 控制台由 asyncio.run 处理 Ctrl+C
        pass
    await bot.run()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="剑三助手 LLBot 独立版")
    parser.add_argument("--config", default="config.toml", type=Path, help="TOML 配置文件")
    parser.add_argument("--check", action="store_true", help="只校验配置，不连接 LLBot")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    try:
        if args.check:
            load_config(args.config)
            print("配置校验通过")
            return 0
        bot = IndependentBot.from_file(args.config)
    except ConfigError as exc:
        print(f"配置错误: {exc}")
        return 2
    try:
        asyncio.run(_serve(bot))
    except AuthenticationError:
        logging.error("OneBot 鉴权失败或账号不匹配，停止接单")
        return 3
    except StateBusy:
        logging.error("状态目录已占用或不支持文件锁，停止启动")
        return 4
    except (KeyboardInterrupt, asyncio.CancelledError):
        return 0
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
