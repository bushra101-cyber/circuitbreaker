import pytest
from engine.game_engine import (
    BUILDINGS,
    EVENTS,
    GameError,
    OBJECTIVE_BONUS,
    SHELTER_COMMUNITY_BONUS,
    add_player,
    cold_heating_delta,
    create_game,
    effective_heating_need_for,
    public_state,
    resolve_round,
    set_ready,
    start_game,
    submit_decision,
)


def event_by_id(event_id: str) -> dict:
    event = next(e for e in EVENTS if e["id"] == event_id)
    copied = dict(event)
    copied["building_heating_deltas"] = dict(event.get("building_heating_deltas", {}))
    return copied


def set_round_event(game: dict, event_id: str, temperature_c: int) -> None:
    """Helper to force a specific event and temperature for deterministic unit tests."""
    event = event_by_id(event_id)
    game["current_event"] = event
    game["base_temperature_c"] = temperature_c - event.get("temperature_delta", 0)
    game["temperature_c"] = temperature_c


def role_player_map(game: dict) -> dict:
    return {p["building_type"]: pid for pid, p in game["players"].items()}


def ready_game(seed=7):
    game = create_game(seed=seed)
    ids = ["p1", "p2", "p3", "p4"]
    for i, pid in enumerate(ids):
        add_player(game, pid, f"Player {i+1}")
        set_ready(game, pid)
    start_game(game)
    return game, ids


def decisions_for(game, ids):
    for pid in ids:
        # A valid, modest allocation for every role.
        submit_decision(game, pid, {"heating": 2, "essential": 2, "optional": 1})

def test_game_requires_four_players():
    game = create_game()
    add_player(game, "p1", "A")
    set_ready(game, "p1")
    with pytest.raises(GameError, match="Exactly four"):
        start_game(game)

def test_fifth_player_is_rejected():
    game = create_game()
    for i in range(4):
        add_player(game, f"p{i}", f"Player {i}")
    with pytest.raises(GameError, match="full"):
        add_player(game, "p5", "Fifth")

def test_four_unique_roles_and_private_objectives():
    game = create_game()
    for i in range(4):
        add_player(game, f"p{i}", f"Player {i}")
    roles = {p["building_type"] for p in game["players"].values()}
    assert len(roles) == 4
    state = public_state(game, "p0")
    own = next(p for p in state["players"] if p["player_id"] == "p0")
    others = [p for p in state["players"] if p["player_id"] != "p0"]
    assert "private_objective" in own
    assert all("private_objective" not in p for p in others)

def test_all_players_must_be_ready():
    game = create_game()
    for i in range(4):
        add_player(game, f"p{i}", f"Player {i}")
    with pytest.raises(GameError, match="ready"):
        start_game(game)

def test_round_resolves_after_four_valid_decisions():
    game, ids = ready_game()
    decisions_for(game, ids)
    result = resolve_round(game)
    assert result["round"] == 1
    assert result["total_demand"] == 20
    assert result["overload"] == 0
    assert 0 <= result["neighbourhood_score"] <= 100
    assert len(result["buildings"]) == 4

def test_cannot_resolve_before_everyone_submits():
    game, ids = ready_game()
    submit_decision(game, ids[0], {"heating": 2, "essential": 2, "optional": 1})
    with pytest.raises(GameError, match="all four"):
        resolve_round(game)

def test_duplicate_submission_is_rejected():
    game, ids = ready_game()
    allocation = {"heating": 2, "essential": 2, "optional": 1}
    submit_decision(game, ids[0], allocation)
    with pytest.raises(GameError, match="already submitted"):
        submit_decision(game, ids[0], allocation)

def test_invalid_or_excessive_allocations_are_rejected():
    game, ids = ready_game()
    with pytest.raises(GameError):
        submit_decision(game, ids[0], {"heating": -1, "essential": 2, "optional": 1})
    with pytest.raises(GameError):
        submit_decision(game, ids[0], {"heating": 9, "essential": 2, "optional": 1})

