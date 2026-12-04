# distroIRC

A federated IRC network: three IRC servers that act as one. A client on any
server sees the same users and channels. When a server crashes, freezes or is
cut off, the others detect it, keep working, and every server converges to the
same state once it returns.

Servers talk to each other over a custom link protocol (distroIRCProto) on
mutually authenticated TLS. The protocol is specified in
[`docs/link-protocol.md`](docs/link-protocol.md).

## Prerequisites

- **Docker** with Compose 
- **An IRC client.** These instructions use [irssi](https://irssi.org); any
  client works, and so does `nc`.
- **OpenSSL 3 or newer**. The `openssl` that ships with macOS (LibreSSL) is too old for the certificate script.

## Quick start

From the repository root:

**1. Generate the TLS certificates (once).**


`bash scripts/gen_certs.sh`.

This creates `certs/`: a private certificate authority and one certificate per
server (`irc0`, `irc1`, `irc2`), valid for 365 days.

**2. Build and start the three servers.**

```sh
docker compose up --build -d
```

View logs with `docker compose logs -f` if in headless mode (`-d`)


**3. Check that the servers linked.** Within a few seconds every server should
log `Link established` with both of its peers:

```sh
docker compose logs | grep "Link established"
```

You should see six lines, two per server, for example:

```
irc0-1  | [irc0] 18:41:08 INFO Link established with irc1
irc0-1  | [irc0] 18:41:08 INFO Link established with irc2
```

If there are fewer, wait a few seconds and run it again; a server retries
unreachable peers every 1 to 8 seconds.

**4. Connect a client to any server.**

| Server | Host port | irssi |
| --- | --- | --- |
| irc0 | 6660 | `/connect localhost 6660` |
| irc1 | 6661 | `/connect localhost 6661` |
| irc2 | 6662 | `/connect localhost 6662` |

The link port (6668) is not published to the host.

**5. Stop everything** 

```sh
docker compose down
```

## Trying it out

### Chat across servers

Connect two clients to different servers, for example `alice` on irc0 and `bob`
on irc1:

```
/connect localhost 6660      (then /nick alice)
/connect localhost 6661      (then /nick bob)
```

In irssi, `/connect` adds a connection rather than replacing one, and `Ctrl+X`
switches between them. Then, on both connections:

```
/join #test
```

Messages in `#test` reach both users, `/names #test` lists both, and
`/msg bob hi` works across servers.

Supported commands: `NICK`, `USER`, `JOIN`, `PART`, `PRIVMSG`, `QUIT`, `NAMES`,
`PING`, `PONG`. 

(irssi's automatic `MODE` request is answered with "unknown command", since channel modes aren't implemented)

### Inspect a server's state

Each server logs a snapshot of its users, channels and links (with whether each
link's burst has completed) when it receives `SIGUSR1`. The signal does not stop
anything:

```sh
docker compose kill -s SIGUSR1          # all three servers
docker compose logs --since 10s
```

After any fault below has healed, the users and channels sections are the same
on all three servers.

### Watch the link traffic

`compose.yaml` sets `LOG_LEVEL` for all servers. At `DEBUG`, every link line is
logged on send and receive, including its Lamport tag (`@lc=…`). Heartbeat `PING`s are logged too, so
filter for the messages you care about, for example channel and private
messages:

```sh
docker compose logs -f | grep PRIVMSG
```

A message sent to `#test` by a user on irc0 shows up like this:

```
irc0-1  | [irc0] 18:41:29 DEBUG -> irc1: @lc=109 :0AA5201a3 PRIVMSG #test hello
irc1-1  | [irc1] 18:41:29 DEBUG Message received label: irc0 Decode: @lc=109 :0AA5201a3 PRIVMSG #test hello
```

`->` is a line being sent and `Message received` is a line arriving. The
`0AA5201a3` prefix is the sender's user ID.

Use `INFO` for quieter logs (connections, links, netsplits, collisions).

### Break a server

Pick a server (here `irc2`) and watch the others' clients and logs.

**Crash and restart.** Detected immediately; clients on the stopped server are
disconnected and must reconnect (`/reconnect` in irssi).

```sh
docker compose stop irc2
docker compose start irc2
```

**Freeze and resume.** The process stops but its connections stay open, so only
heartbeats can notice. With the default settings the others detect it after
about 10 seconds and show a netsplit; after `unpause` the network heals in a
few seconds and clients see "Netsplit over".

```sh
docker compose pause irc2
docker compose unpause irc2
```

**Partition.** Drops all link traffic to and from `irc2` while it and its own
clients keep running. Clients on each side see the other side netsplit.

```sh
# cut irc2 off
docker run --rm --net container:$(docker compose ps -q irc2) --cap-add NET_ADMIN \
  nicolaka/netshoot sh -c 'for c in INPUT OUTPUT; do for f in --dport --sport; do \
  iptables -A $c -p tcp $f 6668 -j DROP; done; done'

# heal
docker run --rm --net container:$(docker compose ps -q irc2) --cap-add NET_ADMIN \
  nicolaka/netshoot sh -c 'for c in INPUT OUTPUT; do for f in --dport --sport; do \
  iptables -D $c -p tcp $f 6668 -j DROP; done; done'
```

**Nick collision.** While `irc2` is partitioned, register the same nick on
`irc2` and on another server, then heal. Every server keeps the user who took
the nick first and renames the other to `u` plus its user ID (for example
`u2AAa6df61`); that user's client is told its new nick.

## Configuration

Set in `compose.yaml`. Values shared by all servers are in the `x-common-env`
block at the top.

| Variable | Default | Meaning |
| --- | --- | --- |
| `SERVER_NAME` | required | Server name; must equal its Compose service name |
| `SERVER_SID` | required | Server ID: a digit and two uppercase letters or digits, unique per server |
| `PEERS` | empty | Other servers as `host:port`, comma-separated |
| `LINK_PASSWORD` | required | Shared password checked during the link handshake |
| `LINK_TLS` | `0` | `1` turns on mutual TLS for links (certificates from step 1) |
| `HEARTBEAT_INTERVAL` | `3.0` | Seconds between heartbeat checks and `PING`s on each link |
| `HEARTBEAT_TIMEOUT` | `6.0` | Seconds of silence before a link is declared dead (compose sets `9.0`); must exceed the interval |
| `LOG_LEVEL` | `INFO` | `DEBUG`, `INFO` or `WARNING` |
| `CLIENT_PORT` | `6667` | Client port inside the container |
| `LINK_PORT` | `6668` | Link port inside the container |
| `SERVER_DESC` | empty | Free-text description sent in the handshake |

Invalid values stop the server at startup with an error message.

## Troubleshooting

- **A server exits complaining about certificates, or `certs/` contains
  folders named like `irc0.cert`.** The certificates were missing when Compose
  started, so Docker created empty folders in their place. Run
  `docker compose down`, delete `certs/`, and repeat step 1.
- **Code changes don't show up.** `docker compose restart` reuses the old
  image. Rebuild with `docker compose up --build -d`.
- **"Nick in use" for a nick nobody seems to have.** Another server has a user
  with that nick; nicks are unique across the whole network.
- **Port already in use.** Something else is using 6660–6662 on the host.
  Change the left side of the `ports:` entries in `compose.yaml`.
