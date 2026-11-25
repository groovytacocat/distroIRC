import logging
import time
import secrets

from typing import TYPE_CHECKING, NamedTuple
from collections import defaultdict
from .protocol import Message

if TYPE_CHECKING:
    from .client import Client

log = logging.getLogger(__name__)


def normalize(name: str) -> str:
    return name.lower()


class User:
    def __init__(
        self,
        nick: str,
        uid: str,
        username: str,
        host: str,
        client: Client | None,
        real_name: str = "",
        nick_ts: int = 0,
    ) -> None:
        self.nick: str = nick
        self.uid: str = uid
        self.username: str = username
        self.host: str = host
        self.client: Client | None = client
        self.real_name: str = real_name
        self.nick_ts: int = nick_ts

    def build_prefix_string(self) -> str:
        return f"{self.nick}!{self.username}@{self.host}"

    async def deliver(self, msg: Message) -> None:
        if self.client is None:
            return
        try:
            await self.client.send(msg)
        except ConnectionResetError, BrokenPipeError:
            log.warning(
                "Connection Reset or Broken Pipe Error from user: %s", self.nick
            )


def collision_winner(user_a: User, user_b: User) -> tuple[User, User]:
    if (user_a.nick_ts, user_a.uid[:3]) < (user_b.nick_ts, user_b.uid[:3]):
        return user_a, user_b
    return user_b, user_a


class CollisionResult(NamedTuple):
    user: User | None
    renamed: User | None = None
    old_prefix: str | None = None


class State:
    def __init__(self, sid: str) -> None:
        self.users: dict[str, User] = {}
        self.users_by_uid: dict[str, User] = {}
        self.channels: dict[str, set[User]] = defaultdict(set)
        self.server_sid = sid

    def gen_uid(self) -> str:
        while True:
            res = f"{self.server_sid}{secrets.token_hex(3)}"
            if res in self.users_by_uid:
                continue
            else:
                return res

    def gen_user(
        self, client: Client, nick: str, username: str, host: str, real_name: str
    ) -> User | None:
        if self.nick_taken(nick):
            return
        uid = self.gen_uid()
        nick_ts = time.time_ns() // 1_000_000_000
        user = User(
            nick,
            uid,
            username,
            host,
            client,
            real_name,
            nick_ts,
        )
        self.add_user(user)

        return user

    def remote_user(
        self,
        uid: str,
        nick: str,
        nick_ts: int,
        username: str,
        host: str,
        real_name: str,
    ) -> CollisionResult:
        if uid in self.users_by_uid:
            log.info(
                "Duplicate UID %s (nick %s); already known as %s",
                uid,
                nick,
                self.find_user_uid(uid).nick,
            )
            return CollisionResult(None)

        user = User(
            nick,
            uid,
            username,
            host,
            None,
            real_name,
            nick_ts,
        )
        existing = self.find_user(nick)

        if existing:
            _, loser = collision_winner(existing, user)
            if existing is loser:
                old_prefix = self.force_rename(existing)
                self.add_user(user)

                log.info(
                    "%s lost nick %s to %s, now %s",
                    existing.uid,
                    nick,
                    user.uid,
                    existing.nick,
                )

                return CollisionResult(user, existing, old_prefix)
            else:
                user.nick = f"u{user.uid}"
                log.info(
                    "%s lost nick %s to %s, now %s",
                    user.uid,
                    nick,
                    existing.uid,
                    user.nick,
                )

        self.add_user(user)
        return CollisionResult(user)

    def is_local(self, user: User) -> bool:
        return user.uid[:3] == self.server_sid

    def local_users(self) -> list[User]:
        return [u for u in self.users_by_uid.values() if self.is_local(u)]

    def channel_exists(self, channel_name: str) -> bool:
        return normalize(channel_name) in self.channels

    def user_in_channel(self, user: User, channel_name: str) -> bool:
        return user in self.channels.get(normalize(channel_name), set())

    def nick_taken(self, nick: str) -> bool:
        return normalize(nick) in self.users

    def _rekey_nick(self, user: User, new_nick: str) -> bool:
        old_key = normalize(user.nick)
        new_key = normalize(new_nick)

        user.nick = new_nick
        if old_key != new_key:
            self.users[new_key] = self.users.pop(old_key)
            return True

        return False

    def nick_change(self, user: User, new_nick: str) -> None:
        change = self._rekey_nick(user, new_nick)
        if self.is_local(user) and change:
            user.nick_ts = time.time_ns() // 1_000_000_000

    def remote_nick_change(
        self, user: User, new_nick: str, nick_ts: int
    ) -> CollisionResult:
        user.nick_ts = nick_ts
        existing = self.find_user(new_nick)

        if not existing or existing is user:
            self._rekey_nick(user, new_nick)
            return CollisionResult(user)
        else:
            _, loser = collision_winner(existing, user)
            if existing is loser:
                old_prefix = self.force_rename(existing)
                self._rekey_nick(user, new_nick)

                log.info(
                    "%s lost nick %s to %s, now %s",
                    existing.uid,
                    new_nick,
                    user.uid,
                    existing.nick,
                )

                return CollisionResult(user, existing, old_prefix)
            else:
                self.force_rename(user)
                log.info(
                    "%s lost nick %s to %s, now %s",
                    user.uid,
                    new_nick,
                    existing.uid,
                    user.nick,
                )
                return CollisionResult(user)

    def force_rename(self, user: User) -> str:
        old_prefix = user.build_prefix_string()
        self._rekey_nick(user, f"u{user.uid}")
        return old_prefix

    def add_user(self, user: User) -> None:
        self.users[normalize(user.nick)] = user
        self.users_by_uid[user.uid] = user

    def find_user(self, nick: str) -> User | None:
        return self.users.get(normalize(nick))

    def find_user_uid(self, uid: str) -> User | None:
        return self.users_by_uid.get(uid)

    def shared_members(self, user: User) -> set[User]:
        result_set: set[User] = set()
        for member_set in self.channels.values():
            if user in member_set:
                result_set.update(member_set - {user})

        return result_set

    def join(self, user: User, channel_name: str) -> set[User] | None:
        if self.user_in_channel(user, channel_name):
            return

        self.channels[normalize(channel_name)].add(user)

        return self.members(channel_name)

    def members(self, channel_name: str) -> set[User]:
        user_set = self.channels.get(normalize(channel_name), set())
        user_set = set(user_set)
        return user_set

    def remove_user(self, user: User) -> set[User]:
        result_set = self.shared_members(user)
        for channel, user_set in list(self.channels.items()):
            user_set.discard(user)
            if not user_set:
                del self.channels[channel]

        self.users.pop(normalize(user.nick), None)
        self.users_by_uid.pop(user.uid, None)
        return result_set

    def remove_users_from_server(self, lost_sid: str) -> list[tuple[User, set[User]]]:
        lost_users = []
        for uid, user in sorted(self.users_by_uid.items()):
            if uid[:3] == lost_sid:
                lost_users.append((user, self.remove_user(user)))

        return lost_users

    def part_channel(self, user: User, channel_name: str) -> set[User] | None:
        norm_channel_name = normalize(channel_name)
        user_set = self.channels.get(norm_channel_name)
        if user_set is None or user not in user_set:
            return None

        result_set = set(user_set)
        user_set.discard(user)
        if not user_set:
            del self.channels[norm_channel_name]

        return result_set