def test_overload_is_calculated():
    game, ids = ready_game()
    expected_total = sum(BUILDINGS[game["players"][pid]["building_type"]]["max_allocation"] for pid in ids)
    assert expected_total == 33
    for pid in ids:
        role = game["players"][pid]["building_type"]
        spec = BUILDINGS[role]
        # Use each building's maximum legal allocation to force a grid overload.
        essential = min(3, spec["essential"] + 3)
        heating = min(5, spec["heating_need"] + 3, spec["max_allocation"] - essential)
        optional = spec["max_allocation"] - essential - heating
        submit_decision(game, pid, {"heating": heating, "essential": essential, "optional": optional})
    result = resolve_round(game)
    expected_overload = max(0, 33 - result["capacity"])
    expected_stability = round(max(0.0, min(100.0, 100 - (expected_overload / result["capacity"]) * 100)), 1)
    assert result["total_demand"] == 33
    assert result["overload"] == expected_overload
    assert result["overload"] > 0
    assert result["grid_stability"] == expected_stability
    assert result["grid_stability"] < 100


def test_six_round_game_completes():
    game, ids = ready_game()
    for _ in range(6):
        for pid in ids:
            submit_decision(game, pid, {"heating": 2, "essential": 2, "optional": 1})
        resolve_round(game)
    assert game["status"] == "COMPLETED"
    assert len(game["history"]) == 6
    with pytest.raises(GameError):
        submit_decision(game, ids[0], {"heating": 2, "essential": 2, "optional": 1})


def test_engine_is_deterministic_for_same_seed():
    g1, ids1 = ready_game(seed=42)
    g2, ids2 = ready_game(seed=42)
    assert g1["event_order"] == g2["event_order"]
    assert g1["temperature_c"] == g2["temperature_c"]
    decisions_for(g1, ids1)
    decisions_for(g2, ids2)
    assert resolve_round(g1) == resolve_round(g2)


def test_community_event_only_raises_shelter_demand():
    event = event_by_id("COMMUNITY_EVENT")
    assert event["heating_delta"] == 0
    assert event["temperature_delta"] == 0
    assert event["building_heating_deltas"] == {"SHELTER": 1}
    temp = 4  # mild -> cold_heating_delta == 0
    assert effective_heating_need_for("RESIDENTIAL", temp, event) == BUILDINGS["RESIDENTIAL"]["heating_need"]
    assert effective_heating_need_for("HOSPITAL", temp, event) == BUILDINGS["HOSPITAL"]["heating_need"]
    assert effective_heating_need_for("COMMERCIAL", temp, event) == BUILDINGS["COMMERCIAL"]["heating_need"]
    assert effective_heating_need_for("SHELTER", temp, event) == BUILDINGS["SHELTER"]["heating_need"] + 1


def test_cold_weather_demand_and_no_double_counting():
    assert cold_heating_delta(4) == 0
    assert cold_heating_delta(3) == 0
    assert cold_heating_delta(2) == 1
    assert cold_heating_delta(1) == 1
    assert cold_heating_delta(0) == 2
    assert cold_heating_delta(-3) == 2

    cold_snap = event_by_id("COLD_SNAP")
    clear_skies = event_by_id("CLEAR_SKIES")
    # Weather events act through temperature_delta, not heating_delta, preventing double counting.
    assert cold_snap["heating_delta"] == 0
    assert cold_snap["temperature_delta"] == -2
    assert clear_skies["heating_delta"] == 0
    assert clear_skies["temperature_delta"] == 2

    # Mild base 4°C -> COLD_SNAP drops round temp to 2°C -> +1 heating demand (not +3).
    temp_during_cold_snap = 4 + cold_snap["temperature_delta"]
    assert temp_during_cold_snap == 2
    assert effective_heating_need_for("RESIDENTIAL", temp_during_cold_snap, cold_snap) == (
        BUILDINGS["RESIDENTIAL"]["heating_need"] + 1
    )

    # Round progression cools base_temperature_c by 1°C per round and applies each event's temp delta.
    game, ids = ready_game(seed=7)
    game["event_order"] = [
        event_by_id("QUIET_NIGHT"),
        event_by_id("COLD_SNAP"),
        event_by_id("CLEAR_SKIES"),
        event_by_id("TRANSFORMER_STRAIN"),
        event_by_id("COMMUNITY_EVENT"),
        event_by_id("PEAK_HOUR"),
    ]
    game["base_temperature_c"] = 4
    game["current_event"] = game["event_order"][0]
    game["temperature_c"] = 4

    observed_temps = [game["temperature_c"]]
    observed_cold_deltas = []
    for _ in range(5):
        decisions_for(game, ids)
        res = resolve_round(game)
        observed_cold_deltas.append(res["cold_heating_delta"])
        observed_temps.append(game["temperature_c"])
    assert observed_temps == [4, 1, 4, 1, 0, -1]
    assert observed_cold_deltas == [0, 1, 0, 1, 2]


