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

    def nick_taken(self, nick: str) -> bool:
        return normalize(nick) in self.users

    def add_user(self, user: User) -> None:
        self.users[normalize(user.nick)] = user

    def find_user(self, nick: str) -> User | None:
        return self.users.get(normalize(nick))

    def join(self, user: User, channel_name: str) -> None:
        self.channels[normalize(channel_name)].add(user)

    def members(self, channel_name: str) -> set[User]:
        user_set = self.channels.get(normalize(channel_name), set())
        user_set = set(user_set)
        return user_set

    def remove_user(self, user: User) -> set[User]:
        result_set = set()
        for channel in list(self.channels.keys()):
            user_set = self.channels[channel]
            if user in user_set:
                result_set.update(user_set - {user})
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
