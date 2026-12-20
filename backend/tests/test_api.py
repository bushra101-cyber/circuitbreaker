import base64
import json

from lambda_function import handle_request, lambda_handler
from storage import InMemoryRoomRepository, RoomConflictError


def make_event(method: str, path: str, body=None, headers=None, base64_body: bool = False) -> dict:
    raw_body = None
    if isinstance(body, str):
        raw_body = body
    elif body is not None:
        raw_body = json.dumps(body)
    if base64_body and raw_body is not None:
        raw_body = base64.b64encode(raw_body.encode("utf-8")).decode("utf-8")
    return {
        "requestContext": {"http": {"method": method}},
        "rawPath": path,
        "headers": headers or {},
        "body": raw_body,
        "isBase64Encoded": base64_body,
    }


def parse(res: dict) -> tuple[int, dict]:
    return res["statusCode"], json.loads(res["body"])


def setup_four_player_room(repo, seed=7):
    status, created = parse(handle_request(make_event("POST", "/rooms", {"name": "Alice", "seed": seed}), repo))
    assert status == 201
    code = created["room_code"]
    players = [
        {"id": created["player_id"], "token": created["player_token"], "name": "Alice"}
    ]
    for name in ("Bob", "Cara", "Dan"):
        s, joined = parse(handle_request(make_event("POST", f"/rooms/{code}/join", {"name": name}), repo))
        assert s == 200
        players.append({"id": joined["player_id"], "token": joined["player_token"], "name": name})
    return code, players


def test_health_buildings_and_options_work_without_table_name():
    res_opt = lambda_handler(make_event("OPTIONS", "/rooms/ABC123/decision"), None)
    assert res_opt["statusCode"] == 200
    assert "x-player-token" in res_opt["headers"]["Access-Control-Allow-Headers"]

    status, health = parse(lambda_handler(make_event("GET", "/health"), None))
    assert status == 200
    assert health == {"ok": True, "service": "circuit-breaker-api"}

    status, catalog = parse(lambda_handler(make_event("GET", "/buildings"), None))
    assert status == 200
    assert set(catalog["buildings"]) == {"RESIDENTIAL", "HOSPITAL", "SHELTER", "COMMERCIAL"}


def test_unknown_route_returns_404():
    repo = InMemoryRoomRepository()
    status, data = parse(handle_request(make_event("GET", "/unknown"), repo))
    assert status == 404
    assert "error" in data


def test_create_join_and_fifth_player_rejected():
    repo = InMemoryRoomRepository()
    code, players = setup_four_player_room(repo)
    assert len(code) == 6
    assert len(players) == 4
    # Token is returned on create/join, but never stored in public state.
    s, room = parse(handle_request(make_event("GET", f"/rooms/{code}"), repo))
    assert s == 200
    assert "auth_tokens" not in json.dumps(room)
    assert players[0]["token"] not in json.dumps(room)

    s5, err = parse(handle_request(make_event("POST", f"/rooms/{code}/join", {"name": "Eve"}), repo))
    assert s5 == 400
    assert "full" in err["error"].lower()


def test_invalid_json_and_base64_body():
    repo = InMemoryRoomRepository()
    s_bad, _ = parse(handle_request(make_event("POST", "/rooms", body="{bad json"), repo))
    assert s_bad == 400

    s_list, _ = parse(handle_request(make_event("POST", "/rooms", body=[1, 2, 3]), repo))
    assert s_list == 400

    s_b64, data = parse(
        handle_request(make_event("POST", "/rooms", body={"name": "Zoe"}, base64_body=True), repo)
    )
    assert s_b64 == 201
    assert data["state"]["players"][0]["name"] == "Zoe"


def test_auth_required_and_case_insensitive_header():
    repo = InMemoryRoomRepository()
    code, players = setup_four_player_room(repo)

    # Missing token rejected on protected routes.
    s_ready, _ = parse(handle_request(make_event("POST", f"/rooms/{code}/ready", {"ready": True}), repo))
    assert s_ready == 401
    s_start, _ = parse(handle_request(make_event("POST", f"/rooms/{code}/start"), repo))
    assert s_start == 401
    s_dec, _ = parse(
        handle_request(make_event("POST", f"/rooms/{code}/decision", {"heating": 2, "essential": 2, "optional": 1}), repo)
    )
    assert s_dec == 401

    # Invalid token rejected even on GET /rooms/{code} when provided.
    s_get_bad, _ = parse(
        handle_request(make_event("GET", f"/rooms/{code}", headers={"x-player-token": "wrong"}), repo)
    )
    assert s_get_bad == 401

    # Mixed-case header name works.
    s_ok, data = parse(
        handle_request(
            make_event("POST", f"/rooms/{code}/ready", {"ready": True}, headers={"X-Player-Token": players[0]["token"]}),
            repo,
        )
    )
    assert s_ok == 200
    assert data["ready"] is True
    assert data["player_id"] == players[0]["id"]


