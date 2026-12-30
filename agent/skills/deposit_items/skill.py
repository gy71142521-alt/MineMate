import asyncio
import logging

from app.containers import ContainerStore
from app.execution.manager import ExecutionError, inventory_counts
from ..base import Skill
from ..container_helpers import ContainerNavigator, ContainerSorter
from ..explore_and_find import player, position, distance
from ..models import SkillCheck, SkillVerification
from ..runtime import SkillRuntime
from . import metadata

logger = logging.getLogger("minemate.skills")
RECOVERABLE = {"CONTAINER_CHANGED", "CONTAINER_UNREACHABLE", "WRONG_BLOCK", "OUT_OF_RANGE",
               "CHUNK_UNAVAILABLE", "NO_LINE_OF_SIGHT", "NO_SPACE", "INSUFFICIENT_ITEMS"}


class DepositItems(Skill):
    name, description = metadata.NAME, metadata.DESCRIPTION
    parameters = metadata.DepositParameters
    preconditions, success_criteria = metadata.PRECONDITIONS, metadata.SUCCESS_CRITERIA
    required_tools = metadata.REQUIRED_TOOLS

    def __init__(self, store: ContainerStore, world_id: str):
        self.store, self.world_id = store, world_id

    async def execute(self, runtime: SkillRuntime, parameters: metadata.DepositParameters) -> dict:
        return await _Deposit(runtime, parameters, self.store, self.world_id).run()

    def verify(self, parameters, data: dict, before: dict, after: dict) -> SkillVerification:
        final = inventory_counts(after)
        _, dimension = player(after)
        requests, receipts = data["requests"], data["transfers"]
        sums = {r["item_name"]: sum(t["count"] for t in receipts if t["direction"] == "deposit"
                                    and t["item_name"] == r["item_name"]) for r in requests}
        return SkillVerification(checks=[
            SkillCheck(criterion="items_deposited", passed=bool(requests) and all(
                r["requested"] > 0 and r["deposited"] == r["requested"] == sums[r["item_name"]] for r in requests), observed=requests),
            SkillCheck(criterion="original_inventory_preserved", passed=all(
                final.get(name, 0) >= count for name, count in data["retained"].items()), observed={"retained": data["retained"], "final": final}),
            SkillCheck(criterion="container_changes_verified", passed=bool(data["evidence"]) and
                sum(e["count"] for e in data["evidence"]) == sum(sums.values()) and all(
                    e["verified"] and e["after"] >= e["before"] + e["count"] for e in data["evidence"]), observed=data["evidence"]),
            SkillCheck(criterion="same_dimension", passed=dimension == data["dimension"] == before["player"]["dimension"], observed=dimension),
        ])