def test_role_specific_private_objectives_met_and_scored():
    game, _ = ready_game(seed=7)
    roles = role_player_map(game)
    set_round_event(game, "QUIET_NIGHT", temperature_c=4)  # cold=0, global heating_delta=-1

    # Round 1: every role meets its own objective cleanly (total demand = 18 <= 24).
    submit_decision(game, roles["RESIDENTIAL"], {"essential": 3, "heating": 4, "optional": 0})
    submit_decision(game, roles["HOSPITAL"], {"essential": 5, "heating": 1, "optional": 0})
    submit_decision(game, roles["SHELTER"], {"essential": 2, "heating": 3, "optional": 0})
    submit_decision(game, roles["COMMERCIAL"], {"essential": 2, "heating": 1, "optional": 1})
    result = resolve_round(game)

    for role, pid in roles.items():
        br = result["buildings"][pid]
        assert br["objective_met"] is True, f"{role} should have met its objective"
        assert br["objective_bonus"] == OBJECTIVE_BONUS
        expected_base = round(br["comfort"] * 0.5 + br["critical_score"] * 0.3 + br["efficiency"] * 0.2, 1)
        assert game["players"][pid]["score"] == round(expected_base + OBJECTIVE_BONUS, 1)
        assert game["players"][pid]["objective_met_rounds"] == 1
        assert game["players"][pid]["objective_bonus_total"] == OBJECTIVE_BONUS


def test_role_specific_private_objectives_missed():
    game, _ = ready_game(seed=7)
    roles = role_player_map(game)
    set_round_event(game, "COMMUNITY_EVENT", temperature_c=4)  # cold=0; shelter heating need = 5

    # Residential misses comfort (<80%): 2/5 = 40%
    submit_decision(game, roles["RESIDENTIAL"], {"essential": 3, "heating": 2, "optional": 0})
    # Hospital misses essential (<5)
    submit_decision(game, roles["HOSPITAL"], {"essential": 4, "heating": 2, "optional": 0})
    # Shelter misses comfort (<70%): 3/5 = 60%
    submit_decision(game, roles["SHELTER"], {"essential": 2, "heating": 3, "optional": 0})
    # Commercial wastes energy (total 8 > round_need(4) + 1)
    submit_decision(game, roles["COMMERCIAL"], {"essential": 2, "heating": 2, "optional": 4})
    result = resolve_round(game)

    for role, pid in roles.items():
        br = result["buildings"][pid]
        assert br["objective_met"] is False, f"{role} should have missed its objective"
        assert br["objective_bonus"] == 0.0
        assert game["players"][pid]["objective_met_rounds"] == 0
        assert game["players"][pid]["objective_bonus_total"] == 0.0


