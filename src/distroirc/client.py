import asyncio
import logging
import re
from collections.abc import Callable
from importlib.metadata import version
from dataclasses import dataclass
from .protocol import Message
from .config import Config
from .state import State, User
from .link import LinkManager, uid_msg

log = logging.getLogger(__name__)


@dataclass
class Pending:
    nick: str | None = None
    username: str | None = None
    real_name: str | None = None

    def complete(self) -> bool:
        return self.nick is not None and self.username is not None


class Client:
    PRE_REGISTRATION = {"NICK", "USER", "PING", "PONG", "QUIT"}
    NICK_PATTERN = r"[a-z]\w{2,9}"
    RESERVED_NICK_PATTERN = r"u[0-9][a-z0-9]{2}[a-f0-9]{6}"
    CHAN_PATTERN = r"#\w{1,49}"

    def __init__(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
        config: Config,
        state: State,
        date_str: str,
        link_man: LinkManager,
    ) -> None:
        self.reader = reader
        self.writer = writer
        self.addr: tuple = self.writer.get_extra_info("peername")
        self.config = config
        self.state = state
        self.date_str = date_str
        self.link_man = link_man
        self.user: User | None = None
        self.pending: Pending | None = Pending()
        self.quit: bool = False
        self.quit_reason: str | None = "Connection closed"
        self.handlers: dict[str, Callable] = {
            "NICK": self.handle_nick,
            "USER": self.handle_user,
            "PING": self.handle_ping,
            "PONG": self.handle_pong,
            "JOIN": self.handle_join,
            "PART": self.handle_part,
            "PRIVMSG": self.handle_priv,
            "QUIT": self.handle_quit,
            "NAMES": self.handle_names,
        }

    @property
    def registered(self) -> bool:
        return self.user is not None

    async def send(self, msg: Message) -> None:
        data = (msg.format() + "\r\n").encode("utf-8")
        self.writer.write(data)
        await self.writer.drain()

    async def send_numeric(self, code: str, *misc: str) -> None:
        rcvr_nick = (
            self.user.nick
            if self.registered
            else self.pending.nick if self.pending.nick is not None else "*"
        )
        params = [rcvr_nick] + list(misc)
        reply = Message(self.config.server_name, code, params)
        await self.send(reply)

    async def send_members(self, channel_name: str) -> None:
        members = self.state.members(channel_name)
        if members:
            await self.send_numeric(
                "353", "=", channel_name, " ".join([m.nick for m in members])
            )
        await self.send_numeric("366", channel_name, "End of /NAMES list")

    async def _check_finished(self) -> None:
        if self.registered:
            return
        if not self.pending.complete():
            return

        self.user = self.state.gen_user(
            self,
            self.pending.nick,
            self.pending.username,
            self.addr[0],
            self.pending.real_name,
        )
        if not self.user:
            await self.send_numeric("433", self.pending.nick, "Nick in use")
            self.pending.nick = None
            return

        self.pending = None

        await self.send_numeric(
            "001", f"Welcome to groovy-net {self.user.build_prefix_string()}"
        )
        await self.send_numeric("002", f"Your host is {self.config.server_name}")
        await self.send_numeric("003", f"Server created {self.date_str}")
        await self.send_numeric(
            "004",
            self.config.server_name,
            version("distroirc"),
        )

        msg = uid_msg(self.user)
        await self.link_man.broadcast(msg)

    async def handle_nick(self, msg: Message) -> None:
        if not msg.params:
            await self.send_numeric("431", "No nick provided")
            return

        nick_match = re.fullmatch(
            self.NICK_PATTERN, msg.params[0], (re.ASCII | re.IGNORECASE)
        )

        rsrv_match = re.fullmatch(
            self.RESERVED_NICK_PATTERN, msg.params[0], (re.ASCII | re.IGNORECASE)
        )

        if nick_match is None or rsrv_match is not None:
            await self.send_numeric("432", msg.params[0], "Nick invalid")
            return

        holder = self.state.find_user(msg.params[0])
        if holder is not None and holder is not self.user:
            await self.send_numeric("433", msg.params[0], "Nick in use by another user")
            return

        if not self.registered:
            self.pending.nick = msg.params[0]
            await self._check_finished()
        else:
            if msg.params[0] == self.user.nick:
                return

            old_prefix = self.user.build_prefix_string()
            self.state.nick_change(self.user, msg.params[0])
            members = self.state.shared_members(self.user).union({self.user})
            reply = Message(old_prefix, "NICK", [msg.params[0]])

            for member in members:
                await member.deliver(reply)

            broad_msg = Message(
                self.user.uid, "NICK", [msg.params[0], str(self.user.nick_ts)]
            )
            await self.link_man.broadcast(broad_msg)

    async def handle_user(self, msg: Message) -> None:
        if self.registered:
            await self.send_numeric("462", "You are already registered")
            return

        if len(msg.params) < 4:
            await self.send_numeric("461", msg.command, "Not enough parameters")
            return

        self.pending.username = msg.params[0]
        self.pending.real_name = msg.params[3]

        await self._check_finished()

    async def handle_ping(self, msg: Message) -> None:
        if not msg.params:
            await self.send_numeric("409", "No origin specified")
            return

        reply = Message(
            self.config.server_name, "PONG", [self.config.server_name, msg.params[0]]
        )
        await self.send(reply)

    async def handle_pong(self, msg: Message) -> None:
        pass

    async def handle_join(self, msg: Message) -> None:
        if not msg.params:
            await self.send_numeric("461", msg.command, "Not enough parameters")
            return

        match = re.fullmatch(self.CHAN_PATTERN, msg.params[0], re.ASCII)
        if match is None:
            await self.send_numeric("403", msg.params[0], "No such channel")
            return

        members = self.state.join(self.user, msg.params[0])
        if not members:
            return

        broad_msg = Message(self.user.uid, "JOIN", [msg.params[0]])
        await self.link_man.broadcast(broad_msg)

        reply = Message(self.user.build_prefix_string(), "JOIN", [msg.params[0]])
        for member in members:
            await member.deliver(reply)

        await self.send_members(msg.params[0])

    async def handle_part(self, msg: Message) -> None:
        if not msg.params:
            await self.send_numeric("461", msg.command, "Not enough parameters")
            return

        if not self.state.channel_exists(msg.params[0]):
            await self.send_numeric("403", msg.params[0], "No such channel")
            return

        if not self.state.user_in_channel(self.user, msg.params[0]):
            await self.send_numeric("442", msg.params[0], "You're not on that channel")
            return

        reply = Message(
            self.user.build_prefix_string(), "PART", [msg.params[0], *msg.params[1:2]]
        )
        members = self.state.part_channel(self.user, msg.params[0])

        broad_msg = Message(self.user.uid, "PART", [msg.params[0], *msg.params[1:2]])
        await self.link_man.broadcast(broad_msg)

        for member in members:
            await member.deliver(reply)

    async def handle_priv(self, msg: Message) -> None:
        if not msg.params:
            await self.send_numeric("411", "No recipient given (PRIVMSG)")
            return

        if len(msg.params) < 2 or msg.params[1] == "":
            await self.send_numeric("412", "No text to send")
            return

        recipient = msg.params[0]
        reply = Message(
            self.user.build_prefix_string(), "PRIVMSG", [recipient, msg.params[1]]
        )

        if recipient.startswith("#"):
            if not self.state.channel_exists(recipient):
                await self.send_numeric("403", recipient, "No such channel")
                return
            if not self.state.user_in_channel(self.user, recipient):
                await self.send_numeric("404", recipient, "Cannot send to channel")
                return

            members = self.state.members(recipient)

            for member in members - {self.user}:
                await member.deliver(reply)

            broad_msg = Message(self.user.uid, "PRIVMSG", [recipient, msg.params[1]])
            await self.link_man.broadcast_to_channel(recipient, broad_msg)

        else:
            rcving_user = self.state.find_user(recipient)
            if rcving_user is None:
                await self.send_numeric("401", recipient, "No such nick")
                return

            if self.state.is_local(rcving_user):
                await rcving_user.deliver(reply)
            else:
                msg = Message(
                    self.user.uid, "PRIVMSG", [rcving_user.uid, msg.params[1]]
                )
                res = await self.link_man.send_to_sid(rcving_user.uid[:3], msg)
                if not res:
                    await self.send_numeric("401", recipient, "No such nick")

    async def handle_quit(self, msg: Message) -> None:
        self.quit = True
        self.quit_reason = f"Quit: {msg.params[0]}" if msg.params else "Client Quit"

    async def handle_names(self, msg: Message) -> None:
        if not msg.params:
            await self.send_numeric("461", msg.command, "Not enough parameters")
            return

        match = re.fullmatch(self.CHAN_PATTERN, msg.params[0], re.ASCII)

        if match is None:
            await self.send_numeric("403", msg.params[0], "No such channel")
            return

        await self.send_members(msg.params[0])

    async def run(self) -> None:
        log.info("connection from %s", self.addr)
        try:
            while True:
                raw: bytes = await self.reader.readline()
                if not raw:
                    break
                decode: str = raw.decode("utf-8", errors="replace").strip("\r\n")
                line: str = decode[:510]
                msg: Message | None = Message.parse(line)

                if msg is None:
                    log.warning("Couldn't parse line from %s: %r", self.addr, raw)
                    continue

                if not self.registered and msg.command not in self.PRE_REGISTRATION:
                    await self.send_numeric("451", "You aren't registered")
                    continue

                handler = self.handlers.get(msg.command)

                if handler is None:
                    await self.send_numeric("421", msg.command, "Unknown command")
                    continue

                await handler(msg)

                if self.quit:
                    break

        except (ConnectionError, ValueError) as e:
            log.info("Connection Error from %s: %r", self.addr, e)

        finally:
            if self.registered:
                members = self.state.remove_user(self.user)
                reply = Message(
                    self.user.build_prefix_string(), "QUIT", [self.quit_reason]
                )
                for member in members:
                    await member.deliver(reply)

                broad_msg = Message(self.user.uid, "QUIT", [self.quit_reason])
                await self.link_man.broadcast(broad_msg)

            self.writer.close()
            try:
                await self.writer.wait_closed()
            except ConnectionResetError, BrokenPipeError:
                pass

            log.info("disconnected %s", self.addr)


async def handle_client(
    config: Config,
    state: State,
    date_str: str,
    link_man: LinkManager,
    reader: asyncio.StreamReader,
    writer: asyncio.StreamWriter,
) -> None:
    client = Client(reader, writer, config, state, date_str, link_man)
    await client.run()
