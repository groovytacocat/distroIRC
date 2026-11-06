from dataclasses import dataclass, field


@dataclass(frozen=True)
class Message:
    prefix: str | None
    command: str
    params: list[str]

    @classmethod
    def parse(cls, line: str) -> Message | None:
        line = line.strip("\r\n")

        if not line:
            return None

        if line.startswith(":"):
            prefix, _, rest = line.partition(" ")
            prefix = prefix[1:]
        else:
            prefix = None
            rest = line

        middle, separator, trailing = rest.partition(" :")
        words = middle.split()

        if not words:
            return None
        command = words[0].upper()
        params = words[1:]

        if separator:
            params.append(trailing)

        return cls(prefix, command, params)

    def format(self) -> str:
        parts = []
        if self.prefix:
            parts.append(":" + self.prefix)

        parts.append(self.command)
        if self.params:
            parts.extend(self.params[:-1])
            last = self.params[-1]
            if last.startswith(":") or " " in last or last == "":
                parts.append(":" + last)
            else:
                parts.append(last)

        return " ".join(parts)
