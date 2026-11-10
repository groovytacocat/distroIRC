import asyncio
import logging
from functools import partial
from datetime import datetime, timezone
from .config import Config
from .client import handle_client
from .state import State

log = logging.getLogger(__name__)


async def run(config: Config) -> None:
    date_str: str = datetime.now(timezone.utc).strftime("%a %b %d %H:%M:%S %Y")
    state: State = State()
    server: asyncio.Server = await asyncio.start_server(
        partial(handle_client, config, state, date_str), "0.0.0.0", config.client_port
    )

    log.info("listening on port: %d", config.client_port)

    async with server:
        await server.serve_forever()
