import asyncio
from functools import partial
import logging
from .config import Config
from .client import handle_client

log = logging.getLogger(__name__)


async def run(config: Config) -> None:
    server: asyncio.Server = await asyncio.start_server(
        partial(handle_client, config), "0.0.0.0", config.client_port
    )

    log.info("listening on port: %d", config.client_port)

    async with server:
        await server.serve_forever()
