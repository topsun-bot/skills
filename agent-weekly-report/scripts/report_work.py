"""Submit task-level work reports to the configured collector."""

import argparse
from dataclasses import dataclass
from datetime import datetime
from http.client import HTTPException
import json
import os
from pathlib import Path
import socket
import tempfile
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener
from uuid import UUID, uuid4


DEFAULT_CONFIG = Path.home() / ".config" / "agent-weekly-report" / "client.json"
STATUS_CHOICES = ("done", "in-progress", "blocked")
MAX_REPLY_SIZE = 64 * 1024
REQUEST_TIMEOUT = 5


@dataclass(frozen=True)
class Config:
    url: str
    token: str
    machine: str


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        # The configured collector is the only destination for the bearer token.
        return None


class CommandParser(argparse.ArgumentParser):
    def error(self, message):
        emit("error", reason=f"Invalid command arguments. See {self.prog} --help.")
        self.exit(1)


def emit(outcome, **fields):
    print(json.dumps({"outcome": outcome, **fields}), flush=True)


def read_config(path):
    try:
        config = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise ValueError("Client config is missing. See references/setup.md.") from None
    except (UnicodeError, ValueError):
        raise ValueError("Client config must contain a UTF-8 JSON object.") from None

    if not isinstance(config, dict):
        raise ValueError("Client config must contain a JSON object.")

    url = config.get("url", "")
    try:
        if not isinstance(url, str) or any(char.isspace() or ord(char) < 32 for char in url):
            raise ValueError
        address = urlsplit(url)
        if (
            address.scheme not in {"http", "https"}
            or not address.hostname
            or address.username is not None
            or address.password is not None
            or "?" in url
            or "#" in url
            or address.port == 0
        ):
            raise ValueError
    except ValueError:
        raise ValueError("Config url must be an HTTP(S) server base URL without credentials, a query, or a fragment.") from None

    token = config.get("token")
    if not isinstance(token, str) or not token or any(not 33 <= ord(char) <= 126 for char in token):
        raise ValueError("Config token must be nonempty printable ASCII without spaces.")

    machine = config.get("machine", socket.gethostname() or "unknown")
    return Config(url.rstrip("/"), token, field_text("machine", machine, 120))


def field_text(name, value, limit):
    if not isinstance(value, str) or not value.strip() or len(value.strip()) > limit:
        raise ValueError(f"{name} must contain 1–{limit} characters.")
    value = value.strip()
    try:
        value.encode("utf-8")
    except UnicodeError:
        raise ValueError(f"{name} must contain valid UTF-8 text.") from None
    return value


def make_event(args, config):
    evidence = [field_text("evidence", item, 500) for item in args.evidence]
    if len(evidence) > 10:
        raise ValueError("Provide at most 10 evidence entries.")
    if args.status == "done" and not evidence:
        raise ValueError("Provide at least one evidence entry for a done report.")

    occurred_at = datetime.now().astimezone().isoformat(timespec="seconds")
    if args.occurred_at is not None:
        try:
            timestamp = args.occurred_at
            if timestamp.endswith("Z"):
                timestamp = timestamp[:-1] + "+00:00"
            parsed = datetime.fromisoformat(timestamp)
            if parsed.utcoffset() is None:
                raise ValueError
            occurred_at = parsed.isoformat()
            if len(occurred_at) > 40:
                raise ValueError
        except ValueError:
            raise ValueError("occurred_at must be an ISO 8601 date and time with an offset.") from None

    event = {
        "event_id": str(uuid4()),
        "project": field_text("project", args.project, 120),
        "agent": field_text("agent", args.agent, 120),
        "machine": field_text("machine", args.machine if args.machine is not None else config.machine, 120),
        "status": args.status,
        "summary": field_text("summary", args.summary, 2000),
        "evidence": evidence,
        "occurred_at": occurred_at,
    }
    if args.task_id is not None:
        event["task_id"] = field_text("task_id", args.task_id, 120)
    if args.next_step is not None:
        event["next_step"] = field_text("next_step", args.next_step, 1000)
    return event


def queue_directory(config_path):
    name = "outbox" if config_path.name == "client.json" else f"{config_path.name}.outbox"
    return config_path.parent / name