class _Deposit:
    def __init__(self, runtime: SkillRuntime, parameters: metadata.DepositParameters, store: ContainerStore, world_id: str):
        self.runtime, self.p, self.store = runtime, parameters, store
        self.nav: ContainerNavigator | None = None
        self.records: list[dict] = []
        self.source: dict | None = None
        self.data = {"stage": "starting", "mode": parameters.mode, "world_id": world_id, "dimension": None,
            "origin": None, "baseline": {}, "retained": {}, "requests": [], "transfers": [], "evidence": [],
            "issues": [], "truncated": False, "remaining_inventory": {}, "source_id": None, "transfer_count": 0}

    def progress(self, stage: str) -> None:
        self.data["stage"] = stage
        for request in self.data["requests"]:
            request["held"] = request["acquired"] - request["deposited"]
        self.runtime.report_progress(self.data)

    def issue(self, ident: str | None, name: str | None, code: str) -> None:
        self.data["issues"] = [*self.data["issues"], {"container_id": ident, "item_name": name, "code": code}][-32:]
        self.progress("issue")

    async def world(self) -> dict:
        world = await self.runtime.snapshot()
        _, dimension = player(world)
        if dimension != self.data["dimension"]:
            raise ExecutionError("DIMENSION_CHANGED")
        inventory_counts(world)
        return world

    async def new_source(self) -> dict:
        # 使用任务开始时的历史快照，不能先登记本次发现再做差集。
        scan = await self.nav.call("inspect_containers", {"radius": self.p.search_radius, "max_results": 16})
        await self.world()  # 扫描期间换维度/断线时不得沿用旧世界候选。
        known_ids = {r["container_id"] for r in self.records}
        known_points = {tuple(p[a] for a in ("x", "y", "z")) for r in self.records for p in r["positions"]}
        evidence = {"method": "new", "basis": "container_memory", "known_count": len(self.records),
            "candidates": [], "excluded": [], "truncated": scan.get("truncated") is True,
            "coverage_complete": False, "requires_clarification": True, "selected_id": None}
        self.data["source_selection"] = evidence
        self.progress("selecting_source")
        choices = scan.get("containers")
        if not isinstance(choices, list) or len(choices) > 16:
            raise ExecutionError("SOURCE_SCAN_INCOMPLETE")
        incomplete = scan.get("truncated") is not False
        seen = set()
        for choice in choices:
            if not isinstance(choice, dict):
                incomplete = True
                continue
            ident, points = choice.get("containerId"), choice.get("positions")
            if (not isinstance(ident, str) or not ident or choice.get("pairingComplete") is not True
                    or choice.get("dimension") != self.data["dimension"]
                    or not isinstance(points, list) or not 1 <= len(points) <= 2):
                incomplete = True
                continue
            try:
                points = [position(p) for p in points]
            except ExecutionError:
                incomplete = True
                continue
            if any(any(p[a] != int(p[a]) for a in ("x", "y", "z")) for p in points):
                incomplete = True
                continue
            if min(distance(p, self.data["origin"]) for p in points) > self.p.search_radius:
                continue
            if ident in seen:
                continue
            seen.add(ident)
            entry = {"container_id": ident, "positions": points}
            # 双箱扩建、原位重放等与历史位置重叠的容器，不冒充新来源。
            if ident in known_ids or any(tuple(p[a] for a in ("x", "y", "z")) in known_points for p in points):
                evidence["excluded"].append({**entry, "reason": "known_identity_or_position"})
            else:
                evidence["candidates"].append(entry)
        self.progress("selecting_source")
        if incomplete:
            raise ExecutionError("SOURCE_SCAN_INCOMPLETE")
        candidates = evidence["candidates"]
        if len(candidates) != 1:
            raise ExecutionError("SOURCE_CONTAINER_AMBIGUOUS" if candidates else "NEW_SOURCE_NOT_FOUND")
        selected = candidates[0]
        evidence.update(requires_clarification=False, selected_id=selected["container_id"])
        self.progress("source_selected")
        logger.info("[Containers] 依据容器记忆选择新源箱 container=%s known=%d candidates=1",
                    selected["container_id"], len(self.records))
        return selected

    async def resolve(self, query: str) -> str:
        result = await self.nav.call("resolve_resource", {"query": query, "kind": "item"})
        candidates = result.get("candidates") or []
        if not candidates or result.get("ambiguous") is not False:
            raise ExecutionError("RESOURCE_AMBIGUOUS" if candidates else "RESOURCE_UNKNOWN")
        name = candidates[0].get("name")
        if candidates[0].get("kind") != "item" or not isinstance(name, str):
            raise ExecutionError("INVALID_RESOURCE_RESULT")
        return name

    async def inspect(self, record: dict) -> tuple[dict, dict]:
        own, _ = player(await self.world())
        parts = [position(p) for p in record["positions"]]
        if min(distance(p, self.data["origin"]) for p in parts) > self.p.search_radius:
            raise ExecutionError("OUT_OF_RANGE")
        target = min(parts, key=lambda p: distance(p, own))
        await self.sorter.visit(record["container_id"], target)
        # 只有已加载位置的直接查询才能判定消失；无法交互不能推断箱子不存在。
        try:
            located = await self.nav.call("inspect_containers", {"position": target})
        except ExecutionError as error:
            if error.code == "CHUNK_UNAVAILABLE" and not error.uncertain:
                self.mark(record["container_id"], "unavailable")
            raise
        if located.get("exists") is False:
            self.mark(record["container_id"], "missing")
            raise ExecutionError("CONTAINER_CHANGED")
        if not any(c.get("containerId") == record["container_id"] and c.get("pairingComplete") is True
                   for c in located.get("containers", [])):
            self.mark(record["container_id"], "unavailable")
            raise ExecutionError("CONTAINER_CHANGED")
        if not await self.nav.approach(target):
            raise ExecutionError("CONTAINER_UNREACHABLE")
        value = await self.nav.call("open_container", {"position": target})
        await self.world()
        if (value.get("containerId") != record["container_id"] or value.get("dimension") != self.data["dimension"]
                or value.get("inventoryObserved") is not True or value.get("pairingComplete") is not True
                or not isinstance(value.get("items"), list)):
            raise ExecutionError("CONTAINER_CHANGED")
        return value, target

    def mark(self, ident: str, state: str) -> None:
        # 源箱可未登记，不为它凭空创建用途；目标箱的确定状态同步到既有记忆。
        if any(r["container_id"] == ident for r in self.records):
            self.store.mark(self.data["world_id"], self.data["dimension"], ident, state)
            for record in self.records:
                if record["container_id"] == ident:
                    record["state"] = state

    @staticmethod
    def count(observation: dict, name: str) -> int:
        total = 0
        for item in observation["items"]:
            if type(item.get("count")) is not int or item["count"] <= 0 or not isinstance(item.get("name"), str):
                raise ExecutionError("INVALID_CONTAINER_OBSERVATION")
            if item["name"] == name:
                total += item["count"]
        return total

    async def transfer(self, record: dict, target: dict, name: str, amount: int, direction: str) -> int:
        if self.data["transfer_count"] >= self.p.max_transfers:
            raise ExecutionError("TRANSFER_LIMIT")
        args = {"position": target, "direction": direction, "item_name": name, "count": amount,
                "allow_partial": True, "expected_container_id": record["container_id"]}
        if direction == "deposit":
            args["retain_count"] = self.data["retained"].get(name, 0)
        value = await self.nav.call("transfer_item", args)
        delta = value.get("inventoryDelta")
        n = delta if direction == "withdraw" else -delta if type(delta) is int else None
        if (type(n) is not int or not 0 < n <= amount or value.get("containerDelta") != -delta):
            raise ExecutionError("TRANSFER_NOT_CONFIRMED", uncertain=True)
        # 摘要按物品/方向聚合，最多16项；完整容器ID与逐次回执保留在执行账本。
        self.data["transfer_count"] += 1
        receipt = next((t for t in self.data["transfers"] if t["item_name"] == name and t["direction"] == direction), None)
        if receipt is None:
            receipt = {"item_name": name, "direction": direction, "count": 0, "calls": 0}
            self.data["transfers"].append(receipt)
        receipt["count"] += n
        receipt["calls"] += 1
        self.sorter.changed()
        self.progress("transferred")
        return n

    def record_evidence(self, ident: str, name: str, before: int, after: int, moved: int) -> None:
        # 每次重开箱独立判定，汇总只保存最多8种物品，不能用后续增量掩盖前次失败。
        evidence = next((e for e in self.data["evidence"] if e["item_name"] == name), None)
        if evidence is None:
            evidence = {"item_name": name, "before": 0, "after": 0, "count": 0, "checks": 0, "verified": True}
            self.data["evidence"].append(evidence)
        evidence["before"] += before
        evidence["after"] += after
        evidence["count"] += moved
        evidence["checks"] += 1
        evidence["verified"] &= after >= before + moved
        evidence["last_container_id"] = ident
        self.progress("verified_container")

    async def prepare(self) -> None:
        explicit = {}
        for item in self.p.items:
            name = await self.resolve(item.item_name)
            if name in explicit:
                raise ExecutionError("DUPLICATE_RESOLVED_ITEM")
            explicit[name] = item.count
        baseline = self.data["baseline"]
        if self.p.mode == "receive":
            # 基线在Skill开始时读取。持原租约等待，期间不采集、不合成、不另起拾取任务。
            with self.runtime.receiving() as finished:
                await self.nav.call("announce_item_receipt", {"seconds": self.p.receive_seconds})
                self.progress("receiving")
                logger.info("[Containers] 接收窗口已开启，最长 %d 秒，可由玩家提前结束。", self.p.receive_seconds)
                deadline = asyncio.get_running_loop().time() + self.p.receive_seconds
                while True:
                    remaining = max(0, deadline - asyncio.get_running_loop().time())
                    if not finished.is_set() and remaining > 0:
                        try:
                            await asyncio.wait_for(finished.wait(), min(0.5, remaining))
                        except TimeoutError:
                            pass
                    now = inventory_counts(await self.world())
                    if any(now.get(k, 0) < v for k, v in baseline.items()):
                        raise ExecutionError("INVENTORY_CHANGED")
                    if finished.is_set() or asyncio.get_running_loop().time() >= deadline:
                        self.data["receive_end_reason"] = "player_finished" if finished.is_set() else "timeout"
                        # Freeze the closed window before classification or any deposit.
                        # Runtime may later store this cargo without receiving it again.
                        self.data["received_inventory"] = dict(now)
                        self.progress("received")
                        break
            amounts = {k: v - baseline.get(k, 0) for k, v in now.items() if v > baseline.get(k, 0)}
            if not amounts:
                raise ExecutionError("NO_NEW_ITEMS")
            # Preserve declared item order, independent of inventory slot order.
            desired = explicit.copy() if explicit else amounts.copy()
            self.data["retained"] = baseline.copy()
        elif self.p.mode == "inventory":
            amounts = inventory_counts(await self.world())
            desired = explicit
            self.data["retained"] = {k: max(0, v - explicit.get(k, 0)) for k, v in baseline.items()}
        else:
            if self.p.source_selection == "new":
                self.source = await self.new_source()
            else:
                point = self.p.source_position.model_dump()
                if distance(point, self.data["origin"]) > self.p.search_radius:
                    raise ExecutionError("OUT_OF_RANGE")
                located = await self.nav.call("inspect_containers", {"position": point})
                choices = located.get("containers") or []
                if located.get("exists") is not True or len(choices) != 1:
                    raise ExecutionError("SOURCE_CONTAINER_MISSING")
                identity = choices[0]
                self.source = {"container_id": identity["containerId"], "positions": identity["positions"]}
            self.data["source_id"] = self.source["container_id"]
            source_observation, _ = await self.inspect(self.source)
            amounts = {}
            for item in source_observation["items"]:
                amounts[item["name"]] = amounts.get(item["name"], 0) + item["count"]
            desired = explicit or amounts.copy()
            self.data["retained"] = baseline.copy()
        if not desired:
            raise ExecutionError("NO_ITEMS_TO_DEPOSIT")
        if len(desired) > 8 or any(n > 4096 for n in desired.values()):
            raise ExecutionError("DEPOSIT_ITEM_LIMIT")
        for name, requested in desired.items():
            classification = await self.nav.call("classify_container_item", {"item_name": name})
            category = classification.get("category")
            if not isinstance(category, str):
                raise ExecutionError("INVALID_ITEM_CLASSIFICATION")
            self.data["requests"].append({"item_name": name, "category": category, "requested": requested,
                "available": amounts.get(name, 0), "acquired": 0 if self.source else min(requested, amounts.get(name, 0)),
                "deposited": 0, "remaining": requested, "held": 0})
        self.progress("prepared")

    async def prepare_continuation(self, continuation: dict, snapshot: dict) -> None:
        from app.orchestration.source_haul_progress import progress_value, check_inventory, check_source, ProgressError
        try:
            value = progress_value({"source_haul_progress": continuation})
            check_inventory(value, snapshot)
            if value.world_id != self.data["world_id"] or self.p.mode != "container":
                raise ProgressError("HAUL_WORLD_CHANGED")
            self.data.update(origin=value.origin.model_dump(), baseline=dict(value.baseline_inventory),
                             retained=dict(value.baseline_inventory), source_id=value.source_id,
                             evidence=[dict(e) for e in value.evidence], source_haul_resumed=True)
            self._haul_context = value.model_copy(deep=True)
            self.source = {"container_id": value.source_id, "positions": [p.model_dump() for p in value.source_positions]}
            self.nav = ContainerNavigator(self.runtime, self.data["origin"], self.p.search_radius, "haul-resume")
            self.sorter = ContainerSorter(self.nav, self.data, self.progress)
            # This read uses the original identity; new_source() is never called.
            observed, _ = await self.inspect(self.source)
            check_source(value, observed)
            check_inventory(value, await self.world())
            for target in value.targets:
                classification = await self.nav.call("classify_container_item", {"item_name": target.item_name})
                if not isinstance(classification.get("category"), str):
                    raise ExecutionError("INVALID_ITEM_CLASSIFICATION")
                self.data["requests"].append({"item_name": target.item_name, "category": classification["category"],
                    "requested": target.requested, "available": value.source_initial.get(target.item_name, 0),
                    "acquired": target.acquired, "deposited": target.deposited,
                    "remaining": target.requested - target.deposited, "held": target.acquired - target.deposited})
                for direction, amount in (("withdraw", target.acquired), ("deposit", target.deposited)):
                    if amount:
                        self.data["transfers"].append({"item_name": target.item_name, "direction": direction, "count": amount, "calls": 0})
            self.progress("resuming_cargo")
        except ProgressError as error:
            raise ExecutionError(error.code) from None

    def targets(self, request: dict) -> list[dict]:
        candidates = [r for r in self.records if r.get("state") not in {"missing", "replaced"}
            and r.get("category") == request["category"] and r["container_id"] != self.data["source_id"]
            and min(distance(p, self.data["origin"]) for p in r["positions"]) <= self.p.search_radius]
        candidates.sort(key=lambda r: (distance(r["position"], self.data["origin"]), r["container_id"]))
        return candidates

    async def deposit(self, request: dict) -> bool:
        name = request["item_name"]
        candidates = self.targets(request)
        if not candidates:
            self.issue(None, name, "NO_CATEGORY_CONTAINER")
            return False
        self.data["truncated"] |= len(candidates) > self.p.max_containers
        for record in candidates[:self.p.max_containers]:
            if request["deposited"] >= request["acquired"]:
                return True
            try:
                observation, target = await self.inspect(record)
                initial, moved = self.count(observation, name), 0
                try:
                    while request["deposited"] < request["acquired"]:
                        n = await self.transfer(record, target, name, request["acquired"] - request["deposited"], "deposit")
                        request["deposited"] += n
                        request["remaining"] = request["requested"] - request["deposited"]
                        moved += n
                        self.progress("depositing")
                except ExecutionError as error:
                    if error.uncertain or error.code not in {"NO_SPACE", "INSUFFICIENT_ITEMS"}:
                        raise
                    self.issue(record["container_id"], name, error.code)
                if moved:
                    # 独立重开箱确认实际新增；不只依靠工具completed文字。
                    checked, _ = await self.inspect(record)
                    after = self.count(checked, name)
                    self.record_evidence(record["container_id"], name, initial, after, moved)
                    if after < initial + moved:
                        raise ExecutionError("DEPOSIT_NOT_VERIFIED", uncertain=True)
                    self.store.observe(self.data["world_id"], self.data["dimension"], checked)
            except ExecutionError as error:
                if error.uncertain or error.code not in RECOVERABLE:
                    raise
                self.issue(record["container_id"], name, error.code)
        return request["deposited"] >= request["acquired"]

    async def transport(self) -> None:
        """先装满一趟可运货物，再按类别送入仓库；不按物品各跑一趟。"""
        blocked: set[str] = set()
        # A continuation may already be carrying cargo. Deliver that cargo
        # before taking anything else from the source; original counts remain retained.
        if self.data.get("source_haul_resumed"):
            for request in self.data["requests"]:
                if request["acquired"] > request["deposited"] and not await self.deposit(request):
                    blocked.add(request["item_name"])
        while True:
            pending = [r for r in self.data["requests"] if r["item_name"] not in blocked
                       and r["acquired"] < min(r["requested"], r["available"])]
            if not pending:
                return
            try:
                observation, target = await self.inspect(self.source)
                if self.data.get("source_haul_resumed"):
                    from app.orchestration.source_haul_progress import check_source, ProgressError
                    expected = self._haul_context.model_copy(deep=True)
                    counts = {r["item_name"]: r["acquired"] for r in self.data["requests"]}
                    for item in expected.targets:
                        item.acquired = counts[item.item_name]
                    try:
                        check_source(expected, observation)
                    except ProgressError as error:
                        raise ExecutionError(error.code) from None
            except ExecutionError as error:
                if error.uncertain or error.code not in RECOVERABLE:
                    raise
                self.issue(self.data["source_id"], None, error.code)
                return
            loaded = 0
            for request in pending:
                name = request["item_name"]
                if not self.targets(request):
                    self.issue(None, name, "NO_CATEGORY_CONTAINER")
                    blocked.add(name)
                    continue
                available = self.count(observation, name)
                needed = min(request["requested"], request["available"]) - request["acquired"]
                if not available:
                    blocked.add(name)
                    continue
                while needed > 0 and available > 0:
                    try:
                        n = await self.transfer(self.source, target, name, min(needed, available), "withdraw")
                    except ExecutionError as error:
                        if error.uncertain or error.code not in RECOVERABLE:
                            raise
                        self.issue(self.data["source_id"], name, error.code)
                        # 无空槽时其它物品仍可能叠入已有栈；继续检查本趟其它清单项。
                        if error.code != "NO_SPACE":
                            blocked.add(name)
                        break
                    request["acquired"] += n
                    loaded += n
                    needed -= n
                    available -= n
                    self.progress("loading")
            if loaded == 0:
                return
            self.progress("delivering")
            for request in self.data["requests"]:
                if request["acquired"] > request["deposited"] and not await self.deposit(request):
                    # 当前货物放不下就不再替该物品拿下一趟，其余类别仍可完成。
                    blocked.add(request["item_name"])

    async def run(self) -> dict:
        before = await self.runtime.snapshot()
        self.data["origin"], self.data["dimension"] = player(before)
        self.data["baseline"] = inventory_counts(before)
        self.nav = ContainerNavigator(self.runtime, self.data["origin"], self.p.search_radius, "deposit")
        self.sorter = ContainerSorter(self.nav, self.data, self.progress)
        self.records = self.store.list(self.data["world_id"], self.data["dimension"])
        if not self.records:
            raise ExecutionError("CONTAINER_MEMORY_EMPTY")
        continuation = self.runtime.continuation()
        if continuation is None:
            await self.prepare()
        else:
            await self.prepare_continuation(continuation, before)
        if self.source:
            await self.transport()
        else:
            for request in self.data["requests"]:
                await self.deposit(request)
        await self.sorter.flush()
        for request in self.data["requests"]:
            request["held"] = request["acquired"] - request["deposited"]
            self.progress("item_finished")
        self.data["remaining_inventory"] = inventory_counts(await self.world())
        self.progress("verifying")
        if any(r["remaining"] for r in self.data["requests"]):
            raise ExecutionError("DEPOSIT_INCOMPLETE")
        return self.data
