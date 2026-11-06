import os
from dataclasses import dataclass, field


@dataclass(frozen=True)
class Config:
    server_name: str
    client_port: int
    link_port: int
    peers: list[Peer]
    link_password: str

    @classmethod
    def load_config(cls) -> Config:
        server_name = os.environ.get("SERVER_NAME")
        if not server_name:
            raise ValueError("SERVER_NAME must be set")

        client_port = int(os.environ.get("CLIENT_PORT", "6667"))
        link_port = int(os.environ.get("LINK_PORT", "6668"))
        peers = parse_peers(os.environ.get("PEERS", ""))
        link_password = os.environ.get("LINK_PASSWORD", "password")
        return cls(server_name, client_port, link_port, peers, link_password)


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


@dataclass(frozen=True)
class Peer:
    host: str
    port: int