def save_event(outbox, event):
    outbox.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = outbox / (event["event_id"] + ".json")
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=outbox, delete=False) as file:
            temporary = Path(file.name)
            json.dump(event, file, ensure_ascii=False)
            file.write("\n")
            file.flush()
            os.fsync(file.fileno())
        temporary.replace(path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
    return path


def request_json(url, *, data=None, token=None, accepted_status):
    headers = {"Accept": "application/json"}
    if data is not None:
        headers["Content-Type"] = "application/json"
    if token is not None:
        headers["Authorization"] = f"Bearer {token}"
    request = Request(url, data=data, headers=headers)
    # Connect directly, so plaintext HTTP requests never go through an ambient proxy.
    opener = build_opener(ProxyHandler({}), NoRedirect())
    try:
        with opener.open(request, timeout=REQUEST_TIMEOUT) as response:
            if response.status not in accepted_status:
                raise ValueError(f"Unexpected HTTP status {response.status}.")
            payload = response.read(MAX_REPLY_SIZE + 1)
    except HTTPError as error:
        code = error.code
        error.close()
        raise ValueError(f"Collector returned HTTP {code}.") from None
    except (URLError, OSError, HTTPException):
        raise ValueError("Collector connection failed or timed out.") from None

    try:
        if len(payload) > MAX_REPLY_SIZE:
            raise ValueError
        reply = json.loads(payload)
        if not isinstance(reply, dict):
            raise ValueError
    except (UnicodeError, ValueError):
        raise ValueError("Collector returned an invalid JSON response.") from None
    return reply


def deliver(path, event, config):
    event_id = event["event_id"]
    try:
        body = json.dumps(event, ensure_ascii=False).encode("utf-8")
        reply = request_json(
            config.url + "/api/reports",
            data=body,
            token=config.token,
            accepted_status=(200, 201),
        )
        if reply.get("event_id") != event_id:
            raise ValueError("Collector did not acknowledge this event ID.")
    except UnicodeError:
        emit("queued", event_id=event_id, reason="Outbox event does not contain valid UTF-8 text.")
        return False
    except ValueError as error:
        emit("queued", event_id=event_id, reason=str(error))
        return False

    try:
        path.unlink(missing_ok=True)
    except OSError:
        emit("sent", event_id=event_id, warning="Could not remove acknowledged event from outbox.")
        return True
    emit("sent", event_id=event_id)
    return True


def flush(outbox, config):
    sent = pending = 0
    try:
        paths = sorted(path for path in outbox.iterdir() if path.suffix == ".json")
    except FileNotFoundError:
        paths = []
    for path in paths:
        try:
            event = json.loads(path.read_text(encoding="utf-8"))
            if str(UUID(path.stem)) != path.stem or not isinstance(event, dict) or event.get("event_id") != path.stem:
                raise ValueError
        except FileNotFoundError:
            # Another client may already have delivered this event.
            continue
        except (OSError, UnicodeError, ValueError):
            emit("queued", event_id=path.stem, reason="Could not read an outbox event with a matching event ID.")
            pending += 1
            continue
        if deliver(path, event, config):
            sent += 1
        else:
            pending += 1
    emit("flush", sent=sent, pending=pending)
    return 2 if pending else 0


def parse_args():
    parser = CommandParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG, help="path to client JSON config")
    commands = parser.add_subparsers(dest="command", required=True)
    submit = commands.add_parser("submit", help="queue and deliver one work report")
    submit.add_argument("--project", required=True)
    submit.add_argument("--agent", required=True)
    submit.add_argument("--status", choices=STATUS_CHOICES, required=True)
    submit.add_argument("--summary", required=True)
    submit.add_argument("--machine", help="override the config machine or local hostname")
    submit.add_argument("--task-id", help="stable shared ID when multiple agents work on one task")
    submit.add_argument("--evidence", action="append", default=[], help="repeat for each evidence item")
    submit.add_argument("--next-step")
    submit.add_argument("--occurred-at", help="ISO 8601 datetime with an offset (defaults to local time now)")
    commands.add_parser("flush", help="retry previously queued reports using their original IDs")
    commands.add_parser("doctor", help="check the config and unauthenticated collector health endpoint")
    return parser.parse_args()


def main():
    args = parse_args()
    try:
        config_path = args.config.expanduser().resolve()
        config = read_config(config_path)
        if args.command == "doctor":
            reply = request_json(config.url + "/healthz", accepted_status=(200,))
            if reply.get("ok") is not True:
                raise ValueError("Collector health endpoint did not return ok=true.")
            emit("healthy")
            return 0

        outbox = queue_directory(config_path)
        if args.command == "flush":
            return flush(outbox, config)

        event = make_event(args, config)
        path = save_event(outbox, event)
        return 0 if deliver(path, event, config) else 2
    except ValueError as error:
        emit("error", reason=str(error))
        return 1
    except OSError:
        emit("error", reason="Could not read the client config or access the local outbox.")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
