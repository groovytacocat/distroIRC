FROM python:3.14-slim
COPY --from=ghcr.io/astral-sh/uv:0.13.7 /uv /uvx /bin/

ENV PYTHONUNBUFFERED=1
ENV PATH="/usr/local/app/.venv/bin:$PATH"

WORKDIR /usr/local/app

COPY pyproject.toml ./
COPY uv.lock ./

RUN uv sync --locked --no-install-project

COPY src ./src

RUN uv sync --locked


RUN useradd app

USER app

EXPOSE 6667 6668

CMD ["distroirc"]
