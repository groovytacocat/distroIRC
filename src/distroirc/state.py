import logging
import time
import secrets

from typing import TYPE_CHECKING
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


def collision_winner(user_a: User, user_b: User) -> User:
    if user_a.nick_ts < user_b.nick_ts:
        return user_a
    elif user_a.nick_ts == user_b.nick_ts:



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
    ) -> User | None:
        if uid in self.users_by_uid:
            log.info(
                "Duplicate UID %s (nick %s); already known as %s",
                uid,
                nick,
                self.find_user_uid(uid).nick,
            )
            return

        if self.nick_taken(nick):
            log.warning(
                "UID %s: nick %s already in use by %s",
                uid,
                nick,
                self.find_user(nick).uid,
            )
            return

        user = User(
            nick,
            uid,
            username,
            host,
            None,
            real_name,
            nick_ts,
        )
        self.add_user(user)
        return user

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

    def nick_change(self, user: User, new_nick: str) -> None:
        old_nick: str = normalize(user.nick)
        if old_nick != normalize(new_nick):
            self.users[normalize(new_nick)] = self.users.pop(old_nick)

        user.nick = new_nick
        if self.is_local(user):
            user.nick_ts = time.time_ns() // 1_000_000_000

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
