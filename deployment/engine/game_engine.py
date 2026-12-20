"""Deterministic game rules for Circuit Breaker.

All energy values are fictional game units, not real electrical engineering estimates.
The engine is deliberately independent of AWS so it can be tested locally.
"""
from typing import Dict, Optional
import random

MAX_PLAYERS = 4
MAX_ROUNDS = 6
GRID_CAPACITY = 24
START_TEMPERATURE_C = 4

OBJECTIVE_BONUS = 10.0
SHELTER_COMMUNITY_BONUS = 20.0
RESIDENTIAL_COMFORT_TARGET = 80.0
SHELTER_COMFORT_TARGET = 70.0

BUILDINGS = {
    "RESIDENTIAL": {
        "name": "Residential Tower",
        "essential": 3,
        "heating_need": 5,
        "max_allocation": 9,
        "objective": "Keep residents warm by maintaining comfort at 80% or higher each round.",
    },
    "HOSPITAL": {
        "name": "Community Hospital",
        "essential": 5,
        "heating_need": 2,
        "max_allocation": 9,
        "objective": "Meet all essential medical energy requirements (at least 5 essential units) each round.",
    },
    "SHELTER": {
        "name": "Community Shelter",
        "essential": 2,
        "heating_need": 4,
        "max_allocation": 7,
        "objective": "Meet essential shelter needs and keep comfort at 70% or higher (double bonus during Community Gatherings).",
    },
    "COMMERCIAL": {
        "name": "Commercial Block",
        "essential": 2,
        "heating_need": 2,
        "max_allocation": 8,
        "objective": "Stay productive (essential needs met and optional >= 1) while using no more than your round need + 1 unit.",
    },
}

EVENTS = [
    {
        "id": "COLD_SNAP",
        "name": "Sudden cold snap",
        "description": "Temperatures drop sharply, raising heating demand across the neighbourhood.",
        "capacity_delta": 0,
        "heating_delta": 0,
        "temperature_delta": -2,
        "building_heating_deltas": {},
    },
    {
        "id": "QUIET_NIGHT",
        "name": "Quiet night",
        "description": "Demand eases slightly as the neighbourhood settles.",
        "capacity_delta": 0,
        "heating_delta": -1,
        "temperature_delta": 0,
        "building_heating_deltas": {},
    },
    {
        "id": "TRANSFORMER_STRAIN",
        "name": "Transformer strain",
        "description": "Available grid capacity temporarily falls.",
        "capacity_delta": -4,
        "heating_delta": 0,
        "temperature_delta": 0,
        "building_heating_deltas": {},
    },
    {
        "id": "COMMUNITY_EVENT",
        "name": "Community gathering",
        "description": "The shelter needs extra power for a local gathering.",
        "capacity_delta": 0,
        "heating_delta": 0,
        "temperature_delta": 0,
        "building_heating_deltas": {"SHELTER": 1},
    },
    {
        "id": "CLEAR_SKIES",
        "name": "Weather stabilises",
        "description": "Temperatures moderate and grid capacity improves slightly.",
        "capacity_delta": 2,
        "heating_delta": 0,
        "temperature_delta": 2,
        "building_heating_deltas": {},
    },
    {
        "id": "PEAK_HOUR",
        "name": "Evening peak",
        "description": "Neighbourhood demand rises during peak hours.",
        "capacity_delta": -2,
        "heating_delta": 1,
        "temperature_delta": 0,
        "building_heating_deltas": {},
    },
]


class GameError(ValueError):
    """Raised when a player action violates game rules."""


def _copy_event(event: dict) -> dict:
    copied = dict(event)
    copied["building_heating_deltas"] = dict(event.get("building_heating_deltas", {}))
    return copied


def cold_heating_delta(temperature_c: int) -> int:
    """Extra heating demand driven solely by ambient temperature."""
    if temperature_c >= 3:
        return 0
    if temperature_c >= 1:
        return 1
    return 2


def effective_heating_need_for(building_type: str, temperature_c: int, event: Optional[dict]) -> int:
    """Calculate a building's round heating need without double-counting weather."""
    spec = BUILDINGS[building_type]
    if not event:
        return spec["heating_need"]
    cold_delta = cold_heating_delta(temperature_c)
    event_global_delta = event.get("heating_delta", 0)
    building_delta = event.get("building_heating_deltas", {}).get(building_type, 0)
    return max(1, spec["heating_need"] + cold_delta + event_global_delta + building_delta)


def effective_capacity_for(base_capacity: int, event: Optional[dict]) -> int:
    if not event:
        return base_capacity
    return max(8, base_capacity + event.get("capacity_delta", 0))


