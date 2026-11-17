import asyncio
import logging
import re

from dataclasses import dataclass, field
from functools import partial

from .config import Config, Peer, SERVER_PATTERN
from .protocol import Message
from .state import State

log = logging.getLogger(__name__)

INITIAL_DELAY = 1
MAX_DELAY = 8
TIMEOUT = 5


class LinkManager:
    def __init__(self, config: Config, state: State) -> None:
        self.config = config
        self.state = state
        self.links: dict[str, Link] = {}
        self.dial_tasks: set[asyncio.Task] = set()

    async def handle_link(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        link = Link(reader, writer, dialer=False, manager=self)
        log.info("Connection arrived from %s", link.label)
        await link.run()

    async def dial(self, peer: Peer) -> None:
        delay = INITIAL_DELAY
        while True:
            try:
                reader, writer = await asyncio.open_connection(peer.host, peer.port)
                log.info("Connected to %s", peer.host)
            except OSError as e:
                if delay == INITIAL_DELAY:
                    log.info(
                        "Can't reach peer: %s on port %s - %s... Retrying in %s s",
                        peer.host,
                        peer.port,
                        e,
                        delay,
                    )
                else:
                    log.debug(
                        "Can't reach peer: %s on port %s - %s... Retrying in %s s",
                        peer.host,
                        peer.port,
                        e,
                        delay,
                    )

                await asyncio.sleep(delay)

                delay = min(delay + 1, MAX_DELAY)
                continue

            link = Link(reader, writer, dialer=True, manager=self, peer_name=peer.host)
            await link.run()

            if link.established:
                delay = INITIAL_DELAY
            else:
                delay = min(delay + 1, MAX_DELAY)

            log.info("Link to %s ended", peer.host)
            await asyncio.sleep(delay)

    def start(self) -> None:
        for peer in self.config.peers:
            if self.config.server_name < peer.host:
                self.dial_tasks.add(asyncio.create_task(self.dial(peer)))

    def register(self, link: Link) -> str | None:
        assert link.peer_sid is not None
        if link.peer_sid in self.links:
            return "Already linked"
        else:
            self.links[link.peer_sid] = link
        return

    def unregister(self, link: Link) -> None:
        assert link.peer_sid is not None
        if self.links.get(link.peer_sid) is link:
            del self.links[link.peer_sid]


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

        line = msg.format()
        data = (line + "\r\n").encode("utf-8")

        log.debug(
            "-> %s: %s",
            self.label,
            line,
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

    async def reject(self, err_str: str) -> None:
        log.warning("Rejecting %s: %s", self.label, err_str)
        err_msg = Message(
            prefix=self.manager.config.server_sid if self.established else None,
            command="ERROR",
            params=[err_str],
        )
        await self.send(err_msg)

    async def read_msg(self) -> Message | None:
        while True:
            raw: bytes = await self.reader.readline()
            if not raw:
                return

            decode: str = raw.decode("utf-8", errors="replace").strip("\r\n")

            msg: Message | None = Message.parse(decode)
            if msg is None:
                log.warning("Couldn't parse line from %s: %r", self.label, raw)
                continue
            else:
                log.debug("Message received label: %s Decode: %s", self.label, decode)
                break
        return msg

    async def introduction(self) -> None:
        pass_msg = Message(
            prefix=None, command="PASS", params=[self.manager.config.link_password]
        )
        await self.send(pass_msg)
        server_msg = Message(
            prefix=None,
            command="SERVER",
            params=[
                self.manager.config.server_name,
                self.manager.config.server_sid,
                self.manager.config.server_desc,
            ],
        )
        await self.send(server_msg)

    async def wait_for_intro(self) -> tuple[Message, Message] | None:
        pass_msg = None
        srv_msg = None
        while True:
            msg = await self.read_msg()

            if msg is None:
                return
            if msg.command == "PASS":
                pass_msg = msg
            elif msg.command == "SERVER":
                srv_msg = msg
            elif msg.command == "ERROR":
                log.warning(
                    "%s sent error: %s",
                    self.label,
                    msg.params[-1] if msg.params else "No reason given",
                )
                return
            else:
                await self.reject(f"unexpected {msg.command} received before handshake")
                return

            if pass_msg is not None and srv_msg is not None:
                break

        return pass_msg, srv_msg

    def validate_intro(self, pass_msg: Message, srv_msg: Message) -> str | None:
        if len(pass_msg.params) < 1:
            return f"Invalid number of parameters for {pass_msg.command}: {len(pass_msg.params)}"
        elif len(srv_msg.params) < 3:
            return f"Invalid number of parameters for {srv_msg.command}: {len(srv_msg.params)}"
        elif pass_msg.params[0] != self.manager.config.link_password:
            return "Access Denied"
        elif re.fullmatch(SERVER_PATTERN, srv_msg.params[1]) is None:
            return f"Malformed SID: {srv_msg.params[1]}"
        elif srv_msg.params[1] == self.manager.config.server_sid:
            return "Handshake attempted with self"
        elif self.dialer:
            if self.peer_name != srv_msg.params[0]:
                return f"Claimed name {srv_msg.params[0]} does not match peer name {self.peer_name}"
        else:
            if not any(
                srv_msg.params[0] == peer.host for peer in self.manager.config.peers
            ):
                return f"Claimed name {srv_msg.params[0]} not in peer list"
        return

    async def handshake(self) -> bool:
        if self.dialer:
            await self.introduction()

        response = await self.wait_for_intro()
        if not response:
            return False

        err_str = self.validate_intro(*response)
        if err_str:
            await self.reject(err_str)
            return False

        if not self.dialer:
            self.peer_name = response[1].params[0]

        self.peer_sid = response[1].params[1]

        err_str = self.manager.register(self)
        if err_str:
            await self.reject(err_str)
            return False

        self.established = True

        if not self.dialer:
            await self.introduction()

        log.info(
            "Link established with %s",
            self.label,
        )

        return True

    async def run(self) -> None:
        try:
            async with asyncio.timeout(TIMEOUT):
                valid = await self.handshake()
                if not valid:
                    return

            while True:
                msg = await self.read_msg()
                if msg is None:
                    break
        except TimeoutError:
            await self.reject("Handshake timeout")
        except ConnectionError as e:
            log.info("Peer %s had error %s", self.label, e)
        finally:
            if self.established:
                self.manager.unregister(self)

            self.writer.close()
            try:
                await self.writer.wait_closed()
            except ConnectionError:
                pass
            log.info("Link disconnected %s", self.label)