def test_get_room_protects_private_objectives_and_pending_decisions():
    repo = InMemoryRoomRepository()
    code, players = setup_four_player_room(repo)
    for p in players:
        s, _ = parse(
            handle_request(
                make_event("POST", f"/rooms/{code}/ready", {"ready": True}, headers={"x-player-token": p["token"]}),
                repo,
            )
        )
        assert s == 200
    s_start, _ = parse(
        handle_request(make_event("POST", f"/rooms/{code}/start", headers={"x-player-token": players[0]["token"]}), repo)
    )
    assert s_start == 200

    # Player 0 submits a decision.
    s_dec, dec = parse(
        handle_request(
            make_event(
                "POST",
                f"/rooms/{code}/decision",
                {"heating": 3, "essential": 3, "optional": 0},
                headers={"x-player-token": players[0]["token"]},
            ),
            repo,
        )
    )
    assert s_dec == 200
    assert dec["round_resolved"] is False
    assert dec["submitted_count"] == 1

    # Unauthenticated GET sees no private objectives, specs or decisions.
    s_pub, pub = parse(handle_request(make_event("GET", f"/rooms/{code}"), repo))
    assert s_pub == 200
    for pl in pub["state"]["players"]:
        assert "private_objective" not in pl
        assert "building_spec" not in pl
        assert "decision" not in pl

    # Player 1 sees own private info, NOT Player 0's objective or pending decision.
    s_p1, p1_view = parse(
        handle_request(make_event("GET", f"/rooms/{code}", headers={"x-player-token": players[1]["token"]}), repo)
    )
    assert s_p1 == 200
    p0_seen = next(pl for pl in p1_view["state"]["players"] if pl["player_id"] == players[0]["id"])
    p1_seen = next(pl for pl in p1_view["state"]["players"] if pl["player_id"] == players[1]["id"])
    assert p0_seen["submitted"] is True
    assert "decision" not in p0_seen
    assert "private_objective" not in p0_seen
    assert "building_spec" not in p0_seen
    assert "private_objective" in p1_seen
    assert "building_spec" in p1_seen


def test_full_six_round_game_auto_resolves_via_api():
    repo = InMemoryRoomRepository()
    code, players = setup_four_player_room(repo, seed=7)
    for p in players:
        parse(
            handle_request(
                make_event("POST", f"/rooms/{code}/ready", {"ready": True}, headers={"x-player-token": p["token"]}),
                repo,
            )
        )
    s_start, _ = parse(
        handle_request(make_event("POST", f"/rooms/{code}/start", headers={"x-player-token": players[0]["token"]}), repo)
    )
    assert s_start == 200

    for round_num in range(1, 7):
        for i, p in enumerate(players):
            s, out = parse(
                handle_request(
                    make_event(
                        "POST",
                        f"/rooms/{code}/decision",
                        {"heating": 2, "essential": 2, "optional": 1},
                        headers={"x-player-token": p["token"]},
                    ),
                    repo,
                )
            )
            assert s == 200
            if i < 3:
                assert out["round_resolved"] is False
            else:
                assert out["round_resolved"] is True
                assert out["state"]["last_result"]["round"] == round_num

    s_final, final = parse(
        handle_request(make_event("GET", f"/rooms/{code}", headers={"x-player-token": players[0]["token"]}), repo)
    )
    assert s_final == 200
    assert final["state"]["status"] == "COMPLETED"
    assert len(final["state"]["history"]) == 6


def test_missing_room_returns_404_and_conflict_returns_409():
    repo = InMemoryRoomRepository()
    s_missing, _ = parse(handle_request(make_event("GET", "/rooms/NOPE99"), repo))
    assert s_missing == 404

    class AlwaysConflictRepo(InMemoryRoomRepository):
        def save_room(self, *args, **kwargs):
            raise RoomConflictError("Version mismatch")

    conflict_repo = AlwaysConflictRepo()
    s_created, created = parse(handle_request(make_event("POST", "/rooms", {"name": "Alice"}), conflict_repo))
    assert s_created == 201
    s_conflict, err = parse(
        handle_request(make_event("POST", f"/rooms/{created['room_code']}/join", {"name": "Bob"}), conflict_repo)
    )
    assert s_conflict == 409
    assert "version mismatch" in err["error"].lower()