def _evaluate_private_objective(
    building_type: str,
    allocation: dict,
    essential_ok: bool,
    comfort: float,
    round_need: int,
    event: dict,
) -> tuple[bool, float]:
    """Evaluate a role's private objective and return (met, bonus_points)."""
    total = sum(allocation.values())
    if building_type == "RESIDENTIAL":
        met = comfort >= RESIDENTIAL_COMFORT_TARGET
        return met, (OBJECTIVE_BONUS if met else 0.0)
    if building_type == "HOSPITAL":
        met = essential_ok
        return met, (OBJECTIVE_BONUS if met else 0.0)
    if building_type == "SHELTER":
        met = essential_ok and comfort >= SHELTER_COMFORT_TARGET
        bonus = SHELTER_COMMUNITY_BONUS if event["id"] == "COMMUNITY_EVENT" else OBJECTIVE_BONUS
        return met, (bonus if met else 0.0)
    if building_type == "COMMERCIAL":
        met = essential_ok and allocation["optional"] >= 1 and total <= round_need + 1
        return met, (OBJECTIVE_BONUS if met else 0.0)
    return False, 0.0


def building_catalog() -> Dict[str, dict]:
    return {key: dict(value) for key, value in BUILDINGS.items()}


def create_game(seed: Optional[int] = None) -> dict:
    """Create a deterministic six-round scenario when seed is supplied."""
    rng = random.Random(seed)
    event_order = list(EVENTS)
    rng.shuffle(event_order)
    return {
        "status": "LOBBY",
        "round": 0,
        "max_rounds": MAX_ROUNDS,
        "grid_capacity": GRID_CAPACITY,
        "base_temperature_c": START_TEMPERATURE_C,
        "temperature_c": START_TEMPERATURE_C,
        "players": {},
        "decisions": {},
        "history": [],
        "event_order": [_copy_event(e) for e in event_order],
        "last_result": None,
    }


def add_player(game: dict, player_id: str, name: str) -> dict:
    if game["status"] != "LOBBY":
        raise GameError("This room has already started.")
    if player_id in game["players"]:
        return game["players"][player_id]
    if len(game["players"]) >= MAX_PLAYERS:
        raise GameError("This room is full.")
    if not name or not name.strip():
        raise GameError("Enter a player name.")
    assigned = next((b for b in BUILDINGS if b not in {
        p["building_type"] for p in game["players"].values()
    }), None)
    if assigned is None:
        raise GameError("No building roles remain.")
    player = {
        "player_id": player_id,
        "name": name.strip()[:24],
        "building_type": assigned,
        "building_name": BUILDINGS[assigned]["name"],
        "private_objective": BUILDINGS[assigned]["objective"],
        "objective_bonus_total": 0.0,
        "objective_met_rounds": 0,
        "score": 0.0,
        "ready": False,
    }
    game["players"][player_id] = player
    return player


def set_ready(game: dict, player_id: str, ready: bool = True) -> None:
    _require_player(game, player_id)
    if game["status"] != "LOBBY":
        raise GameError("Readiness can only change in the lobby.")
    game["players"][player_id]["ready"] = bool(ready)


def start_game(game: dict) -> None:
    if game["status"] != "LOBBY":
        raise GameError("Game has already started.")
    if len(game["players"]) != MAX_PLAYERS:
        raise GameError("Exactly four players are required to start.")
    if not all(p["ready"] for p in game["players"].values()):
        raise GameError("All four players must be ready.")
    game["status"] = "IN_PROGRESS"
    game["round"] = 1
    game["decisions"] = {pid: None for pid in game["players"]}
    game["base_temperature_c"] = START_TEMPERATURE_C
    game["current_event"] = _copy_event(game["event_order"][0])
    game["temperature_c"] = game["base_temperature_c"] + game["current_event"].get("temperature_delta", 0)


def _require_player(game: dict, player_id: str) -> dict:
    player = game["players"].get(player_id)
    if not player:
        raise GameError("Player is not in this room.")
    return player


