import os
import re
from dataclasses import dataclass

SERVER_PATTERN = r"[0-9][A-Z0-9]{2}"


@dataclass(frozen=True)
class Config:
    server_name: str
    client_port: int
    link_port: int
    peers: list[Peer]
    link_password: str
    log_level: str
    tls_flag: bool
    heart_interval: float
    heart_timeout: float
    server_sid: str
    server_desc: str = ""
    server_cert: str = "/certs/server.cert"
    server_key: str = "/certs/server.key"
    root_cert: str = "/certs/ca.cert"

    @classmethod
    def load_config(cls) -> Config:
        server_name = config_parse("SERVER_NAME")
        client_port = int(config_parse("CLIENT_PORT", "6667"))
        link_port = int(config_parse("LINK_PORT", "6668"))
        peers = parse_peers(config_parse("PEERS", ""))
        link_password = config_parse("LINK_PASSWORD")
        log_level = config_parse("LOG_LEVEL", "INFO").upper()
        tls_flag = True if config_parse("LINK_TLS", "0") == "1" else False
        heart_interval = float(config_parse("HEARTBEAT_INTERVAL", "3.0"))
        heart_timeout = float(config_parse("HEARTBEAT_TIMEOUT", "6.0"))

        if not (0 < heart_interval <= heart_timeout):
            raise ValueError(
                f"HEARTBEAT_INTERVAL '{heart_interval}' and HEARTBEAT_TIMEOUT '{heart_timeout}' must be positive and INTERVAL <= TIMEOUT"
            )

        server_sid = config_parse("SERVER_SID")
        if re.fullmatch(SERVER_PATTERN, server_sid) is None:
            raise ValueError(
                f"SERVER_SID '{server_sid}' must be digit + 2 uppercase letters/digits"
            )

        server_desc = config_parse("SERVER_DESC", "")

        return cls(
            server_name,
            client_port,
            link_port,
            peers,
            link_password,
            log_level,
            tls_flag,
            heart_interval,
            heart_timeout,
            server_sid,
            server_desc,
        )


def parse_peers(line: str) -> list[Peer]:
    peers = []
    for p in line.split(","):
        p = p.strip()
        if not p:
            continue
        host, _, port = p.partition(":")
        port = int(port)
        peers.append(Peer(host, port))
    return peers


def config_parse(name: str, default: str | None = None) -> str:
    value = os.environ.get(name, "").strip()
    if value:
        return value
    if default is None:
        raise ValueError(f"{name} must be set")
    return default


@dataclass(frozen=True)
class Peer:
    host: str
    port: int