def test_invalid_seed_and_ready_types_return_400():
    repo = InMemoryRoomRepository()
    s_seed, _ = parse(handle_request(make_event("POST", "/rooms", {"name": "Alice", "seed": True}), repo))
    assert s_seed == 400
    s_seed_str, _ = parse(handle_request(make_event("POST", "/rooms", {"name": "Alice", "seed": "abc"}), repo))
    assert s_seed_str == 400

    s_created, created = parse(handle_request(make_event("POST", "/rooms", {"name": "Alice"}), repo))
    assert s_created == 201
    s_ready, _ = parse(
        handle_request(
            make_event(
                "POST",
                f"/rooms/{created['room_code']}/ready",
                {"ready": "yes"},
                headers={"x-player-token": created["player_token"]},
            ),
            repo,
        )
    )
    assert s_ready == 400


def test_invalid_room_code_and_non_string_name_return_400():
    repo = InMemoryRoomRepository()
    for bad_path in ("/rooms/BAD", "/rooms/TOOLONG99", "/rooms/AB!234"):
        status, err = parse(handle_request(make_event("GET", bad_path), repo))
        assert status == 400
        assert "6 letters or numbers" in err["error"]

    status_join, _ = parse(handle_request(make_event("POST", "/rooms/SHORT/join", {"name": "Bob"}), repo))
    assert status_join == 400

    status_num, err_num = parse(handle_request(make_event("POST", "/rooms", {"name": 123}), repo))
    assert status_num == 400
    assert "text" in err_num["error"].lower()

    status_list, _ = parse(handle_request(make_event("POST", "/rooms", {"name": ["Alice"]}), repo))
    assert status_list == 400


def test_client_cannot_spoof_player_id_or_score_or_double_submit():
    repo = InMemoryRoomRepository()
    # Client-supplied player_id and score are ignored on create/join.
    s_c, created = parse(
        handle_request(
            make_event("POST", "/rooms", {"name": "Alice", "player_id": "admin", "score": 9999, "seed": 7}),
            repo,
        )
    )
    assert s_c == 201
    assert created["player_id"] != "admin"
    assert created["state"]["players"][0]["score"] == 0.0

    code = created["room_code"]
    players = [{"id": created["player_id"], "token": created["player_token"]}]
    for name in ("Bob", "Cara", "Dan"):
        s_j, joined = parse(
            handle_request(
                make_event("POST", f"/rooms/{code}/join", {"name": name, "player_id": "spoof", "score": 500}),
                repo,
            )
        )
        assert s_j == 200
        assert joined["player_id"] != "spoof"
        players.append({"id": joined["player_id"], "token": joined["player_token"]})

    for p in players:
        s_r, _ = parse(
            handle_request(
                make_event("POST", f"/rooms/{code}/ready", {"ready": True}, headers={"x-player-token": p["token"]}),
                repo,
            )
        )
        assert s_r == 200
    s_st, _ = parse(
        handle_request(make_event("POST", f"/rooms/{code}/start", headers={"x-player-token": players[0]["token"]}), repo)
    )
    assert s_st == 200

    # Extra spoofed fields inside decision payload are rejected with 400.
    s_extra, _ = parse(
        handle_request(
            make_event(
                "POST",
                f"/rooms/{code}/decision",
                {"heating": 2, "essential": 2, "optional": 1, "score": 999, "player_id": players[1]["id"]},
                headers={"x-player-token": players[0]["token"]},
            ),
            repo,
        )
    )
    assert s_extra == 400

    # First valid submission succeeds; duplicate submission is rejected with 400.
    s_ok, out1 = parse(
        handle_request(
            make_event(
                "POST",
                f"/rooms/{code}/decision",
                {"heating": 2, "essential": 2, "optional": 1},
                headers={"x-player-token": players[0]["token"]},
            ),
            repo,
        )
    )
    assert s_ok == 200 and out1["submitted_count"] == 1
    s_dup, _ = parse(
        handle_request(
            make_event(
                "POST",
                f"/rooms/{code}/decision",
                {"heating": 2, "essential": 2, "optional": 1},
                headers={"x-player-token": players[0]["token"]},
            ),
            repo,
        )
    )
    assert s_dup == 400

    # Remaining 3 players submit; round resolves exactly once on the 4th valid submission.
    for idx in (1, 2, 3):
        s_sub, out = parse(
            handle_request(
                make_event(
                    "POST",
                    f"/rooms/{code}/decision",
                    {"heating": 2, "essential": 2, "optional": 1},
                    headers={"x-player-token": players[idx]["token"]},
                ),
                repo,
            )
        )
        assert s_sub == 200
        assert out["round_resolved"] is (idx == 3)

    s_room, room = parse(handle_request(make_event("GET", f"/rooms/{code}"), repo))
    assert s_room == 200
    assert len(room["state"]["history"]) == 1
    assert room["state"]["round"] == 2