def submit_decision(game: dict, player_id: str, allocation: dict) -> dict:
    if game["status"] != "IN_PROGRESS":
        raise GameError("The game is not accepting decisions.")
    player = _require_player(game, player_id)
    if game["decisions"].get(player_id) is not None:
        raise GameError("You have already submitted this round.")
    required = {"heating", "essential", "optional"}
    if set(allocation) != required:
        raise GameError("Provide heating, essential and optional allocations.")
    values = {}
    for key in required:
        value = allocation[key]
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise GameError(f"{key} must be a non-negative integer.")
        values[key] = value
    total = sum(values.values())
    building = BUILDINGS[player["building_type"]]
    if total > building["max_allocation"]:
        raise GameError(f"Allocation exceeds your building limit of {building['max_allocation']}.")
    if values["essential"] > building["essential"] + 3:
        raise GameError("Essential allocation is outside the allowed range.")
    if values["heating"] > building["heating_need"] + 3:
        raise GameError("Heating allocation is outside the allowed range.")
    game["decisions"][player_id] = values
    return {"accepted": True, "submitted_count": sum(v is not None for v in game["decisions"].values())}


def _clamp(value: float, low: float = 0, high: float = 100) -> float:
    return round(max(low, min(high, value)), 1)


def resolve_round(game: dict) -> dict:
    if game["status"] != "IN_PROGRESS":
        raise GameError("There is no active round.")
    if any(v is None for v in game["decisions"].values()):
        raise GameError("Wait until all four players have submitted.")
    event = game["current_event"]
    temperature_c = game["temperature_c"]
    cold_delta = cold_heating_delta(temperature_c)
    capacity = effective_capacity_for(game["grid_capacity"], event)
    total_demand = sum(sum(v.values()) for v in game["decisions"].values())
    overload = max(0, total_demand - capacity)
    overload_ratio = overload / capacity if capacity else 1.0
    service_factor = max(0.45, 1.0 - overload_ratio)
    building_results = {}
    comfort_scores, critical_met, efficiency_values, service_ratios = [], [], [], []
    for pid, allocation in game["decisions"].items():
        player = game["players"][pid]
        role = player["building_type"]
        spec = BUILDINGS[role]
        effective_heating_need = effective_heating_need_for(role, temperature_c, event)
        round_need = spec["essential"] + effective_heating_need
        essential_ok = allocation["essential"] >= spec["essential"]
        # Overload causes a proportional simulated service shortfall.
        delivered_heat = allocation["heating"] * service_factor
        delivered_total = sum(allocation.values()) * service_factor
        comfort = _clamp((delivered_heat / effective_heating_need) * 100)
        critical = 100.0 if essential_ok else _clamp(
            allocation["essential"] / max(1, spec["essential"]) * 100
        )
        # Efficiency uses the actual round need (including cold weather & events).
        total_alloc = sum(allocation.values())
        efficiency = _clamp(100 - max(0, total_alloc - round_need) * 10)
        # Service ratio measures how much energy each building received relative to its round need.
        service_ratio = round(delivered_total / max(1, round_need), 3)
        objective_met, objective_bonus = _evaluate_private_objective(
            role, allocation, essential_ok, comfort, round_need, event
        )
        comfort_scores.append(comfort)
        critical_met.append(1 if essential_ok else 0)
        efficiency_values.append(efficiency)
        service_ratios.append(service_ratio)
        building_results[pid] = {
            "building_type": role,
            "building_name": player["building_name"],
            "allocation": dict(allocation),
            "effective_heating_need": effective_heating_need,
            "round_need": round_need,
            "service_ratio": service_ratio,
            "comfort": comfort,
            "critical_needs_met": essential_ok,
            "critical_score": critical,
            "efficiency": efficiency,
            "objective_met": objective_met,
            "objective_bonus": objective_bonus,
        }
    stability = _clamp(100 - overload_ratio * 100)
    comfort_avg = round(sum(comfort_scores) / len(comfort_scores), 1)
    critical_avg = round(sum(critical_met) / len(critical_met) * 100, 1)
    # Fairness measures equality of received energy relative to each building's need.
    # If nobody receives energy, fairness is 0; otherwise smaller spread = fairer.
    if max(service_ratios) == 0:
        fairness_avg = 0.0
    else:
        spread = max(service_ratios) - min(service_ratios)
        fairness_avg = _clamp(100 - spread * 100)
    overall = round(stability * 0.35 + comfort_avg * 0.30 + critical_avg * 0.25 + fairness_avg * 0.10, 1)
    result = {
        "round": game["round"],
        "event": _copy_event(event),
        "temperature_c": temperature_c,
        "cold_heating_delta": cold_delta,
        "capacity": capacity,
        "total_demand": total_demand,
        "overload": overload,
        "grid_stability": stability,
        "average_comfort": comfort_avg,
        "critical_needs_score": critical_avg,
        "fairness_score": fairness_avg,
        "neighbourhood_score": overall,
        "buildings": building_results,
    }
    game["history"].append(result)
    game["last_result"] = result
    for pid in game["players"]:
        br = building_results[pid]
        base_round_score = br["comfort"] * 0.5 + br["critical_score"] * 0.3 + br["efficiency"] * 0.2
        game["players"][pid]["score"] = round(
            game["players"][pid]["score"] + base_round_score + br["objective_bonus"], 1
        )
        game["players"][pid]["objective_bonus_total"] = round(
            game["players"][pid].get("objective_bonus_total", 0.0) + br["objective_bonus"], 1
        )
        if br["objective_met"]:
            game["players"][pid]["objective_met_rounds"] = (
                game["players"][pid].get("objective_met_rounds", 0) + 1
            )
    if game["round"] >= game["max_rounds"]:
        game["status"] = "COMPLETED"
    else:
        game["round"] += 1
        game["decisions"] = {pid: None for pid in game["players"]}
        game["base_temperature_c"] = game.get("base_temperature_c", START_TEMPERATURE_C) - 1
        next_event = _copy_event(game["event_order"][game["round"] - 1])
        game["current_event"] = next_event
        game["temperature_c"] = game["base_temperature_c"] + next_event.get("temperature_delta", 0)
    return result


