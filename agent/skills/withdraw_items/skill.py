from collections import defaultdict

from app.containers import ContainerStore
from app.execution.manager import ExecutionError, inventory_counts

from ..base import Skill
from ..container_helpers import ContainerNavigator, ContainerSorter
from ..explore_and_find import player, position, distance
from ..models import SkillCheck, SkillVerification
from ..runtime import SkillRuntime
from . import metadata


class WithdrawItems(Skill):
    name, description = metadata.NAME, metadata.DESCRIPTION
    parameters = metadata.WithdrawParameters
    preconditions, success_criteria = metadata.PRECONDITIONS, metadata.SUCCESS_CRITERIA
    required_tools = metadata.REQUIRED_TOOLS

    def __init__(self, store: ContainerStore, world_id: str):
        self.store, self.world_id = store, world_id

    async def execute(self, runtime: SkillRuntime, parameters: metadata.WithdrawParameters) -> dict:
        return await _Withdraw(runtime, parameters, self.store, self.world_id).run()

    def verify(self, parameters, data, before, after):
        _, dimension = player(after)
        initial = inventory_counts(before)
        final = inventory_counts(after)
        checks = []
        for request in data["requests"]:
            observed = final.get(request["item_name"], 0) - initial.get(request["item_name"], 0)
            checks.append({"item": request["item_name"], "requested": request["requested"], "observed": observed})
        all_met = all(item["observed"] >= item["requested"] for item in checks)
        return SkillVerification(checks=[
            SkillCheck(criterion="requested_items_obtained", passed=all_met, observed=checks),
            SkillCheck(criterion="same_dimension",
                       passed=dimension == data["dimension"] == before.get("player", {}).get("dimension"),
                       observed=dimension),
        ])


