"""Copy only the independent code and query tests to a clean offline process."""

from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory


def run_tests():
    import importlib.util
    import platform

    import httpx
    import pytest

    sys.path.insert(0, str(Path.cwd()))
    for name in ("astrbot", "旧插件"):
        if importlib.util.find_spec(name) is not None:
            raise RuntimeError(f"unexpected dependency: {name}")

    attempts = []

    def audit(event, args):
        if event in {"socket.getaddrinfo", "socket.gethostbyname", "socket.connect", "socket.sendto"}:
            # Windows uses a loopback socket pair internally for asyncio.
            if event == "socket.connect" and args[1][0] in ("127.0.0.1", "::1"):
                return
            attempts.append(event)
            raise AssertionError("External network disabled in query tests")

    sys.addaudithook(audit)
    import jx3_bot
    print(f"jx3_bot {jx3_bot.__version__} | {platform.system()} | Python {platform.python_version()}"
          f" | httpx {httpx.__version__} | pytest {pytest.__version__}", flush=True)
    print("旧宿主 and previous plugin absent. Temporary SQLite and mocked HTTP/OneBot.", flush=True)
    result = pytest.main(["--disable-plugin-autoload", "--no-header", "-p", "no:cacheprovider", "--tb=short",
                          "-v", "tests/queries"])
    print(f"External network attempts: {len(attempts)}")
    return result or int(bool(attempts))


def main():
    root = Path(__file__).resolve().parents[2]
    with TemporaryDirectory(prefix="jx3-queries-") as directory:
        stage = Path(directory)
        for pattern in ("jx3_bot/*.py", "jx3_bot/providers/*.py", "jx3_bot/config.example.toml", "config.example.toml",
                        "tests/queries/*.py", "tests/queries/fixtures/*.json"):
            for source in root.glob(pattern):
                dest = stage / source.relative_to(root)
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(source, dest)
        return subprocess.run([sys.executable, "-I", "-B", "-X", "utf8", "-W", "error",
                               "tests/queries/run_isolated.py", "--child"], cwd=stage).returncode


if __name__ == "__main__":
    raise SystemExit(run_tests() if sys.argv[1:] == ["--child"] else main())
