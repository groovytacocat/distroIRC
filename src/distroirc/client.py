import asyncio
import logging
import re
from importlib.metadata import version
from .protocol import Message
from .config import Config
from .state import State, User

log = logging.getLogger(__name__)


class Client:
    PRE_REGISTRATION = {"NICK", "USER", "PING", "PONG", "QUIT"}
    NICK_PATTERN = r"[a-zA-Z]\w{2,9}"

    def __init__(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
        config: Config,
        state: State,
        date_str: str,
    ) -> None:
        self.reader = reader
        self.writer = writer
        self.addr: tuple = self.writer.get_extra_info("peername")
        self.config = config
        self.state = state
        self.date_str = date_str
        self.nick: str | None = None
        self.username: str | None = None
        self.real_name: str | None = None
        self.registered: bool = False
        self.handlers = {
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

    async def send(self, msg: Message) -> None:
        data = (msg.format() + "\r\n").encode("utf-8")
        self.writer.write(data)
        await self.writer.drain()

    async def send_numeric(self, code: str, *misc: str) -> None:
        rcvr_nick = self.nick if self.nick is not None else "*"
        params = [rcvr_nick] + list(misc)
        reply = Message(self.config.server_name, code, params)
        await self.send(reply)

    async def _check_finished(self) -> None:
        if self.registered:
            return
        if any(field is None for field in (self.nick, self.username)):
            return
        if self.state.nick_taken(self.nick):
            await self.send_numeric("433", "Nick in use")
            self.nick = None
            return

        user = User(self.nick, self.username, self.addr[0], self, self.real_name)
        self.state.add_user(user)
        self.registered = True

        await self.send_numeric(
            "001", "Welcome to groovy-net", user.build_prefix_string()
        )
        await self.send_numeric("002", f"Your host is {self.config.server_name}")
        await self.send_numeric("003", f"Server created {self.date_str}")
        await self.send_numeric(
            "004",
            self.config.server_name,
            version("distroirc"),
        )

    async def handle_nick(self, msg: Message) -> None:
        if not msg.params:
            await self.send_numeric("431", "No nick provided")
            return

        match = re.fullmatch(self.NICK_PATTERN, msg.params[0], re.ASCII)

        if match is None:
            await self.send_numeric("432", msg.params[0], "Nick invalid")
            return

        nick = msg.params[0]
        if self.state.nick_taken(nick):
            await self.send_numeric("433", "Nick in use")
            return

        if not self.registered:
            self.nick = nick

        await self._check_finished()

    async def handle_user(self, msg: Message) -> None:
        if len(msg.params) < 4:
            nick = "*" if not self.nick else self.nick
            await self.send_numeric("461", nick, msg.command, "Not enough parameters")
            return

        if self.registered:
            await self.send_numeric("462", "You are already registered")
            return

        self.username = msg.params[0]
        self.real_name = msg.params[3]

        await self._check_finished()

    async def handle_ping(self, msg: Message) -> None:
        pass

    async def handle_pong(self, msg: Message) -> None:
        pass

    async def handle_join(self, msg: Message) -> None:
        pass

    async def handle_part(self, msg: Message) -> None:
        pass

    async def handle_priv(self, msg: Message) -> None:
        pass

    async def handle_quit(self, msg: Message) -> None:
        pass

    async def handle_names(self, msg: Message) -> None:
        pass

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

        except (ConnectionResetError, ValueError) as e:
            log.info("Connection Error from %s: %r", self.addr, e)

        finally:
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
    reader: asyncio.StreamReader,
    writer: asyncio.StreamWriter,
) -> None:
    client = Client(reader, writer, config, state, date_str)
    await client.run()
