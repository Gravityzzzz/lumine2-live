"""Entry point: start the agent thread and the overlay server in one process."""

from __future__ import annotations

import argparse
import signal
import sys


def _install_shutdown_signals() -> None:
    """把 SIGTERM / SIGBREAK 变成 SystemExit，好让下面的 finally 走到 agent.stop()。

    Python 默认的 SIGTERM 处理是直接终止进程，finally 不会执行 —— 于是
    _release_all() 从不运行，按住的键会永久留在系统里。实测后果：agent 被
    kill 之后角色一直对着墙走，直到手动按一下 W。
    """

    def _raise(signum, _frame):
        raise SystemExit(128 + int(signum))

    for name in ("SIGTERM", "SIGBREAK", "SIGINT"):
        sig = getattr(signal, name, None)
        if sig is None:
            continue
        try:
            signal.signal(sig, _raise)
        except (ValueError, OSError):
            pass        # 非主线程或平台不支持，忽略

from .agent import Agent
from .config import Config
from .server import Hub, serve


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Lumine2 live rig")
    parser.add_argument("--config", default=None, help="path to config.json")
    parser.add_argument("--no-agent", action="store_true", help="serve the overlay only")
    parser.add_argument("--no-server", action="store_true", help="run the agent headless")
    parser.add_argument("--port", type=int, default=None, help="override the overlay port")
    parser.add_argument("--dry-run", action="store_true", help="never inject real input")
    args = parser.parse_args(argv)

    cfg = Config.load(args.config)
    if args.dry_run:
        cfg.input.enabled = False
    if args.port:
        cfg.server.port = args.port

    _install_shutdown_signals()
    hub = Hub()
    agent = None if args.no_agent else Agent(cfg, hub)
    if agent is not None:
        agent.start()

    try:
        if args.no_server:
            import time
            while agent is not None and agent.running:
                time.sleep(1.0)
                state = agent.state()
                print(f"step={state['step']} p50={state['p50_step_ms']}ms "
                      f"tok/s={state['tok_s']} err={state['error']}", flush=True)
            return 0
        serve(agent, cfg)
        return 0
    except KeyboardInterrupt:
        print("interrupted", file=sys.stderr)
        return 130
    finally:
        if agent is not None:
            agent.stop()


if __name__ == "__main__":
    sys.exit(main())
