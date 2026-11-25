import asyncio
import logging
from functools import partial
from datetime import datetime, timezone
from .config import Config
from .client import handle_client
from .state import State
from .link import LinkManager

log = logging.getLogger(__name__)


async def run(config: Config) -> None:
    date_str: str = datetime.now(timezone.utc).strftime("%a %b %d %H:%M:%S %Y")
    state: State = State(config.server_sid)

    link_man = LinkManager(config, state)
    link_man.start()

    client_server: asyncio.Server = await asyncio.start_server(
        partial(handle_client, config, state, date_str, link_man),
        "0.0.0.0",
        config.client_port,
    )

    log.info("Client Server listening on port: %d", config.client_port)

    link_server = await asyncio.start_server(
        link_man.handle_link,
        "0.0.0.0",
        config.link_port,
        ssl=link_man.ssl_ctx.server if config.tls_flag else None,
    )

    log.info("Link Server listening on port: %d", config.link_port)

    async with client_server, link_server:
        await asyncio.gather(client_server.serve_forever(), link_server.serve_forever())
