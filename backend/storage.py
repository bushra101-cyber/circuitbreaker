"""DynamoDB persistence layer and security helpers for Circuit Breaker.

Uses a single-item-per-room layout matching infrastructure/template.yaml:
  - PK: "ROOM#<room_code>"
  - SK: "STATE"
  - expires_at: Unix timestamp used by DynamoDB TTL

boto3 is imported lazily inside DynamoDBRoomRepository so local tests can run
without AWS dependencies installed.
"""
from decimal import Decimal
import hashlib
import hmac
import math
import re
import secrets
import time
from typing import Any, Callable, Dict, Optional

ROOM_CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # Excludes 0/O/1/I for readability
DEFAULT_ROOM_CODE_LENGTH = 6
DEFAULT_TTL_SECONDS = 24 * 60 * 60  # 24 hours
_ROOM_CODE_REGEX = re.compile(r"^[A-Z0-9]{6}$")


class RoomNotFoundError(LookupError):
    """Raised when a room does not exist or has expired."""


class RoomConflictError(RuntimeError):
    """Raised on duplicate room codes or concurrent update version conflicts."""


class UnauthorizedError(PermissionError):
    """Raised when a player token is missing or does not match."""


def normalize_room_code(room_code: str) -> str:
    if not isinstance(room_code, str):
        raise ValueError("Room code must be a string.")
    code = room_code.strip().upper()
    if not code:
        raise ValueError("Room code is required.")
    if not _ROOM_CODE_REGEX.match(code):
        raise ValueError("Room code must be 6 letters or numbers.")
    return code


def room_key(room_code: str) -> Dict[str, str]:
    return {"PK": f"ROOM#{normalize_room_code(room_code)}", "SK": "STATE"}


def generate_room_code(length: int = DEFAULT_ROOM_CODE_LENGTH) -> str:
    return "".join(secrets.choice(ROOM_CODE_ALPHABET) for _ in range(length))


def generate_player_id() -> str:
    return f"p_{secrets.token_hex(6)}"


def generate_player_token() -> str:
    return secrets.token_urlsafe(32)


def hash_token(token: str) -> str:
    if not token or not isinstance(token, str):
        raise ValueError("Token must be a non-empty string.")
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def verify_token(provided_token: Optional[str], stored_hash: Optional[str]) -> bool:
    if not provided_token or not stored_hash:
        return False
    if not isinstance(provided_token, str) or not isinstance(stored_hash, str):
        return False
    candidate_hash = hash_token(provided_token)
    return hmac.compare_digest(candidate_hash, stored_hash)


