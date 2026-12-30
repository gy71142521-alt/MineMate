"""Read-only reconciliation of a returned craft with a late inventory update.

This is deliberately narrower than recovery of a timed out or still-running
request. Historical failures remain unchanged; no game action is retried here.
"""
from __future__ import annotations

import json

from ..execution.manager import ExecutionError
from .checkpoints import _counts
from .lifecycle import Lifecycle, unknown_effects


def craft_fingerprint(arguments: dict) -> str:
    # Changing table/search options does not authorize crafting the same
    # confirmed quantity again. Names still come from the runtime registry.
    return json.dumps(["craft_item", {"item_name": arguments.get("item_name"),
                                     "count": arguments.get("count", 1)}], sort_keys=True)


def confirm_returned_craft(result: dict, snapshot: dict) -> dict | None:
    try:
        if result.get("tool") != "execute_skill" or result.get("success") is not False:
            return None
        data, error = result["data"], result["error"]
        if (data["skill"] != "craft_item" or data["status"] != "uncertain"
                or error["code"] != "UNCONFIRMED_RESULT"):
            return None
        details, steps = data["data"], data["steps"]
        if (details.get("craft_submitted") is not True or not isinstance(steps, list)
                or not 1 <= len(steps) <= 192):
            return None
        crafts = [step for step in steps if step.get("tool") == "craft_item"]
        if len(crafts) != 1 or crafts[0] is not steps[-1]:
            return None
        craft = crafts[0]
        raw, args = craft["result"], craft["arguments"]
        # An HTTP timeout, incomplete batch, failed Node request, or any other
        # unknown side effect cannot be discharged by counting one product.
        if (raw.get("success") is not True or raw.get("error") is not None
                or raw.get("tool") != "craft_item" or raw["data"].get("status") != "uncertain"
                or any(step.get("status") != "completed" or not isinstance(step.get("result"), dict)
                       or step["result"].get("success") is not True or unknown_effects(step.get("result"))
                       for step in steps[:-1])):
            return None
        item, count = args["item_name"], args["count"]
        if (not isinstance(item, str) or type(count) is not int or not 1 <= count <= 16
                or details.get("item_name") != item or raw["data"].get("item") != item):
            return None
        dimension = details["dimension"]
        if not isinstance(dimension, str) or not dimension:
            return None
        before, after = _counts(craft["before"], dimension), _counts(snapshot, dimension)
        recipe = details["recipe"]
        expected = raw["data"]["expected"]
        if (type(expected) is not int or not count <= expected <= 64
                or recipe["output"]["name"] != item or type(recipe["output"]["count"]) is not int
                or recipe["output"]["count"] != expected
                or not isinstance(recipe["delta"], list) or not 1 <= len(recipe["delta"]) <= 32):
            return None
        delta = {}
        for entry in recipe["delta"]:
            name, amount = entry["name"], entry["count"]
            if not isinstance(name, str) or type(amount) is not int:
                return None
            delta[name] = delta.get(name, 0) + amount
        if delta.get(item) != expected or not any(n < 0 for n in delta.values()):
            return None
        # Match both consumption and production, including every unrelated item.
        if any(after.get(name, 0) - before.get(name, 0) != delta.get(name, 0)
               for name in before.keys() | after.keys() | delta.keys()):
            return None
        return {"item_name": item, "requested": count, "expected": expected,
                "before_count": before.get(item, 0), "current_count": after.get(item, 0),
                "dimension": dimension, "request_id": craft["request_id"],
                "fingerprint": craft_fingerprint(args)}
    except (ExecutionError, KeyError, TypeError, ValueError, AttributeError):
        return None


def confirm_checkpoint_craft(checkpoint: dict, snapshot: dict) -> dict | None:
    try:
        lifecycle = Lifecycle.model_validate(checkpoint.get("lifecycle"))
        if lifecycle.state != "needs_inspection" or lifecycle.stop_reason != "unknown_result":
            return None
        results = checkpoint.get("recovery_tool_results")
        if not isinstance(results, list) or not 1 <= len(results) <= 64:
            return None
        unknown = [result for result in results if unknown_effects(result)]
        if len(unknown) != 1:
            return None
        return confirm_returned_craft(unknown[0], snapshot)
    except (TypeError, ValueError):
        return None
