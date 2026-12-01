# distroIRCProto: Link Protocol

distroIRCProto is the protocol distroIRC servers use to talk to each other. The servers form a full mesh: each server keeps one TCP link to every other server, on a link port (`LINK_PORT`, default 6668) separate from the client port. Clients never see this protocol.

## Message syntax

Link messages use IRC line syntax and are parsed with the same `Message.parse` as client lines:

```
[@tags] [:prefix] COMMAND param param :trailing param
```

- Lines end in CRLF.
- Only the last (trailing) param may contain spaces.
- The prefix identifies the sender:
  - a UID when a user caused the event (`JOIN`, `PART`, `PRIVMSG`, `NICK`, `QUIT`);
  - a SID when the server did (`UID`, `EOB`, `PING`, `PONG`, `ERROR`).
- Handshake lines (`PASS`, `SERVER`) have no prefix, since the sender hasn't been identified yet.

### Lamport tag

Every line sent after the handshake starts with a Lamport counter tag:

```
@lc=42 :1AB3f9c2e PRIVMSG #test :hello
```

- Each server keeps one counter shared by all its links.
- Send: increment the counter, then attach the new value.
- Receive: set the counter to `max(local, received) + 1` before handling the line, so anything sent in response is numbered after it.
- The sender's SID is already in the prefix (a SID, or the first three characters of a UID), so the tag carries only the number. Ties are broken by `(lc, SID)`.
- Handshake lines are not tagged.
- The counter is stamped per link, as each line is written. One event broadcast to two peers can therefore carry a different `lc` on each. Each server's sequence is still a valid Lamport order, but two servers may number the same event differently.
- The counter is a tag rather than a param so handlers never see it and untagged lines stay valid.
- Scope: the counter records logical order and is visible in the DEBUG logs, where every link line is logged with its tag on send and receive. Messages are not buffered or reordered for delivery, and concurrent messages are ordered arbitrarily.

## Server identifiers (SID)

A SID is one digit followed by two uppercase letters or digits (`[0-9][A-Z0-9]{2}`), for example `1AB`, following the TS6 convention.

- Set per server with `SERVER_SID` and validated at startup; a malformed SID stops the server.
- SIDs are exact strings and are never case-folded. Requiring uppercase means `1AB` and `1ab` can't both exist.
- Every SID on the network must be unique. A server refuses a link from a peer that claims its own SID.

## User identifiers (UID)

A UID is the home server's SID followed by six lowercase hex characters, for example `1AB3f9c2e`.

- The hex part comes from `secrets.token_hex(3)`. If the result is already in use on that server, another is drawn.
- A UID is assigned when the user registers (when they receive 001) and stays fixed for the session, across nick changes. Unregistered connections have no UID and never appear on a link.
- The random part, rather than a counter, keeps a quickly restarted server from reusing a UID its peers still remember.
- Checking that a UID is unused and storing the user happen with no `await` in between, so two registrations can't get the same UID.
- Link messages always name users by UID, never by nick. Nicks change and collide; UIDs don't.
- The first three characters of a UID are the user's home server. That's how a server finds every user of a peer it has lost.

### Reserved nicks

A collision loser is renamed to `u` followed by their UID, for example `u1AB3f9c2e`. That is 10 characters, within the nick length limit, and starts with a letter.

So that this name is always free, clients may not take a nick of that shape (`u`, a digit, two letters or digits, six hex characters). The check ignores case, because the nick table is case-insensitive and `U1AB3F9C2E` would clash with `u1AB3f9c2e`. Such a nick gets 432. The check is in the client `NICK` handler only, so the server's own rename isn't blocked.

## Peers and dialing

