"""Entry point: start the agent thread and the overlay server in one process."""

from __future__ import annotations

import argparse
import sys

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
