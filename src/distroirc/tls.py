import ssl
import logging

from dataclasses import dataclass
from .config import Config

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class ssl_ctx:
    client: ssl.SSLContext | None
    server: ssl.SSLContext | None

    @classmethod
    def build_ctx(cls, config: Config) -> ssl_ctx:
        if not config.tls_flag:
            return cls(None, None)
        try:
            client = ssl.create_default_context(
                ssl.Purpose.SERVER_AUTH, cafile=config.root_cert
            )

            client.load_cert_chain(
                certfile=config.server_cert, keyfile=config.server_key
            )

            log.debug(
                "SSL Client Context created successfully for %s", config.server_name
            )

            server = ssl.create_default_context(
                ssl.Purpose.CLIENT_AUTH, cafile=config.root_cert
            )

            server.load_cert_chain(
                certfile=config.server_cert, keyfile=config.server_key
            )

            server.verify_mode = ssl.CERT_REQUIRED

            log.debug(
                "SSL Server Context created successfully for %s", config.server_name
            )
        except (ssl.SSLError, FileNotFoundError) as e:
            log.warning("SSL/TLS Failure: %s", e)
            raise ValueError(f"Invalid SSL/TLS Configuration from {e}")

        return cls(client, server)