- `PEERS` lists each peer as `host:port`. The host doubles as the peer's server name, which holds under Docker Compose, where the service name is the hostname. Each server's `SERVER_NAME` must equal its Compose service name, so linking only works under Compose.
- For each pair of servers, the one with the lower `SERVER_NAME` (string comparison) dials and the other only listens. With `irc0`, `irc1` and `irc2`: irc0 dials irc1 and irc2, irc1 dials irc2, and irc2 only listens.
- The dialer retries failed connections, at startup (peers may not be up yet) and after a link is lost. The delay starts at 1 s and grows by 1 s per failure up to 8 s; it resets after a link that completed its handshake.
- Duplicate links: if a link arrives from a SID that is already linked, the new one is rejected with `ERROR :Already linked` and the existing one is kept. The dialer backs off and tries again; once the old link has been noticed as dead and cleaned up, the retry succeeds.
  - Replacing the old link instead would race: cleanup of the old link could remove users that the new link's burst had just reintroduced. The cost is that after a silent failure, reconnecting can take up to one heartbeat timeout.
  - The already-linked check and registering the new link happen in one synchronous block, so two connections claiming the same SID can't both pass.

## TLS

With `LINK_TLS=1`, links run over TLS with certificates from a private CA (`scripts/gen_certs.sh` creates the CA and one certificate per server, named after its service).

- Both sides present a certificate and require one from the other.
- The dialer also checks that the listener's certificate matches the host it dialed.
- The password is still checked inside TLS. Without TLS it would cross the network in the clear, where anyone watching link traffic could copy it.

## Handshake

### Messages

```
PASS <password>
SERVER <name> <SID> :<description>
```

- `password` is the shared `LINK_PASSWORD`.
- `name` is the sender's `SERVER_NAME` and `SID` its `SERVER_SID`.
- `description` is free text from `SERVER_DESC`.

Example:

```
PASS secret
SERVER irc1 1AB :distroIRC node 1
```

### Sequence

1. The dialer connects and sends `PASS`, then `SERVER`.
2. The listener reads both and runs its checks.
   - On failure it sends `ERROR` and closes, without having said anything about itself.
   - On success it replies with its own `PASS` and `SERVER`, and the link is established.
3. The dialer runs its checks on the reply.
   - On failure it sends `ERROR`, closes, and retries later.
   - On success the link is established.
4. Both sides send their burst.

The dialer goes first because it chose whom to connect to. The listener accepts connections from anything that can reach the port, so it reveals nothing until the dialer has shown it knows the password. The dialer still checks the listener, which catches a `PEERS` entry pointing at the wrong server.

### Checks

Each side checks the other's `PASS` and `SERVER`, in this order:

1. The password matches `LINK_PASSWORD`. It comes first so a peer with the wrong password learns nothing from the other checks.
2. The SID is well formed.
3. The SID is not this server's own.
4. The SID is not already linked.
5. Listener only: the name is one of the hosts in `PEERS`.
6. Dialer only: the name equals the host it dialed.

### Failures

- The refusing server logs the reason at WARNING.
- It sends `ERROR` with the reason, except for a wrong password, which gets `ERROR :Access denied`.
- It then closes the connection.
- Before the handshake completes, only `PASS`, `SERVER` and `ERROR` are allowed. Anything else gets `ERROR` and a close.

### Timeout

The handshake must finish within 5 seconds on each side, or the connection is closed with `ERROR :Handshake timeout`. This keeps a silent connection from tying up the listener and a hung listener from stalling the dialer's retries. Handshakes on one Docker network take milliseconds, so the limit only matters for broken peers.

## Burst

Right after the handshake, each server sends its peer its local users and their channel memberships:

1. one `UID` per local user;
2. one `JOIN` per channel membership of a local user;
3. `EOB`.

`UID`s come first so every `JOIN` refers to a user the receiver already knows.

Only local users are sent. In a full mesh the peer hears about everyone else directly from their home servers, so this is enough, keeps the burst small, and avoids two copies of one user arriving by different routes.

The burst is made of ordinary messages, so a server that links late sees the same lines it would have seen had it been linked all along. The member list is built in one synchronous step before any line is sent. Live broadcasts can still be written between burst lines, so a user who quits mid-burst may reach a peer as a `QUIT` before their `UID`; this is accepted as rare.

## Propagation

- No forwarding. A server announces only events about its own users and never re-sends what a peer sent it. In a full mesh every server already hears every event from where it happened.
- Because nothing is relayed, if two servers lose the link between them while both can still reach a third, events between those two are lost. Only clean partitions, where a server loses all its links at once, are handled.
- Receivers apply a remote event with the same `State` methods and send the same client lines as the matching local action.
- Unknown commands from an established peer are logged and ignored; the link stays up.

