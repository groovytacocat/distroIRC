import asyncio
import logging
from .protocol import Message
from .config import Config

log = logging.getLogger(__name__)


class Client:
    def __init__(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter, config: Config
    ) -> None:
        self.reader = reader
        self.writer = writer
        self.addr: tuple = self.writer.get_extra_info("peername")
        self.config = config
        self.nick: str | None = None
        self.registered: bool = False

    async def send(self, msg: Message) -> None:
        data = (msg.format() + "\r\n").encode("utf-8")
        self.writer.write(data)
        await self.writer.drain()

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
                log.info("from %s: %r", self.addr, msg)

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
    config: Config, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
) -> None:
    client = Client(reader, writer, config)
    await client.run()
