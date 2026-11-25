import asyncio
import logging
import signal
from functools import partial
from datetime import datetime, timezone
from .config import Config
from .client import handle_client
from .state import State, normalize
from .link import LinkManager

log = logging.getLogger(__name__)


def state_dump(state: State, link_man: LinkManager) -> None:
    log.info(
        "=== state dump %s (%s) lc=%s ===",
        link_man.config.server_name,
        state.server_sid,
        link_man.lc,
    )

    log.info("users %d", len(state.users_by_uid))
    for uid, user in sorted(state.users_by_uid.items()):
        log.info(
            "\t%s\t%s\tts=%s\t%s",
            uid,
            user.nick,
            user.nick_ts,
            "local" if state.is_local(user) else "remote",
        )

    if len(state.users) != len(state.users_by_uid):
        log.warning(
            "Nick table has %d entries, UID table has %d",
            len(state.users),
            len(state.users_by_uid),
        )

    for key, user in state.users.items():
        if state.users_by_uid.get(user.uid) is not user:
            log.warning("nick %s -> %s, which is not in UID table", key, user.uid)
        elif key != normalize(user.nick):
            log.warning(
                "nick key %s points to %s, whose nick is %s", key, user.uid, user.nick
            )

    log.info("channels %d", len(state.channels))

    for channel, members in sorted(state.channels.items()):
        log.info("\t%s\t%s", channel, " ".join(sorted(m.nick for m in members)))

    log.info("links %d", len(link_man.links))

    for peer, link in sorted(link_man.links.items()):
        log.info(
            "\t%s\t%s\tsynced=%s\t%s",
            peer,
            link.peer_name,
            link.synced,
            "dialer" if link.dialer else "listener",
        )

    log.info("=== end dump ===")


async def run(config: Config) -> None:
    date_str: str = datetime.now(timezone.utc).strftime("%a %b %d %H:%M:%S %Y")

    state: State = State(config.server_sid)
    link_man = LinkManager(config, state)

    loop = asyncio.get_running_loop()

    loop.add_signal_handler(signal.SIGUSR1, state_dump, state, link_man)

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