## Message set

Each entry gives the prefix, the params in order, when it's sent and what the receiver does.

### `UID`: user introduction

```
@lc=<n> :<SID> UID <UID> <nick> <nick-ts> <username> <host> :<real name>
```

- Prefix: the home server's SID.
- Params: UID, nick, nick timestamp, username, host, real name (trailing, may contain spaces).
- Nick timestamp: integer Unix seconds when the user took their current nick. At introduction this is the registration time.
- Sent when a local user registers, and in the burst.
- Receiver:
  - checks that the prefix equals the link's peer SID and the first three characters of the UID (a peer may only introduce its own users);
  - ignores the line if the UID is already known;
  - otherwise creates the remote user, applying the collision rule if the nick is taken;
  - tells no local clients; the user becomes visible when they join a shared channel.

Example:

```
@lc=5 :1AB UID 1AB3f9c2e alice 1763251200 alice 172.18.0.1 :Alice Smith
```

### `JOIN`

```
@lc=<n> :<UID> JOIN <channel>
```

- Prefix: the joining user's UID.
- Params: channel name.
- Sent when a local user joins a channel, and in the burst (one per membership).
- Receiver: adds the user to the channel, creating it if needed, and sends a client `JOIN` to its local members. No names list is sent, since the joiner isn't local.

### `PART`

```
@lc=<n> :<UID> PART <channel> [:<reason>]
```

- Prefix: the parting user's UID.
- Params: channel name and an optional reason, as in the client `PART`.
- Sent when a local user leaves a channel.
- Receiver: sends a client `PART` (with the reason, if any) to its local members, removes the user, and deletes the channel if it's now empty.

### `PRIVMSG`

```
@lc=<n> :<UID> PRIVMSG <target> :<text>
```

- Prefix: the sender's UID.
- Params: the target, then the text.
- Target: a channel name, or the recipient's UID for a private message. A UID still reaches the right person if they change nick while the message is in flight.
- Sent to:
  - channel messages: every linked peer, chosen by one helper, `peers_for_channel(channel)`. Each receiver delivers to its own local members, which it always knows exactly. Sending only to peers with members was rejected because it depends on this server's view of remote membership, which is what a partition makes wrong. Changing that later means changing only the helper.
  - private messages: only the recipient's home server, found from the UID.
- Receiver: delivers a client `PRIVMSG` to its local channel members, or to the local recipient under their current nick. If the target UID no longer exists (the user quit while the message was in flight), the message is dropped.

### `NICK`

```
@lc=<n> :<UID> NICK <new nick> <nick-ts>
```

- Prefix: the user's UID.
- Params: new nick, new nick timestamp (integer Unix seconds).
- Sent when a local user changes nick, and by the loser's home server after a collision rename.
- Nick timestamp: set to the current time on each nick change, as in TS6, so in a collision whoever has held the nick longest wins. A change of case only (`alice` to `Alice`) keeps the old timestamp. A collision rename keeps the old timestamp too (see Nick collisions).
- Receiver: sets the user's timestamp from the message, renames them (applying the collision rule if the nick belongs to someone else), and tells local users who share a channel with them. A `NICK` to the nick the user already has changes nothing.

### `QUIT`

```
@lc=<n> :<UID> QUIT :<reason>
```

- Prefix: the quitting user's UID.
- Params: the reason, exactly as the home server wrote it: `Quit: <text>` when the user sent `QUIT`, or a server reason such as `Connection closed` when the connection dropped. Receivers pass it on unchanged, since only the home server knows which case it was.
- Sent when a local user quits or disconnects.
- Receiver: removes the user from every channel and from the user tables, and sends a client `QUIT` once to each local user who shared a channel with them.

### `EOB`: end of burst

```
@lc=<n> :<SID> EOB
```

- Prefix: the sending server's SID.
- Params: none.
- Sent at the end of a burst.
- Receiver: checks the prefix is the link's peer SID, marks the link synced and logs that the burst is complete. A link that drops and reconnects starts unsynced. The state dump (`SIGUSR1`) shows each link's synced flag.

