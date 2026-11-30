import asyncio
import logging
import re
import time

from dataclasses import dataclass, field, replace
from collections.abc import Callable

from .config import Config, Peer, SERVER_PATTERN
from .protocol import Message
from .state import State, User
from .tls import ssl_ctx

log = logging.getLogger(__name__)

INITIAL_DELAY = 1
MAX_DELAY = 8
TIMEOUT = 5


def uid_msg(user: User) -> Message:
    return Message(
        user.uid[:3],
        "UID",
        [
            user.uid,
            user.nick,
            str(user.nick_ts),
            user.username,
            user.host,
            user.real_name,
        ],
    )


class LinkManager:
    def __init__(self, config: Config, state: State) -> None:
        self.config = config
        self.state = state
        self.links: dict[str, Link] = {}
        self.lc = 0
        self.dial_tasks: set[asyncio.Task] = set()
        self.ssl_ctx = ssl_ctx.build_ctx(config)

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
                reader, writer = await asyncio.open_connection(
                    peer.host,
                    peer.port,
                    ssl=self.ssl_ctx.client if self.config.tls_flag else None,
                    server_hostname=peer.host if self.config.tls_flag else None,
                )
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

    async def broadcast(self, msg: Message) -> None:
        tasks = [link.send(msg) for link in list(self.links.values())]
        await asyncio.gather(*tasks)

    async def broadcast_to_channel(self, channel: str, msg: Message) -> None:
        tasks = [link.send(msg) for link in self.peers_for_channel(channel)]
        await asyncio.gather(*tasks)

    async def send_to_sid(self, sid: str, msg: Message) -> bool:
        link = self.links.get(sid)
        if not link:
            log.debug("No link for %s", sid)
            return False

        await link.send(msg)
        return True

    def peers_for_channel(self, channel: str) -> list[Link]:
        return list(self.links.values())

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

    def unregister(self, link: Link) -> bool:
        assert link.peer_sid is not None
        if self.links.get(link.peer_sid) is link:
            del self.links[link.peer_sid]
            return True
        return False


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
    handlers: dict[str, Callable] = field(init=False, repr=False)
    last_heard: float = field(default=0.0, init=False)
    _heartbeat: asyncio.Task[None] | None = field(default=None, init=False, repr=False)

    @property
    def label(self) -> str:
        return self.peer_name if self.peer_name else f"{self.addr[0]}:{self.addr[1]}"

    @property
    def state(self) -> State:
        return self.manager.state

    def __post_init__(self) -> None:
        self.addr = self.writer.get_extra_info("peername")
        self.handlers = {
            "UID": self.handle_uid,
            "JOIN": self.handle_join,
            "PART": self.handle_part,
            "PRIVMSG": self.handle_priv,
            "NICK": self.handle_nick,
            "QUIT": self.handle_quit,
            "EOB": self.handle_eob,
            "ERROR": self.handle_error,
            "PING": self.handle_ping,
            "PONG": self.handle_pong,
        }
        self.last_heard = time.monotonic()

    async def heartbeat(self) -> None:
        try:
            while True:
                await asyncio.sleep(self.manager.config.heart_interval)
                elapsed = time.monotonic() - self.last_heard
                if elapsed >= self.manager.config.heart_timeout:
                    log.warning(
                        "%s has not been heard from in %ds", self.label, elapsed
                    )
                    self.writer.transport.abort()
                    return

                ping_msg = Message(self.state.server_sid, "PING", [str(time.time())])
                await self.send(ping_msg)
        except asyncio.CancelledError:
            pass

    async def _collision_handler(self, renamed: User, old_prefix: str) -> None:
        client_msg = Message(old_prefix, "NICK", [renamed.nick])
        recipients = self.state.shared_members(renamed) | {renamed}
        for rcvr in recipients:
            await rcvr.deliver(client_msg)

        if self.state.is_local(renamed):
            await self.manager.broadcast(
                Message(renamed.uid, "NICK", [renamed.nick, str(renamed.nick_ts)])
            )

    async def send(self, msg: Message) -> None:
        if self.writer.is_closing():
            return

        if self.established:
            self.manager.lc += 1
            msg = replace(msg, tags={"lc": str(self.manager.lc)})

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

            self.last_heard = time.monotonic()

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

        if not self.dialer:
            await self.introduction()

        self.established = True

        log.info(
            "Link established with %s",
            self.label,
        )

        return True

    def user_check(self, msg: Message) -> User | None:
        if not msg.prefix:
            log.warning("%s sent %s with no prefix", self.label, msg.command)
            return

        if msg.prefix[:3] != self.peer_sid:
            log.warning(
                "%s sent %s for %s, which belongs to %s, not to this peer (%s)",
                self.label,
                msg.command,
                msg.prefix,
                msg.prefix[:3],
                self.peer_sid,
            )
            return

        user = self.state.find_user_uid(msg.prefix)
        if user is None:
            log.debug(
                "%s sent %s for unknown user %s", self.label, msg.command, msg.prefix
            )
            return

        return user

    def server_check(self, msg: Message) -> bool:
        if msg.prefix != self.peer_sid:
            log.warning(
                "%s sent %s claiming to be %s, but this peer is %s",
                self.label,
                msg.command,
                msg.prefix,
                self.peer_sid,
            )
            return False
        return True

    async def handle_uid(self, msg: Message) -> None:
        if msg.prefix != self.peer_sid:
            log.warning(
                "%s sent %s claiming to be %s, but this peer is %s",
                self.label,
                msg.command,
                msg.prefix,
                self.peer_sid,
            )
            return
        if msg.params[0][:3] != self.peer_sid:
            log.warning(
                "%s sent %s with invalid UID expecting %s and SID %s",
                self.label,
                msg.command,
                msg.params[0],
                self.peer_sid,
            )
            return
        try:
            uid, nick, ts, username, host, real_name = msg.params
            nick_ts = int(ts)
        except ValueError:
            log.warning("%s sent malformed UID: %s", self.label, msg.params)
            return

        user, renamed, old_prefix = self.state.remote_user(
            uid, nick, nick_ts, username, host, real_name
        )
        if user is None:
            return
        log.info("%s introduced %s (%s)", self.label, user.nick, user.uid)

        if renamed:
            await self._collision_handler(renamed, old_prefix)

    async def handle_join(self, msg: Message) -> None:
        user = self.user_check(msg)
        if user is None:
            return

        if len(msg.params) != 1:
            log.warning(
                "%s sent %s with invalid parameters %s",
                self.label,
                msg.command,
                msg.params,
            )
            return

        members = self.state.join(user, msg.params[0])
        if not members:
            return

        client_msg = Message(user.build_prefix_string(), msg.command, msg.params)

        for member in members:
            await member.deliver(client_msg)

    async def handle_part(self, msg: Message) -> None:
        user = self.user_check(msg)
        if user is None:
            return

        if len(msg.params) < 1:
            log.warning(
                "%s sent %s with invalid parameters %s",
                self.label,
                msg.command,
                msg.params,
            )
            return

        members = self.state.part_channel(user, msg.params[0])

        client_msg = Message(user.build_prefix_string(), msg.command, msg.params)

        for member in members:
            await member.deliver(client_msg)

    async def handle_priv(self, msg: Message) -> None:
        user = self.user_check(msg)
        if user is None:
            return

        if len(msg.params) < 2:
            log.warning(
                "%s sent malformed %s with %s", self.label, msg.command, msg.params
            )
            return

        recipient = msg.params[0]

        if recipient.startswith("#"):
            members = self.state.members(recipient)

            client_msg = Message(
                user.build_prefix_string(), msg.command, [recipient, msg.params[1]]
            )

            for member in members:
                await member.deliver(client_msg)
        else:
            rcving_user = self.state.find_user_uid(recipient)
            if rcving_user is None:
                log.debug("%s does not exist", recipient)
                return
            client_msg = Message(
                user.build_prefix_string(),
                msg.command,
                [rcving_user.nick, msg.params[1]],
            )
            await rcving_user.deliver(client_msg)

    async def handle_nick(self, msg: Message) -> None:
        user = self.user_check(msg)
        if user is None:
            return

        try:
            new_nick, ts = msg.params
            nick_ts = int(ts)
        except ValueError:
            log.warning("%s sent malformed nick change %s", self.label, msg.params)
            return

        old_prefix = user.build_prefix_string()

        result = self.state.remote_nick_change(user, new_nick, nick_ts)

        if result.renamed:
            await self._collision_handler(result.renamed, result.old_prefix)

        client_msg = Message(old_prefix, msg.command, [user.nick])

        for member in self.state.shared_members(user):
            await member.deliver(client_msg)

    async def handle_quit(self, msg: Message) -> None:
        user = self.user_check(msg)
        if user is None:
            return

        reason = msg.params[0] if msg.params else "Client Quit"

        link_msg = Message(user.build_prefix_string(), msg.command, [reason])

        members = self.state.remove_user(user)

        for member in members:
            await member.deliver(link_msg)

    async def handle_eob(self, msg: Message) -> None:
        if not self.server_check(msg):
            return

        log.info("Burst from %s is complete", self.label)
        self.synced = True

    async def handle_error(self, msg: Message) -> None:
        if not self.server_check(msg):
            return

        log.warning("%s closed the link: %s", self.label, msg.params)

    async def handle_ping(self, msg: Message) -> None:
        if not self.server_check(msg):
            return
        if len(msg.params) != 1:
            return

        reply = Message(self.state.server_sid, "PONG", msg.params)
        await self.send(reply)

    async def handle_pong(self, msg: Message) -> None:
        if not self.server_check(msg):
            return
        log.debug(
            "%s received %s from %s", self.label, msg.command, self.state.server_sid
        )

    async def run(self) -> None:
        try:
            try:
                async with asyncio.timeout(TIMEOUT):
                    valid = await self.handshake()
                    if not valid:
                        return
            except TimeoutError:
                await self.reject("Handshake timeout")
                return

            burst = []

            locals = self.state.local_users()
            for local in locals:
                burst.append(uid_msg(local))

            for channel, members in list(self.state.channels.items()):
                for member in members:
                    if self.state.is_local(member):
                        burst.append(Message(member.uid, "JOIN", [channel]))

            burst.append(Message(self.state.server_sid, "EOB", []))

            for msg in burst:
                await self.send(msg)

            self.last_heard = time.monotonic()

            self._heartbeat = asyncio.create_task(self.heartbeat())

            while True:
                msg = await self.read_msg()
                if msg is None:
                    break

                try:
                    lc = msg.tags.get("lc")
                    counter = int(lc)
                    self.manager.lc = max(self.manager.lc, counter) + 1
                except ValueError, TypeError:
                    log.warning(
                        "%s sent %s with invalid/missing Lamport Counter %s",
                        self.label,
                        msg.command,
                        lc,
                    )

                handler = self.handlers.get(msg.command)
                if handler is None:
                    log.debug("Unknown command %s", msg.command)
                    continue

                await handler(msg)

        except OSError as e:
            log.info("Peer %s had error %s", self.label, e)
        finally:
            if self._heartbeat is not None:
                self._heartbeat.cancel()
            if self.established and self.manager.unregister(self):
                net_splits = self.state.remove_users_from_server(self.peer_sid)
                for user, members in net_splits:
                    ns_msg = Message(
                        user.build_prefix_string(),
                        "QUIT",
                        [
                            f"{self.manager.config.server_name}.groovy.net {self.peer_name}.groovy.net"
                        ],
                    )
                    for member in members:
                        await member.deliver(ns_msg)
                log.info(
                    "link to %s lost: removed %d users", self.peer_name, len(net_splits)
                )

            self.writer.close()
            try:
                await self.writer.wait_closed()
            except OSError:
                pass
            log.info("Link disconnected %s", self.label)
