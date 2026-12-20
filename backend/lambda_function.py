"""AWS Lambda HTTP API handler for Circuit Breaker.

Routes:
  GET  /health
  GET  /buildings
  POST /rooms
  GET  /rooms/{code}
  POST /rooms/{code}/join
  POST /rooms/{code}/ready
  POST /rooms/{code}/start
  POST /rooms/{code}/decision

Protected actions authenticate the caller via the `x-player-token` header.
"""
import base64
import json
import os
import re
from typing import Any, Dict, Optional

from engine.game_engine import (
    GameError,
    MAX_PLAYERS,
    add_player,
    building_catalog,
    create_game,
    public_state,
    resolve_round,
    set_ready,
    start_game,
    submit_decision,
)
from storage import (
    DynamoDBRoomRepository,
    PostgresRoomRepository,
    RoomConflictError,
    RoomNotFoundError,
    UnauthorizedError,
    generate_player_id,
    generate_player_token,
    generate_room_code,
    hash_token,
    normalize_room_code,
    verify_token,
)

MAX_ROOM_CODE_ATTEMPTS = 5
_REPO: Any = None

_ROOM_PATTERN = re.compile(r"(?:^|/)rooms/([^/]+)/?$")
_ROOM_ACTION_PATTERN = re.compile(r"(?:^|/)rooms/([^/]+)/(join|ready|start|decision)/?$")


def response(status_code: int, body: dict) -> dict:
    return {
        "statusCode": status_code,
        "headers": {
            "Content-Type": "application/json",
            "Access-Control-Allow-Origin": "*",
            "Access-Control-Allow-Headers": "content-type,x-player-token",
            "Access-Control-Allow-Methods": "GET,POST,OPTIONS",
        },
        "body": json.dumps(body),
    }


def _get_default_repo() -> Any:
    global _REPO

    if _REPO is None:
        database_url = os.environ.get("DATABASE_URL")

        if database_url:
            _REPO = PostgresRoomRepository(database_url=database_url)
        else:
            table_name = os.environ.get("TABLE_NAME")
            if not table_name:
                raise RuntimeError(
                    "Configure DATABASE_URL or TABLE_NAME."
                )
            _REPO = DynamoDBRoomRepository(table_name=table_name)

    return _REPO

def _get_header(event: dict, name: str) -> Optional[str]:
    headers = event.get("headers") or {}
    target = name.lower()
    for key, value in headers.items():
        if isinstance(key, str) and key.lower() == target and isinstance(value, str):
            return value.strip() or None
    return None


def _parse_json_body(event: dict) -> dict:
    raw = event.get("body")
    if raw is None or raw == "":
        return {}
    if event.get("isBase64Encoded"):
        try:
            raw = base64.b64decode(raw).decode("utf-8")
        except Exception as exc:
            raise ValueError("Invalid base64 request body.") from exc
    if not isinstance(raw, str):
        raise ValueError("Request body must be JSON.")
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ValueError("Request body must be valid JSON.") from exc
    if not isinstance(data, dict):
        raise ValueError("Request body must be a JSON object.")
    return data


def _authenticate_player(record: dict, token: Optional[str]) -> str:
    if not token:
        raise UnauthorizedError("Missing player token.")
    matched_player_id: Optional[str] = None
    for player_id, stored_hash in record.get("auth_tokens", {}).items():
        if verify_token(token, stored_hash):
            matched_player_id = player_id
    if matched_player_id is None:
        raise UnauthorizedError("Invalid player token.")
    return matched_player_id


def _validate_seed(body: dict) -> Optional[int]:
    if "seed" not in body or body["seed"] is None:
        return None
    seed = body["seed"]
    if isinstance(seed, bool) or not isinstance(seed, int):
        raise ValueError("seed must be an integer.")
    return seed


def _validate_name(body: dict) -> str:
    name = body.get("name", "")
    if not isinstance(name, str):
        raise ValueError("Player name must be text.")
    return name


def _handle_create_room(repo: Any, body: dict) -> dict:
    name = _validate_name(body)
    seed = _validate_seed(body)
    player_id = generate_player_id()
    player_token = generate_player_token()
    token_hash = hash_token(player_token)

    game = create_game(seed=seed)
    add_player(game, player_id, name)

    last_error: Optional[Exception] = None
    for _ in range(MAX_ROOM_CODE_ATTEMPTS):
        room_code = generate_room_code()
        try:
            record = repo.create_room(room_code, game, {player_id: token_hash})
            return response(
                201,
                {
                    "room_code": record["room_code"],
                    "player_id": player_id,
                    "player_token": player_token,
                    "state": public_state(record["game"], viewer_id=player_id),
                },
            )
        except RoomConflictError as exc:
            last_error = exc
    raise RoomConflictError("Could not allocate a unique room code. Please retry.") from last_error


def _handle_get_room(repo: Any, room_code: str, token: Optional[str]) -> dict:
    record = repo.get_room(room_code)
    viewer_id: Optional[str] = None
    if token is not None:
        viewer_id = _authenticate_player(record, token)
    return response(
        200,
        {
            "room_code": record["room_code"],
            "state": public_state(record["game"], viewer_id=viewer_id),
        },
    )


