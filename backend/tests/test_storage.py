from decimal import Decimal
import pytest

from engine.game_engine import (
    add_player,
    create_game,
    resolve_round,
    set_ready,
    start_game,
    submit_decision,
)
from storage import (
    DynamoDBRoomRepository,
    InMemoryRoomRepository,
    ROOM_CODE_ALPHABET,
    RoomConflictError,
    RoomNotFoundError,
    from_dynamodb,
    generate_player_id,
    generate_player_token,
    generate_room_code,
    hash_token,
    normalize_room_code,
    room_key,
    to_dynamodb,
    verify_token,
)


class FakeConditionalCheckError(Exception):
    def __init__(self):
        super().__init__("Conditional check failed")
        self.response = {"Error": {"Code": "ConditionalCheckFailedException"}}


class FakeDynamoTable:
    """Minimal stand-in for boto3 DynamoDB Table to test DynamoDBRoomRepository locally."""

    def __init__(self):
        self.items = {}
        self.last_put_kwargs = None
        self.last_get_kwargs = None

    def put_item(self, Item, ConditionExpression=None, ExpressionAttributeNames=None, ExpressionAttributeValues=None):
        self.last_put_kwargs = {
            "ConditionExpression": ConditionExpression,
            "ExpressionAttributeNames": ExpressionAttributeNames,
            "ExpressionAttributeValues": ExpressionAttributeValues,
        }
        key = (Item["PK"], Item["SK"])
        existing = self.items.get(key)
        if ConditionExpression and "attribute_not_exists(PK)" in ConditionExpression:
            now = ExpressionAttributeValues[":now"]
            if existing is not None and existing["expires_at"] > now:
                raise FakeConditionalCheckError()
        elif ConditionExpression and "attribute_exists(PK)" in ConditionExpression:
            expected = ExpressionAttributeValues[":expected"]
            now = ExpressionAttributeValues[":now"]
            if existing is None or existing["version"] != expected or existing["expires_at"] <= now:
                raise FakeConditionalCheckError()
        self.items[key] = Item

    def get_item(self, Key, ConsistentRead=False):
        self.last_get_kwargs = {"Key": Key, "ConsistentRead": ConsistentRead}
        item = self.items.get((Key["PK"], Key["SK"]))
        return {"Item": item} if item is not None else {}


class FakeClock:
    def __init__(self, start=1000.0):
        self.now = start

    def __call__(self):
        return self.now


def test_to_and_from_dynamodb_preserve_types():
    sample = {
        "flag_true": True,
        "flag_false": False,
        "count": 4,
        "score": 71.4,
        "zero_float": 0.0,
        "name": "Residential",
        "empty": None,
        "nested": [{"a": 1.5, "b": 2}],
    }
    encoded = to_dynamodb(sample)
    assert encoded["flag_true"] is True
    assert encoded["flag_false"] is False
    assert isinstance(encoded["count"], int) and not isinstance(encoded["count"], bool)
    assert encoded["score"] == Decimal("71.4")
    assert encoded["zero_float"] == Decimal("0.0")
    assert encoded["nested"][0]["a"] == Decimal("1.5")

    decoded = from_dynamodb(encoded)
    assert decoded["flag_true"] is True
    assert decoded["flag_false"] is False
    assert type(decoded["count"]) is int and decoded["count"] == 4
    assert type(decoded["score"]) is float and decoded["score"] == 71.4
    assert type(decoded["zero_float"]) is int and decoded["zero_float"] == 0
    assert decoded["empty"] is None
    assert decoded["nested"] == [{"a": 1.5, "b": 2}]


def test_to_dynamodb_rejects_non_finite_float_and_unknown_type():
    with pytest.raises(ValueError, match="Non-finite"):
        to_dynamodb(float("nan"))
    with pytest.raises(ValueError, match="Non-finite"):
        to_dynamodb(float("inf"))
    with pytest.raises(TypeError, match="Unsupported type"):
        to_dynamodb(object())


def test_room_code_key_and_normalization():
    code = generate_room_code()
    assert len(code) == 6
    assert all(ch in ROOM_CODE_ALPHABET for ch in code)
    assert normalize_room_code("  ab12cd ") == "AB12CD"
    assert room_key("ab12cd") == {"PK": "ROOM#AB12CD", "SK": "STATE"}
    for bad in ("   ", "AB", "TOOLONG1", "AB!234", 123456):
        with pytest.raises(ValueError):
            normalize_room_code(bad)


def test_player_id_and_token_hashing_and_verification():
    pid1 = generate_player_id()
    pid2 = generate_player_id()
    assert pid1.startswith("p_")
    assert pid1 != pid2

    token = generate_player_token()
    stored = hash_token(token)
    assert stored != token
    assert len(stored) == 64  # SHA-256 hex digest
    assert verify_token(token, stored) is True
    assert verify_token(token + "x", stored) is False
    assert verify_token("", stored) is False
    assert verify_token(None, stored) is False
    assert verify_token(token, None) is False