def test_shelter_gets_double_bonus_during_community_event():
    game, _ = ready_game(seed=7)
    roles = role_player_map(game)
    set_round_event(game, "COMMUNITY_EVENT", temperature_c=4)  # cold=0, shelter need = 2 + 5 = 7

    # Shelter meets essential (2) and hits 5/5 = 100% comfort (total 7 <= 7).
    # Others keep modest allocations so total demand = 21 <= 24 (no overload).
    submit_decision(game, roles["RESIDENTIAL"], {"essential": 3, "heating": 2, "optional": 0})
    submit_decision(game, roles["HOSPITAL"], {"essential": 5, "heating": 0, "optional": 0})
    submit_decision(game, roles["SHELTER"], {"essential": 2, "heating": 5, "optional": 0})
    submit_decision(game, roles["COMMERCIAL"], {"essential": 2, "heating": 1, "optional": 1})
    result = resolve_round(game)

    shelter = result["buildings"][roles["SHELTER"]]
    assert shelter["effective_heating_need"] == 5
    assert shelter["objective_met"] is True
    assert shelter["objective_bonus"] == SHELTER_COMMUNITY_BONUS
    assert game["players"][roles["SHELTER"]]["objective_bonus_total"] == SHELTER_COMMUNITY_BONUS

    # Commercial still only gets normal bonus (10.0) during COMMUNITY_EVENT.
    commercial = result["buildings"][roles["COMMERCIAL"]]
    assert commercial["effective_heating_need"] == BUILDINGS["COMMERCIAL"]["heating_need"]
    assert commercial["objective_met"] is True
    assert commercial["objective_bonus"] == OBJECTIVE_BONUS


def test_shelter_community_event_is_achievable_even_at_freezing():
    game, _ = ready_game(seed=7)
    roles = role_player_map(game)
    set_round_event(game, "COMMUNITY_EVENT", temperature_c=-1)  # cold=2, shelter heating need = 4+2+1 = 7

    # Shelter allocates max legal 7 (ess=2, heat=5) -> 5/7 = 71.4% >= 70.0%
    submit_decision(game, roles["RESIDENTIAL"], {"essential": 3, "heating": 2, "optional": 0})
    submit_decision(game, roles["HOSPITAL"], {"essential": 5, "heating": 0, "optional": 0})
    submit_decision(game, roles["SHELTER"], {"essential": 2, "heating": 5, "optional": 0})
    submit_decision(game, roles["COMMERCIAL"], {"essential": 2, "heating": 1, "optional": 0})
    result = resolve_round(game)

    shelter = result["buildings"][roles["SHELTER"]]
    assert shelter["effective_heating_need"] == 7
    assert shelter["comfort"] >= 70.0
    assert shelter["objective_met"] is True
    assert shelter["objective_bonus"] == SHELTER_COMMUNITY_BONUS


def test_fairness_rewards_even_service_relative_to_need_even_in_cold():
    # Cold weather where every building requests exact need; service_factor scales all buildings equally.
    game, _ = ready_game(seed=7)
    roles = role_player_map(game)
    set_round_event(game, "CLEAR_SKIES", temperature_c=1)  # cold=1, capacity=26
    submit_decision(game, roles["RESIDENTIAL"], {"essential": 3, "heating": 6, "optional": 0})
    submit_decision(game, roles["HOSPITAL"], {"essential": 5, "heating": 3, "optional": 0})
    submit_decision(game, roles["SHELTER"], {"essential": 2, "heating": 5, "optional": 0})
    submit_decision(game, roles["COMMERCIAL"], {"essential": 2, "heating": 3, "optional": 0})
    result = resolve_round(game)
    assert result["cold_heating_delta"] == 1
    assert result["fairness_score"] == 100.0
    # Cold-weather heating should NOT hurt individual efficiency either.
    assert all(br["efficiency"] == 100.0 for br in result["buildings"].values())