def _handle_join_room(repo: Any, room_code: str, body: dict) -> dict:
    record = repo.get_room(room_code)
    name = _validate_name(body)
    player_id = generate_player_id()
    player_token = generate_player_token()
    token_hash = hash_token(player_token)

    game = record["game"]
    add_player(game, player_id, name)
    auth_tokens: Dict[str, str] = dict(record["auth_tokens"])
    auth_tokens[player_id] = token_hash

    updated = repo.save_room(room_code, game, auth_tokens, expected_version=record["version"])
    return response(
        200,
        {
            "room_code": updated["room_code"],
            "player_id": player_id,
            "player_token": player_token,
            "state": public_state(updated["game"], viewer_id=player_id),
        },
    )


def _handle_set_ready(repo: Any, room_code: str, token: Optional[str], body: dict) -> dict:
    record = repo.get_room(room_code)
    player_id = _authenticate_player(record, token)
    ready = body.get("ready", True)
    if not isinstance(ready, bool):
        raise ValueError("ready must be a boolean.")
    game = record["game"]
    set_ready(game, player_id, ready=ready)
    updated = repo.save_room(
        room_code, game, record["auth_tokens"], expected_version=record["version"]
    )
    return response(
        200,
        {
            "room_code": updated["room_code"],
            "player_id": player_id,
            "ready": ready,
            "state": public_state(updated["game"], viewer_id=player_id),
        },
    )


def _handle_start_game(repo: Any, room_code: str, token: Optional[str]) -> dict:
    record = repo.get_room(room_code)
    player_id = _authenticate_player(record, token)
    game = record["game"]
    start_game(game)
    updated = repo.save_room(
        room_code, game, record["auth_tokens"], expected_version=record["version"]
    )
    return response(
        200,
        {
            "room_code": updated["room_code"],
            "state": public_state(updated["game"], viewer_id=player_id),
        },
    )


def _handle_submit_decision(repo: Any, room_code: str, token: Optional[str], body: dict) -> dict:
    record = repo.get_room(room_code)
    player_id = _authenticate_player(record, token)
    game = record["game"]
    outcome = submit_decision(game, player_id, body)
    round_resolved = False
    if outcome["submitted_count"] == MAX_PLAYERS:
        resolve_round(game)
        round_resolved = True
    updated = repo.save_room(
        room_code, game, record["auth_tokens"], expected_version=record["version"]
    )
    return response(
        200,
        {
            "room_code": updated["room_code"],
            "accepted": True,
            "submitted_count": outcome["submitted_count"],
            "round_resolved": round_resolved,
            "state": public_state(updated["game"], viewer_id=player_id),
        },
    )



def handle_request(event: dict, repo: Any = None) -> dict:
    method = (
        event.get("requestContext", {}).get("http", {}).get("method")
        or event.get("httpMethod", "GET")
    ).upper()

    path = event.get("rawPath") or event.get("path", "/") or "/"
    token = _get_header(event, "x-player-token")

    if method == "OPTIONS":
        return response(200, {"ok": True})

    def require_repo() -> Any:
        return repo if repo is not None else _get_default_repo()

    try:
        if method == "GET" and path.rstrip("/").endswith("/health"):
            return response(200, {
                "ok": True,
                "service": "circuit-breaker-api"
            })

        if method == "GET" and path.rstrip("/").endswith("/buildings"):
            return response(200, {"buildings": building_catalog()})

        if method == "POST" and path.rstrip("/").endswith("/rooms"):
            body = _parse_json_body(event)
            return _handle_create_room(require_repo(), body)

        match_action = _ROOM_ACTION_PATTERN.search(path)

        if match_action and method == "POST":
            room_code = normalize_room_code(match_action.group(1))
            action = match_action.group(2)
            body = _parse_json_body(event)

            if action == "join":
                return _handle_join_room(require_repo(), room_code, body)
            if action == "ready":
                return _handle_set_ready(require_repo(), room_code, token, body)
            if action == "start":
                return _handle_start_game(require_repo(), room_code, token)
            if action == "decision":
                return _handle_submit_decision(require_repo(), room_code, token, body)

        match_room = _ROOM_PATTERN.search(path)

        if match_room and method == "GET":
            room_code = normalize_room_code(match_room.group(1))
            return _handle_get_room(require_repo(), room_code, token)

        return response(404, {"error": "Endpoint not found."})

    except (GameError, ValueError) as exc:
        return response(400, {"error": str(exc)})
    except UnauthorizedError as exc:
        return response(401, {"error": str(exc)})
    except RoomNotFoundError as exc:
        return response(404, {"error": str(exc)})
    except RoomConflictError as exc:
        return response(409, {"error": str(exc)})
    except Exception:
        return response(500, {"error": "Internal server error."})

def lambda_handler(event: dict, context: Any) -> dict:
    return handle_request(event, repo=None)
