"""Read-only recovery of a fully loaded, single-furnace Skill episode.

Only terminal Node receipts are eligible. This does not resume the Skill program,
replay a transfer, wait for smelting, or claim that products entered inventory.
"""
from __future__ import annotations

import copy
import json
import math

from skills.smelt_item import SmeltItem, SmeltParameters

from ..execution.manager import ExecutionError
from .checkpoints import _counts
from .skill_confirmation import _settled_prefix


def settled_smelt_load(entry: dict) -> bool:
    """Evidence that must be rechecked on every explicit continuation."""
    return (entry.get("kind") == "skill" and entry.get("name") == "smelt_item"
            and isinstance(entry.get("recovery_probe"), dict)
            and entry["recovery_probe"].get("kind") == "smelt_load"
            and isinstance(entry.get("evidence"), dict)
            and entry["evidence"].get("reconciled_by") == "smelt_load_verification"
            and entry["evidence"].get("skill_completed") is True)


def _furnace(value: dict) -> bool:
    if not isinstance(value, dict) or value.get("type") != "furnace":
        return False
    for slot in ("input", "fuel", "output"):
        if slot not in value:
            return False
        item = value[slot]
        if item is not None and (not isinstance(item, dict) or not isinstance(item.get("name"), str)
                                 or type(item.get("count")) is not int or not 1 <= item["count"] <= 64):
            return False
    return True


def _amount(furnace: dict, slot: str, name: str) -> int:
    item = furnace[slot]
    return item["count"] if item and item["name"] == name else 0


def smelt_load_probe(result: dict, arguments: dict) -> dict | None:
    """Project a complete loading episode, not a partly executed smelting plan."""
    try:
        envelope, parameters = result["data"], SmeltParameters.model_validate(arguments)
        if (result.get("tool") != "execute_skill" or result.get("success") is not False
                or result["error"]["code"] != "UNCONFIRMED_RESULT"
                or envelope["skill"] != "smelt_item" or envelope["status"] != "uncertain"):
            return None
        details, steps = envelope["data"], envelope["steps"]
        if (details.get("completion_scope") != "furnace_loading" or details["requested_input"] != parameters.count
                or len(details["furnaces"]) != 1 or not isinstance(steps, list) or not 1 <= len(steps) <= 192
                or any(not isinstance(step, dict) for step in steps) or not _settled_prefix(steps[:-1])):
            return None
        ids = [step["request_id"] for step in steps]
        if (len(set(ids)) != len(ids)
                or any(not isinstance(identity, str) or not 1 <= len(identity) <= 180 for identity in ids)):
            return None
        tail, furnace = steps[-1], details["furnaces"][0]
        raw, args, plan = tail["result"], tail["arguments"], furnace["fuel_plan"]
        if (tail.get("status") != "uncertain" or raw.get("success") is not True or raw.get("error") is not None
                or raw.get("tool") != tail["tool"] or raw["data"].get("status") != "uncertain"
                or tail["tool"] not in {"furnace_add_input", "furnace_add_fuel"}
                or args["position"] != furnace["position"] or details["furnace_position"] != furnace["position"]
                or set(args["position"]) != {"x", "y", "z"}
                or any(type(v) is not int for v in args["position"].values())
                or not _furnace(furnace["before_furnace"]) or not _furnace(raw["data"]["before"])):
            return None
        fuel_count = plan["add"]
        if (type(fuel_count) is not int or not 0 <= fuel_count <= 64
                or type(plan.get("active_only")) is not bool
                or type(plan.get("stored")) is not int or not 0 <= plan["stored"] <= 64):
            return None
        if plan["active_only"]:
            if plan.get("name") is not None or fuel_count != 0:
                return None
        elif (not isinstance(plan.get("name"), str) or type(plan.get("required")) is not int
              or plan["required"] < 1 or plan["stored"] != _amount(furnace["before_furnace"], "fuel", plan["name"])
              or fuel_count != min(max(0, plan["required"] - plan["stored"]), 64 - plan["stored"])):
            return None
        if plan["active_only"] or plan["required"] > plan["stored"] + fuel_count:
            # Recovery only settles a fully prepared episode. Unknown burn
            # capacity or weak-fuel reservations need a separate continuation.
            return None
        if tail["tool"] == "furnace_add_input":
            if (fuel_count != 0 or details["stage"] != "adding_input"
                    or details["input_submitted_count"] != 0 or details["remaining_input"] != parameters.count
                    or args.get("count") != parameters.count or args.get("item_name") != details["input_name"]):
                return None
            input_step = tail
        else:
            if (fuel_count < 1 or len(steps) < 2 or details["stage"] != "adding_fuel"
                    or details["input_submitted_count"] != parameters.count or details["remaining_input"] != 0
                    or args.get("count") != fuel_count or args.get("fuel_name") != plan["name"]
                    or raw["data"].get("automaticSelection") is not False):
                return None
            input_step = steps[-2]
        if (input_step["tool"] != "furnace_add_input" or input_step["arguments"].get("position") != furnace["position"]
                or input_step["arguments"].get("item_name") != details["input_name"]
                or type(input_step["arguments"].get("count")) is not int
                or input_step["arguments"]["count"] != parameters.count
                or sum(step["tool"] in {"furnace_add_input", "furnace_add_fuel"} for step in steps)
                   != (1 if tail["tool"] == "furnace_add_input" else 2)):
            return None
        # The recipe and conversion factor must come from a real Node read.
        recipes = [step["result"]["data"] for step in steps[:-1] if step.get("tool") == "inspect_smelting_recipe"]
        recipe = recipes[-1]
        source, output = recipe["input"], recipe["output"]
        if (source["name"] != details["input_name"] or output["name"] != details["output_name"]
                or type(source["count"]) is not int or source["count"] <= 0
                or type(output["count"]) is not int or output["count"] <= 0
                or source["count"] != _amount(furnace["before_furnace"], "input", source["name"]) + parameters.count
                or not math.isclose(furnace["output_per_input"], output["count"] / source["count"])):
            return None
        before = input_step["before"]
        _counts(before, details["dimension"])
        _counts(tail["before"], details["dimension"])
        item = details["input_name"] if tail["tool"] == "furnace_add_input" else plan["name"]
        if (not isinstance(item, str) or raw["data"].get("item") != item
                or type(raw["data"].get("requested")) is not int or raw["data"]["requested"] != args["count"]
                or raw["data"].get("operation") != ("add_input" if tail["tool"] == "furnace_add_input" else "add_fuel")):
            return None
        projected = {
            "version": 1, "kind": "smelt_load", "request_id": tail["request_id"],
            "parameters": parameters.model_dump(), "position": copy.deepcopy(args["position"]),
            "dimension": details["dimension"], "before": copy.deepcopy(before),
            "input_name": details["input_name"], "output_name": details["output_name"],
            "tail_tool": tail["tool"], "tail_before": copy.deepcopy(raw["data"]["before"]),
            "tail_after": copy.deepcopy(raw["data"].get("furnace")),
            "burn_observed": raw["data"].get("burnObserved") is True,
            "before_furnace": copy.deepcopy(furnace["before_furnace"]), "fuel_plan": copy.deepcopy(plan),
            "output_per_input": output["count"] / source["count"],
        }
        return projected if len(json.dumps(projected, ensure_ascii=False, allow_nan=False)) <= 6500 else None
    except (ExecutionError, KeyError, TypeError, ValueError, AttributeError, IndexError):
        return None