class _Withdraw:
    def __init__(self, runtime, parameters, store: ContainerStore, world_id: str):
        self.runtime, self.p, self.store, self.world_id = runtime, parameters, store, world_id
        self.data = {"stage": "starting", "world_id": world_id, "dimension": None,
                     "origin": None, "requests": [], "sources": [], "errors": [],
                     "containers_checked": 0, "transfers": [], "inventory_current": False}
        self.navigator = None

    def progress(self, stage: str) -> None:
        self.data["stage"] = stage
        self.runtime.report_progress(self.data)

    async def resolve(self, query: str) -> tuple[str, str]:
        result = await self.navigator.call("resolve_resource", {"query": query, "kind": "item"})
        candidates = result.get("candidates") or []
        if not candidates:
            raise ExecutionError("RESOURCE_UNKNOWN")
        if result.get("ambiguous") is not False or candidates[0].get("kind") != "item":
            raise ExecutionError("RESOURCE_AMBIGUOUS")
        name = candidates[0].get("name")
        if not isinstance(name, str):
            raise ExecutionError("INVALID_RESOURCE_RESULT")
        classification = await self.navigator.call("classify_container_item", {"item_name": name})
        category = classification.get("category")
        if not isinstance(category, str):
            raise ExecutionError("INVALID_ITEM_CLASSIFICATION")
        return name, category

    def source_order(self, records: list[dict], category: str) -> list[dict]:
        active = [record for record in records if record.get("state") in {"observed", "replaced"}]
        rank = {category: 0, "mixed": 1, "unclassified": 2}
        return sorted(active, key=lambda record: (
            rank.get(record.get("category"), 3),
            distance(self.data["origin"], record["position"]),
            record["container_id"],
        ))

    async def inspect(self, record: dict) -> dict:
        target = min((position(point) for point in record.get("positions", [])),
                     key=lambda point: distance(self.data["origin"], point))
        await self.sorter.visit(record["container_id"], target)
        if not await self.navigator.approach(target):
            raise ExecutionError("CONTAINER_UNREACHABLE")
        observation = await self.navigator.call("open_container", {"position": target})
        if observation.get("containerId") != record["container_id"]:
            raise ExecutionError("CONTAINER_CHANGED")
        return observation

    async def take_from(self, record: dict, item_name: str, needed: int, observation: dict) -> int:
        available = sum(item.get("count", 0) for item in observation.get("items", [])
                        if item.get("name") == item_name)
        taken = 0
        while needed > 0 and available > 0:
            amount = min(needed, available)
            target = min((position(point) for point in record.get("positions", [])),
                         key=lambda point: distance(self.data["origin"], point))
            try:
                result = await self.navigator.call("transfer_item", {
                    "position": target, "direction": "withdraw", "item_name": item_name, "count": amount,
                    "allow_partial": True, "expected_container_id": record["container_id"],
                })
            except ExecutionError as error:
                if not taken or error.uncertain or error.code not in {"NO_SPACE", "INSUFFICIENT_ITEMS"}:
                    raise
                self.data["errors"].append({"container_id": record["container_id"],
                                            "item_name": item_name, "code": error.code})
                return taken
            data = result
            if data.get("status") != "completed":
                raise ExecutionError("TRANSFER_NOT_CONFIRMED", uncertain=data.get("status") == "uncertain")
            delta = data.get("inventoryDelta")
            if type(delta) is not int or not 0 < delta <= amount or data.get("containerDelta") != -delta:
                raise ExecutionError("TRANSFER_NOT_CONFIRMED", uncertain=True)
            taken += delta
            needed -= delta
            available -= delta
            self.data["transfers"].append({"container_id": record["container_id"],
                                           "item_name": item_name, "count": delta})
            self.sorter.changed()
            self.progress("transferred")
            # 部分装入后若已无兼容容量，下一次明确NO_SPACE即返回已取数量。
            # 同一箱其它变体仍可再尝试，不能按16件人为拆批。
        return taken

    async def run(self) -> dict:
        self.data["origin"], self.data["dimension"] = player(await self.runtime.snapshot())
        self.navigator = ContainerNavigator(self.runtime, self.data["origin"], self.p.search_radius, "withdraw")
        self.sorter = ContainerSorter(self.navigator, self.data, self.progress)
        records = self.store.list(self.world_id, self.data["dimension"])
        if not records:
            raise ExecutionError("CONTAINER_MEMORY_EMPTY")
        self.progress("resolving")
        resolved = []
        for request in self.p.items:
            name, category = await self.resolve(request.item_name)
            resolved.append({"item_name": name, "requested": request.count, "category": category,
                             "initial": inventory_counts(await self.runtime.snapshot()).get(name, 0),
                             "taken": 0})
        self.data["requests"] = resolved
        self.progress("withdrawing")
        for request in resolved:
            sources = self.source_order(records, request["category"])
            for record in sources[:self.p.max_containers]:
                if request["taken"] >= request["requested"]:
                    break
                try:
                    observation = await self.inspect(record)
                    self.data["containers_checked"] += 1
                    taken = await self.take_from(record, request["item_name"],
                                                  request["requested"] - request["taken"], observation)
                    request["taken"] += taken
                    self.data["sources"].append({"item_name": request["item_name"],
                                                 "container_id": record["container_id"], "taken": taken})
                except ExecutionError as error:
                    if error.uncertain or error.code not in {
                        "CONTAINER_CHANGED", "CONTAINER_UNREACHABLE", "WRONG_BLOCK", "OUT_OF_RANGE",
                        "CHUNK_UNAVAILABLE", "NO_LINE_OF_SIGHT", "NO_SPACE", "INSUFFICIENT_ITEMS",
                    }:
                        raise
                    self.data["errors"].append({"container_id": record["container_id"],
                                                "item_name": request["item_name"], "code": error.code})
                    self.progress("source_skipped")
            if request["taken"] < request["requested"]:
                await self.sorter.flush()
                self.progress("insufficient")
                raise ExecutionError("ITEMS_INSUFFICIENT")
        await self.sorter.flush()
        self.data["stage"] = "verifying"
        self.data["inventory_current"] = True
        return self.data
