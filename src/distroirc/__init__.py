import asyncio
import logging
from .config import Config
from .server import run

log = logging.getLogger(__name__)


def main() -> None:
    cfg = Config.load_config()

    logging.basicConfig(
        level=cfg.log_level,
        format=f"[{cfg.server_name}] %(asctime)s %(levelname)s %(message)s",
        datefmt="%H:%M:%S",
    )

#    log.setLevel(cfg.log_level)
    log.setLevel("DEBUG")

    try:
        asyncio.run(run(cfg))
    except KeyboardInterrupt:
        log.info("Server shutdown by Ctrl+C")