def _public_result(result: Optional[dict], viewer_id: Optional[str]) -> Optional[dict]:
    """Return a copy of a round result with other players' private objective info stripped."""
    if result is None:
        return None
    public_buildings = {}
    for pid, br in result["buildings"].items():
        entry = {
            "building_type": br["building_type"],
            "building_name": br["building_name"],
            "allocation": dict(br["allocation"]),
            "effective_heating_need": br["effective_heating_need"],
            "round_need": br["round_need"],
            "service_ratio": br["service_ratio"],
            "comfort": br["comfort"],
            "critical_needs_met": br["critical_needs_met"],
            "critical_score": br["critical_score"],
            "efficiency": br["efficiency"],
        }
        if pid == viewer_id:
            entry["objective_met"] = br["objective_met"]
            entry["objective_bonus"] = br["objective_bonus"]
        public_buildings[pid] = entry
    return {
        "round": result["round"],
        "event": _copy_event(result["event"]),
        "temperature_c": result["temperature_c"],
        "cold_heating_delta": result["cold_heating_delta"],
        "capacity": result["capacity"],
        "total_demand": result["total_demand"],
        "overload": result["overload"],
        "grid_stability": result["grid_stability"],
        "average_comfort": result["average_comfort"],
        "critical_needs_score": result["critical_needs_score"],
        "fairness_score": result["fairness_score"],
        "neighbourhood_score": result["neighbourhood_score"],
        "buildings": public_buildings,
    }


def public_state(game: dict, viewer_id: Optional[str] = None) -> dict:
    """Return safe shared state; never expose other players' private objectives, tokens or pending decisions."""
    current_event = game.get("current_event")
    temperature_c = game["temperature_c"]
    players = []
    for pid, player in game["players"].items():
        # Explicit allowlist so secret fields (e.g. auth tokens) can never leak.
        item = {
            k: player[k]
            for k in ("player_id", "name", "building_type", "building_name", "ready", "score")
        }
        decision = game.get("decisions", {}).get(pid)
        item["submitted"] = decision is not None
        if pid == viewer_id:
            role = player["building_type"]
            spec = BUILDINGS[role]
            item["private_objective"] = player["private_objective"]
            item["objective_bonus_total"] = player.get("objective_bonus_total", 0.0)
            item["objective_met_rounds"] = player.get("objective_met_rounds", 0)
            item["building_spec"] = {
                "essential": spec["essential"],
                "heating_need": spec["heating_need"],
                "effective_heating_need": effective_heating_need_for(role, temperature_c, current_event),
                "max_allocation": spec["max_allocation"],
                "max_essential": spec["essential"] + 3,
                "max_heating": spec["heating_need"] + 3,
            }
            item["decision"] = dict(decision) if decision is not None else None
        players.append(item)
    return {
        "status": game["status"],
        "round": game["round"],
        "max_rounds": game["max_rounds"],
        "grid_capacity": game["grid_capacity"],
        "effective_capacity": effective_capacity_for(game["grid_capacity"], current_event),
        "temperature_c": temperature_c,
        "cold_heating_delta": cold_heating_delta(temperature_c) if current_event else 0,
        "current_event": _copy_event(current_event) if current_event else None,
        "players": players,
        "submitted_count": sum(v is not None for v in game.get("decisions", {}).values()),
        "player_count": len(players),
        "last_result": _public_result(game.get("last_result"), viewer_id),
        "history": [_public_result(r, viewer_id) for r in game["history"]],
    }