def to_dynamodb(value: Any) -> Any:
    """Recursively convert Python values to DynamoDB-compatible types.

    floats become Decimal(str(value)); bool is checked before int because
    isinstance(True, int) is True in Python.
    """
    if isinstance(value, bool):
        return value
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError("Non-finite float values cannot be stored in DynamoDB.")
        return Decimal(str(value))
    if isinstance(value, Decimal):
        return value
    if isinstance(value, dict):
        return {str(k): to_dynamodb(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [to_dynamodb(v) for v in value]
    if value is None or isinstance(value, str):
        return value
    raise TypeError(f"Unsupported type for DynamoDB serialization: {type(value).__name__}")


def from_dynamodb(value: Any) -> Any:
    """Recursively convert DynamoDB Decimals back into Python int or float.

    Whole numbers become int so strict isinstance(x, int) checks in the game
    engine continue to pass after loading from DynamoDB.
    """
    if isinstance(value, Decimal):
        if value == value.to_integral_value():
            return int(value)
        return float(value)
    if isinstance(value, dict):
        return {k: from_dynamodb(v) for k, v in value.items()}
    if isinstance(value, list):
        return [from_dynamodb(v) for v in value]
    return value


def _is_conditional_check_failed(exc: Exception) -> bool:
    response = getattr(exc, "response", None)
    if not isinstance(response, dict):
        return False
    return response.get("Error", {}).get("Code") == "ConditionalCheckFailedException"


def _build_record(
    room_code: str,
    game: dict,
    auth_tokens: Dict[str, str],
    version: int,
    expires_at: int,
) -> dict:
    key = room_key(room_code)
    return {
        "PK": key["PK"],
        "SK": key["SK"],
        "room_code": normalize_room_code(room_code),
        "game": to_dynamodb(game),
        "auth_tokens": to_dynamodb(dict(auth_tokens)),
        "version": version,
        "expires_at": int(expires_at),
    }


def _unpack_record(item: dict) -> dict:
    data = from_dynamodb(item)
    return {
        "room_code": data["room_code"],
        "game": data["game"],
        "auth_tokens": dict(data.get("auth_tokens", {})),
        "version": int(data["version"]),
        "expires_at": int(data["expires_at"]),
    }


class DynamoDBRoomRepository:
    """DynamoDB-backed room store with optimistic locking and TTL enforcement."""

    def __init__(
        self,
        table_name: Optional[str] = None,
        table: Any = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        if table is None:
            if not table_name:
                raise ValueError("Provide either table_name or an initialized table object.")
            import boto3  # Preinstalled in AWS Lambda Python 3.12 runtime

            table = boto3.resource("dynamodb").Table(table_name)
        self._table = table
        self._clock = clock

    def create_room(
        self,
        room_code: str,
        game: dict,
        auth_tokens: Dict[str, str],
        ttl_seconds: int = DEFAULT_TTL_SECONDS,
    ) -> dict:
        code = normalize_room_code(room_code)
        now = int(self._clock())
        expires_at = now + int(ttl_seconds)
        item = _build_record(code, game, auth_tokens, version=1, expires_at=expires_at)
        try:
            self._table.put_item(
                Item=item,
                ConditionExpression="attribute_not_exists(PK) OR #exp <= :now",
                ExpressionAttributeNames={"#exp": "expires_at"},
                ExpressionAttributeValues={":now": now},
            )
        except Exception as exc:
            if _is_conditional_check_failed(exc):
                raise RoomConflictError(f"Room {code} already exists.") from exc
            raise
        return _unpack_record(item)

    def get_room(self, room_code: str) -> dict:
        code = normalize_room_code(room_code)
        result = self._table.get_item(Key=room_key(code), ConsistentRead=True)
        item = result.get("Item")
        if not item:
            raise RoomNotFoundError(f"Room {code} was not found.")
        record = _unpack_record(item)
        if record["expires_at"] <= int(self._clock()):
            raise RoomNotFoundError(f"Room {code} has expired.")
        return record

    def save_room(
        self,
        room_code: str,
        game: dict,
        auth_tokens: Dict[str, str],
        expected_version: int,
        ttl_seconds: int = DEFAULT_TTL_SECONDS,
    ) -> dict:
        code = normalize_room_code(room_code)
        now = int(self._clock())
        next_version = int(expected_version) + 1
        expires_at = now + int(ttl_seconds)
        item = _build_record(code, game, auth_tokens, version=next_version, expires_at=expires_at)
        try:
            self._table.put_item(
                Item=item,
                ConditionExpression="attribute_exists(PK) AND #v = :expected AND #exp > :now",
                ExpressionAttributeNames={"#v": "version", "#exp": "expires_at"},
                ExpressionAttributeValues={":expected": int(expected_version), ":now": now},
            )
        except Exception as exc:
            if _is_conditional_check_failed(exc):
                raise RoomConflictError(
                    f"Room {code} was updated by another request. Please retry."
                ) from exc
            raise
        return _unpack_record(item)


class InMemoryRoomRepository:
    """Local fake repository enforcing the same Decimal round-trip, TTL and version checks."""

    def __init__(self, clock: Callable[[], float] = time.time) -> None:
        self._items: Dict[tuple[str, str], dict] = {}
        self._clock = clock

    def create_room(
        self,
        room_code: str,
        game: dict,
        auth_tokens: Dict[str, str],
        ttl_seconds: int = DEFAULT_TTL_SECONDS,
    ) -> dict:
        code = normalize_room_code(room_code)
        now = int(self._clock())
        key = (f"ROOM#{code}", "STATE")
        existing = self._items.get(key)
        if existing and int(existing["expires_at"]) > now:
            raise RoomConflictError(f"Room {code} already exists.")
        item = _build_record(code, game, auth_tokens, version=1, expires_at=now + int(ttl_seconds))
        self._items[key] = item
        return _unpack_record(item)

    def get_room(self, room_code: str) -> dict:
        code = normalize_room_code(room_code)
        key = (f"ROOM#{code}", "STATE")
        item = self._items.get(key)
        if not item:
            raise RoomNotFoundError(f"Room {code} was not found.")
        record = _unpack_record(item)
        if record["expires_at"] <= int(self._clock()):
            raise RoomNotFoundError(f"Room {code} has expired.")
        return record

    def save_room(
        self,
        room_code: str,
        game: dict,
        auth_tokens: Dict[str, str],
        expected_version: int,
        ttl_seconds: int = DEFAULT_TTL_SECONDS,
    ) -> dict:
        code = normalize_room_code(room_code)
        now = int(self._clock())
        key = (f"ROOM#{code}", "STATE")
        existing = self._items.get(key)
        if not existing or int(existing["expires_at"]) <= now:
            raise RoomConflictError(f"Room {code} was not found or has expired.")
        if int(existing["version"]) != int(expected_version):
            raise RoomConflictError(
                f"Room {code} was updated by another request. Please retry."
            )
        next_version = int(expected_version) + 1
        item = _build_record(
            code, game, auth_tokens, version=next_version, expires_at=now + int(ttl_seconds)
        )
        self._items[key] = item
        return _unpack_record(item)

class PostgresRoomRepository:
    """PostgreSQL-backed room storage for hosted deployments."""

    def __init__(self, database_url: Optional[str] = None, clock=time.time):
        import os

        self.database_url = database_url or os.environ.get("DATABASE_URL")
        if not self.database_url:
            raise RuntimeError("DATABASE_URL environment variable is not configured.")
        self.clock = clock

    def _connect(self):
        import psycopg
        return psycopg.connect(self.database_url)

    def _ensure_table(self, conn):
        with conn.cursor() as cur:
            cur.execute("""
                CREATE TABLE IF NOT EXISTS circuit_breaker_rooms (
                    room_code VARCHAR(6) PRIMARY KEY,
                    game JSONB NOT NULL,
                    auth_tokens JSONB NOT NULL,
                    version BIGINT NOT NULL DEFAULT 1,
                    expires_at BIGINT NOT NULL
                )
            """)

    def create_room(
        self, room_code, game, auth_tokens,
        ttl_seconds=DEFAULT_TTL_SECONDS
    ):
        from psycopg.types.json import Jsonb

        room_code = normalize_room_code(room_code)
        expires_at = int(self.clock()) + ttl_seconds

        with self._connect() as conn:
            self._ensure_table(conn)
            with conn.cursor() as cur:
                cur.execute("""
                    INSERT INTO circuit_breaker_rooms
                        (room_code, game, auth_tokens, version, expires_at)
                    VALUES (%s, %s, %s, 1, %s)
                    ON CONFLICT (room_code) DO NOTHING
                    RETURNING room_code, game, auth_tokens, version, expires_at
                """, (room_code, Jsonb(game), Jsonb(auth_tokens), expires_at))
                row = cur.fetchone()

        if row is None:
            raise RoomConflictError("Room code already exists.")

        return {
            "room_code": row[0],
            "game": row[1],
            "auth_tokens": row[2],
            "version": row[3],
            "expires_at": row[4],
        }

    def get_room(self, room_code):
        room_code = normalize_room_code(room_code)

        with self._connect() as conn:
            self._ensure_table(conn)
            with conn.cursor() as cur:
                cur.execute("""
                    SELECT room_code, game, auth_tokens, version, expires_at
                    FROM circuit_breaker_rooms
                    WHERE room_code = %s
                """, (room_code,))
                row = cur.fetchone()

                if row is None:
                    raise RoomNotFoundError("Room not found.")

                if row[4] <= int(self.clock()):
                    cur.execute("""
                        DELETE FROM circuit_breaker_rooms
                        WHERE room_code = %s
                    """, (room_code,))
                    raise RoomNotFoundError("Room has expired.")

        return {
            "room_code": row[0],
            "game": row[1],
            "auth_tokens": row[2],
            "version": row[3],
            "expires_at": row[4],
        }

    def save_room(
        self, room_code, game, auth_tokens,
        expected_version,
        ttl_seconds=DEFAULT_TTL_SECONDS
    ):
        from psycopg.types.json import Jsonb

        room_code = normalize_room_code(room_code)
        expires_at = int(self.clock()) + ttl_seconds

        with self._connect() as conn:
            self._ensure_table(conn)
            with conn.cursor() as cur:
                cur.execute("""
                    UPDATE circuit_breaker_rooms
                    SET game = %s,
                        auth_tokens = %s,
                        version = version + 1,
                        expires_at = %s
                    WHERE room_code = %s
                      AND version = %s
                      AND expires_at > %s
                    RETURNING room_code, game, auth_tokens, version, expires_at
                """, (
                    Jsonb(game),
                    Jsonb(auth_tokens),
                    expires_at,
                    room_code,
                    expected_version,
                    int(self.clock()),
                ))
                row = cur.fetchone()

                if row is None:
                    cur.execute("""
                        SELECT expires_at
                        FROM circuit_breaker_rooms
                        WHERE room_code = %s
                    """, (room_code,))
                    existing = cur.fetchone()

                    if existing is None or existing[0] <= int(self.clock()):
                        raise RoomNotFoundError("Room not found or expired.")

                    raise RoomConflictError(
                        "Room was updated by another player. Please refresh and retry."
                    )

        return {
            "room_code": row[0],
            "game": row[1],
            "auth_tokens": row[2],
            "version": row[3],
            "expires_at": row[4],
        }