def test_fairness_penalises_uneven_allocation_and_hoarding():
    # Case 1: One building starved while others meet full need (total 21 <= 26).
    game, _ = ready_game(seed=7)
    roles = role_player_map(game)
    set_round_event(game, "CLEAR_SKIES", temperature_c=4)  # cold=0, capacity=26
    submit_decision(game, roles["RESIDENTIAL"], {"essential": 3, "heating": 5, "optional": 0})  # 8/8 = 1.0
    submit_decision(game, roles["HOSPITAL"], {"essential": 5, "heating": 2, "optional": 0})     # 7/7 = 1.0
    submit_decision(game, roles["SHELTER"], {"essential": 2, "heating": 4, "optional": 0})      # 6/6 = 1.0
    submit_decision(game, roles["COMMERCIAL"], {"essential": 0, "heating": 0, "optional": 0})   # 0/4 = 0.0
    result = resolve_round(game)
    assert result["overload"] == 0
    assert result["fairness_score"] == 0.0

    # Case 2: One building hoards extra energy beyond its need (total 26 <= 26, no overload).
    game2, _ = ready_game(seed=7)
    roles2 = role_player_map(game2)
    set_round_event(game2, "CLEAR_SKIES", temperature_c=4)  # cold=0, capacity=26
    submit_decision(game2, roles2["RESIDENTIAL"], {"essential": 3, "heating": 5, "optional": 0})  # 8/8 = 1.0
    submit_decision(game2, roles2["HOSPITAL"], {"essential": 5, "heating": 2, "optional": 0})     # 7/7 = 1.0
    submit_decision(game2, roles2["SHELTER"], {"essential": 2, "heating": 4, "optional": 0})      # 6/6 = 1.0
    submit_decision(game2, roles2["COMMERCIAL"], {"essential": 2, "heating": 1, "optional": 2})   # 5/4 = 1.25
    result2 = resolve_round(game2)
    assert result2["overload"] == 0
    assert result2["fairness_score"] == 75.0


def test_fairness_is_zero_when_everyone_allocates_zero():
    game, ids = ready_game(seed=7)
    for pid in ids:
        submit_decision(game, pid, {"essential": 0, "heating": 0, "optional": 0})
    result = resolve_round(game)
    assert result["fairness_score"] == 0.0


def test_public_state_exposes_own_spec_and_hides_other_secrets():
    game, ids = ready_game(seed=7)
    # Simulate secret tokens stored on player records (as future API auth will do).
    for pid in ids:
        game["players"][pid]["secret_token"] = f"tok-{pid}"

    submit_decision(game, ids[0], {"essential": 3, "heating": 3, "optional": 0})
    submit_decision(game, ids[1], {"essential": 5, "heating": 1, "optional": 0})

    state = public_state(game, ids[0])
    assert state["effective_capacity"] == result_cap(game)
    assert state["current_event"] is not None
    assert "cold_heating_delta" in state
    assert state["round"] == 1

    own = next(p for p in state["players"] if p["player_id"] == ids[0])
    others = [p for p in state["players"] if p["player_id"] != ids[0]]

    # Own private details and building specs are visible.
    assert "private_objective" in own
    assert "building_spec" in own
    assert own["building_spec"]["max_allocation"] == BUILDINGS[own["building_type"]]["max_allocation"]
    assert own["building_spec"]["max_essential"] == BUILDINGS[own["building_type"]]["essential"] + 3
    assert own["building_spec"]["max_heating"] == BUILDINGS[own["building_type"]]["heating_need"] + 3
    assert "effective_heating_need" in own["building_spec"]
    assert own["submitted"] is True
    assert own["decision"] == {"essential": 3, "heating": 3, "optional": 0}
    assert "secret_token" not in own

    # Other players' private details, tokens, specs and pending decisions are hidden.
    for other in others:
        assert "private_objective" not in other
        assert "objective_bonus_total" not in other
        assert "objective_met_rounds" not in other
        assert "building_spec" not in other
        assert "decision" not in other
        assert "secret_token" not in other
        assert "submitted" in other
        assert "score" in other

    # Complete the round and confirm history/last_result also strip others' objective info.
    submit_decision(game, ids[2], {"essential": 2, "heating": 2, "optional": 0})
    submit_decision(game, ids[3], {"essential": 2, "heating": 2, "optional": 0})
    resolve_round(game)

    after = public_state(game, ids[0])
    for view in (after["last_result"], after["history"][0]):
        assert "objective_met" in view["buildings"][ids[0]]
        assert "objective_bonus" in view["buildings"][ids[0]]
        for other_id in ids[1:]:
            assert "objective_met" not in view["buildings"][other_id]
            assert "objective_bonus" not in view["buildings"][other_id]


def result_cap(game: dict) -> int:
    return max(8, game["grid_capacity"] + game["current_event"]["capacity_delta"])