def confirm_smelt_load(probe: dict, current: dict, snapshot: dict) -> dict | None:
    """Verify exact inventory deltas, furnace evidence, then original Skill criteria."""
    try:
        if (probe["version"] != 1 or probe["kind"] != "smelt_load" or not _furnace(current)
                or current.get("status", "completed") != "completed"):
            return None
        parameters = SmeltParameters.model_validate(probe["parameters"])
        old, now = _counts(probe["before"], probe["dimension"]), _counts(snapshot, probe["dimension"])
        plan = probe["fuel_plan"]
        if plan["active_only"] or plan["required"] > plan["stored"] + plan["add"]:
            return None
        expected = {probe["input_name"]: -parameters.count}
        if plan["add"]:
            expected[plan["name"]] = expected.get(plan["name"], 0) - plan["add"]
        if any(now.get(name, 0) - old.get(name, 0) != expected.get(name, 0)
               for name in old.keys() | now.keys() | expected.keys()):
            return None
        # Burning may consume one fuel immediately, but that needs the original
        # Node observation as well as a still-matching fuel-slot count.
        if plan["add"]:
            first = probe["tail_before"]
            for state in (first, current):
                if state["fuel"] and state["fuel"]["name"] != plan["name"]:
                    return None
            delta = _amount(current, "fuel", plan["name"]) - _amount(first, "fuel", plan["name"])
            if delta != plan["add"]:
                after = probe["tail_after"]
                if (delta != plan["add"] - 1 or probe["burn_observed"] is not True or not _furnace(after)
                        or after["fuel"] is not None and after["fuel"]["name"] != plan["name"]
                        or _amount(after, "fuel", plan["name"]) != _amount(current, "fuel", plan["name"])
                        or type(first.get("fuelSeconds")) not in (int, float)
                        or type(after.get("fuelSeconds")) not in (int, float)
                        or not math.isfinite(first["fuelSeconds"]) or not math.isfinite(after["fuelSeconds"])
                        or after["fuelSeconds"] <= first["fuelSeconds"]):
                    return None
        elif not ((current["fuel"] and current["fuel"]["name"] == plan.get("name"))
                  or type(current.get("fuelSeconds")) in (int, float) and current["fuelSeconds"] > 0):
            return None
        # Reuse the existing verifier against this recorded loading episode.
        # Its baseline is after supplies arrived, so those supplies are not
        # added to inventory a second time.
        furnace = {"position": probe["position"], "input_submitted_count": parameters.count,
                   "fuel_name": plan["name"], "fuel_added": plan["add"], "fuel_plan": plan,
                   "before_furnace": probe["before_furnace"], "loaded_furnace": current,
                   "output_per_input": probe["output_per_input"]}
        data = {"input_name": probe["input_name"], "output_name": probe["output_name"],
                "input_submitted_count": parameters.count, "remaining_input": 0,
                "dimension": probe["dimension"], "furnaces": [furnace], "supplied_items": {}}
        verification = SmeltItem().verify(parameters, data, probe["before"], snapshot)
        if ({check.criterion for check in verification.checks} != set(SmeltItem.success_criteria)
                or not all(check.passed for check in verification.checks)):
            return None
        return {"reconciled_by": "smelt_load_verification", "effects_settled": True, "skill_completed": True,
                "request_id": probe["request_id"], "input_name": probe["input_name"],
                "input_count": parameters.count, "fuel_name": plan["name"], "fuel_added": plan["add"],
                "completion_scope": "furnace_loading", "smelting_completed": False,
                "verification": {"verified": True, "checks": [
                    {"criterion": check.criterion, "passed": check.passed} for check in verification.checks]}}
    except (ExecutionError, KeyError, TypeError, ValueError, AttributeError, ZeroDivisionError):
        return None