def test_in_memory_repository_crud_versioning_and_ttl():
    clock = FakeClock(start=1000.0)
    repo = InMemoryRoomRepository(clock=clock)
    game = create_game(seed=7)
    tok = hash_token(generate_player_token())

    created = repo.create_room("ab23cd", game, {"p1": tok}, ttl_seconds=60)
    assert created["room_code"] == "AB23CD"
    assert created["version"] == 1
    assert created["expires_at"] == 1060

    # Duplicate active room is rejected.
    with pytest.raises(RoomConflictError):
        repo.create_room("AB23CD", game, {}, ttl_seconds=60)

    # Save with correct version increments to 2.
    loaded = repo.get_room("ab23cd")
    add_player(loaded["game"], "p1", "Alice")
    updated = repo.save_room("AB23CD", loaded["game"], loaded["auth_tokens"], expected_version=1, ttl_seconds=60)
    assert updated["version"] == 2

    # Mutating returned dict does not affect stored state.
    updated["game"]["players"]["p1"]["name"] = "MUTATED"
    reloaded = repo.get_room("AB23CD")
    assert reloaded["game"]["players"]["p1"]["name"] == "Alice"

    # Stale expected_version fails optimistic lock check.
    with pytest.raises(RoomConflictError):
        repo.save_room("AB23CD", reloaded["game"], reloaded["auth_tokens"], expected_version=1)

    # Advance past TTL: room is treated as not found and code can be reused.
    clock.now = 1061.0
    with pytest.raises(RoomNotFoundError):
        repo.get_room("AB23CD")
    recreated = repo.create_room("AB23CD", create_game(seed=9), {}, ttl_seconds=60)
    assert recreated["version"] == 1


def test_in_memory_repository_missing_room():
    repo = InMemoryRoomRepository()
    with pytest.raises(RoomNotFoundError):
        repo.get_room("ZZZZZZ")


def test_full_engine_round_survives_dynamodb_decimal_round_trip():
    repo = InMemoryRoomRepository()
    game = create_game(seed=7)
    ids = ["p1", "p2", "p3", "p4"]
    tokens = {}
    for i, pid in enumerate(ids):
        add_player(game, pid, f"Player {i+1}")
        set_ready(game, pid)
        tokens[pid] = hash_token(generate_player_token())
    start_game(game)

    rec = repo.create_room("WINT99", game, tokens)
    # Persist and reload between every submission and resolution.
    for pid in ids:
        rec = repo.get_room("WINT99")
        submit_decision(rec["game"], pid, {"heating": 2, "essential": 2, "optional": 1})
        rec = repo.save_room("WINT99", rec["game"], rec["auth_tokens"], rec["version"])

    rec = repo.get_room("WINT99")
    result = resolve_round(rec["game"])
    rec = repo.save_room("WINT99", rec["game"], rec["auth_tokens"], rec["version"])

    assert result["round"] == 1
    assert rec["game"]["round"] == 2
    assert isinstance(rec["game"]["players"]["p1"]["score"], (int, float))
    assert isinstance(rec["game"]["temperature_c"], int)


def test_dynamodb_repository_with_fake_table():
    clock = FakeClock(start=2000.0)
    table = FakeDynamoTable()
    repo = DynamoDBRoomRepository(table=table, clock=clock)

    game = create_game(seed=11)
    add_player(game, "p1", "Alice")
    rec = repo.create_room("rm2345", game, {"p1": hash_token("secret")}, ttl_seconds=120)

    assert rec["version"] == 1
    assert table.last_put_kwargs["ExpressionAttributeNames"] == {"#exp": "expires_at"}
    assert "attribute_not_exists(PK)" in table.last_put_kwargs["ConditionExpression"]
    assert ("ROOM#RM2345", "STATE") in table.items
    assert isinstance(table.items[("ROOM#RM2345", "STATE")]["game"]["players"]["p1"]["score"], Decimal)

    loaded = repo.get_room("rm2345")
    assert table.last_get_kwargs == {"Key": {"PK": "ROOM#RM2345", "SK": "STATE"}, "ConsistentRead": True}
    assert loaded["room_code"] == "RM2345"

    # Duplicate creation raises RoomConflictError.
    with pytest.raises(RoomConflictError):
        repo.create_room("RM2345", game, {})

    # Valid update increments version and uses attribute_name alias for reserved keyword.
    saved = repo.save_room("RM2345", loaded["game"], loaded["auth_tokens"], expected_version=1, ttl_seconds=120)
    assert saved["version"] == 2
    assert table.last_put_kwargs["ExpressionAttributeNames"] == {"#v": "version", "#exp": "expires_at"}

    # Stale update raises RoomConflictError.
    with pytest.raises(RoomConflictError):
        repo.save_room("RM2345", loaded["game"], loaded["auth_tokens"], expected_version=1)

    # Expired room raises RoomNotFoundError.
    clock.now = 2121.0
    with pytest.raises(RoomNotFoundError):
        repo.get_room("RM2345")
