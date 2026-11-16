import asyncio
import logging

from dataclasses import dataclass, field
from functools import partial

from .config import Config, Peer
from .protocol import Message
from .state import State

log = logging.getLogger(__name__)

INITIAL_DELAY = 1
MAX_DELAY = 8


@dataclass(eq=False)
class Link:
    reader: asyncio.StreamReader
    writer: asyncio.StreamWriter
    dialer: bool
    manager: LinkManager
    addr: tuple = field(init=False)
    peer_name: str | None = None
    peer_sid: str | None = None
    established: bool = False
    synced: bool = False

    @property
    def label(self) -> str:
        return self.peer_name if self.peer_name else f"{self.addr[0]}:{self.addr[1]}"

    def __post_init__(self) -> None:
        self.addr = self.writer.get_extra_info("peername")

    async def send(self, msg: Message) -> None:
        if self.writer.is_closing():
            return

        data = (msg.format() + "\r\n").encode("utf-8")

        log.debug(
            "-> %s: %s",
            self.label,
            data,
        )
        try:
            self.writer.write(data)
            await self.writer.drain()
        except ConnectionError as e:
            log.warning(
                "send to %s failed: %r",
                self.label,
                e,
            )
            self.writer.close()

    async def handshake(self) -> None:
        pass


class LinkManager:
    def __init__(self, config: Config, state: State) -> None:
        self.config = config
        self.state = state
        self.links: dict[str, Link] = {}

    async def handle_link(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        link = Link(reader, writer, dialer=False, manager=self)
        await link.run()

    async def dial(self, peer: Peer) -> None:
        delay = INITIAL_DELAY
        while True:
            try:
                reader, writer = await asyncio.open_connection(peer.host, peer.port)
            except OSError as e:
                log.info(
                    "Can't reach peer: %s on port %s - %s... Retrying in %s s",
                    peer.host,
                    peer.port,
                    e,
                    delay,
                )

                await asyncio.sleep(delay)

                delay += 1
                if delay > MAX_DELAY:
                    delay = MAX_DELAY
                continue

            delay = INITIAL_DELAY

            link = Link(reader, writer, dialer=True, manager=self, peer_name=peer.host)
            await link.run()

            log.info("Link to %s ended", peer.host)
            await asyncio.sleep(delay)
