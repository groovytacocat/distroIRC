import logging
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
        self, nick: str, username: str, host: str, client: Client, real_name: str = ""
    ) -> None:
        self.nick: str = nick
        self.username: str = username
        self.real_name: str = real_name
        self.host: str = host
        self.client: Client = client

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


class State:
    def __init__(self) -> None:
        self.users: dict[str, User] = {}
        self.channels: dict[str, set[User]] = defaultdict(set)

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

    def add_user(self, user: User) -> None:
        self.users[normalize(user.nick)] = user

    def find_user(self, nick: str) -> User | None:
        return self.users.get(normalize(nick))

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