### `PING` / `PONG`: heartbeat

```
@lc=<n> :<SID> PING <token>
@lc=<n> :<SID> PONG <token>
```

- Prefix: the sending server's SID.
- Params: a token (the sender uses the current time), echoed back unchanged in the `PONG`.
- Each link runs a heartbeat task, started after the burst and cancelled when the link ends. Every `HEARTBEAT_INTERVAL` seconds it checks how long the link has been silent. Under `HEARTBEAT_TIMEOUT`, it sends a `PING`; past it, the peer is declared dead (see Link loss).
- Any line from the peer counts as a sign of life, not only `PONG`. Silence is measured with a monotonic clock, so a system clock change can't drop every link at once.
- A `PING` without a token is ignored. A `PONG` needs no action beyond being received.
- Values: interval 3 s and timeout 9 s in `compose.yaml` (code defaults 3 s and 6 s). The timeout must exceed the interval and is about three intervals, so one lost or late `PING` never drops a link. Detection takes between the timeout and the timeout plus one interval, 9 to 12 s with these values. Shorter values detect failures sooner but risk dropping healthy links under load, and every false drop costs a reconnect and a burst.

### `ERROR`

```
:<SID> ERROR :<reason>
```

- Prefix: the sending server's SID, omitted before the handshake completes.
- Params: the reason.
- Sent just before a server deliberately closes a link: a failed handshake check, a protocol violation, a duplicate link or a handshake timeout.
- Receiver: logs the reason; the connection then closes.
- Allowed before the handshake completes, so a refusing server can say why.

## Nick collisions

A collision is a `UID` or `NICK` from a peer carrying a nick that a different user already holds. It can only be noticed when a message is received, since a server refuses a nick it already knows is taken (433). Each server resolves it on its own, from the two users' records alone, and they all reach the same result.

1. The user with the older nick timestamp keeps the nick. For a `NICK`, the changing user's timestamp is the one in the message.
2. If the timestamps are equal, the user whose UID has the lower SID (string comparison) keeps it. The two users are always from different servers, because no server lets two of its own users share a nick, so this always decides.
3. The loser is renamed to `u` + UID and keeps their timestamp.

Who applies the rename:

- Every server renames the loser as soon as it sees the collision. Each one holds both records by then, from live messages or the burst, so they all pick the same loser without waiting for anyone.
- If the loser was already in the server's tables, local users who share a channel with them get a client `NICK` to the new name.
- If the loser is the incoming user, they are added under `u` + UID straight away and no client is told; nobody local ever saw them under the contested nick.
- The loser's home server also tells the losing client its new nick and announces the rename to its peers with `NICK`. Peers that already renamed the user see a change to the nick the user already has and ignore it. The announcement is a safety net for a server that missed the collision.
- The loser keeps their timestamp because every server performs the rename itself; if each stamped it with its own clock, the servers would end up disagreeing. Names of the form `u` + UID are reserved, so the timestamp never matters in a later collision.

## Link loss

A link ends when the peer closes it, the connection fails, or the heartbeat declares the peer dead. A dead peer's connection is aborted rather than closed gracefully: a graceful TLS close waits for a reply that a frozen peer never sends.

However the link ended, cleanup happens once, when the link's run loop exits:

1. Cancel the link's heartbeat.
2. Unregister the link. The rest runs only if this link was the registered one for that SID. A duplicate link that was rejected also ends here, and it must not remove the users of a peer whose real link is still up.
3. Remove every user whose UID starts with the lost peer's SID.
4. Send each local user who shared a channel with them a `QUIT` whose reason is the two server names, as hostnames: `<this server>.groovy.net <peer>.groovy.net`. IRC clients such as irssi show this as a netsplit.
5. Close the connection.

On the dialing side, the dial loop then reconnects with backoff; the listening side waits. When the link comes back, the handshake and burst run again, the peer's users reappear (clients show "Netsplit over"), and any nick both sides handed out meanwhile is resolved by the collision rule.
