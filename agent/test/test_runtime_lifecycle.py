"""Cross-operation lifecycle policy; never certifies game effects by itself."""
import unittest

from app.orchestration.lifecycle import Lifecycle, resume_policy, stopped, unknown_effects
from app.orchestration.models import FinishArgs
from app.orchestration.checks import Evidence
from app.orchestration.runtime import AgentRuntime, RuntimeState


class LifecycleTests(unittest.TestCase):
    def test_policy_matrix_for_settled_and_unsettled_stops(self):
        for reason in ("partial", "waiting_player", "waiting_world", "budget", "timeout",
                       "tool_failure", "model_error", "verification_failed"):
            for unsettled in (False, True):
                with self.subTest(reason=reason, unsettled=unsettled):
                    value = stopped(reason, game_goal=True, unsettled=unsettled)
                    self.assertEqual(value.resume_policy, "inspect" if unsettled else "continue")
                    self.assertEqual(value.effects_settled, not unsettled)
                    self.assertEqual(resume_policy({"lifecycle": value.model_dump()}), value.resume_policy)

    def test_closed_goals_and_clarification_do_not_authorize_resume(self):
        for reason in ("completed", "cancelled", "clarification", "unsupported", "internal_error"):
            self.assertEqual(stopped(reason, game_goal=True, unsettled=False).resume_policy, "none")
        self.assertEqual(stopped("partial", game_goal=False, unsettled=False).resume_policy, "none")
        cancelled = stopped("cancelled", game_goal=True, unsettled=True)
        self.assertEqual(cancelled.state, "cancelled")
        self.assertFalse(cancelled.effects_settled)
        self.assertEqual(cancelled.resume_policy, "none")

    def test_legacy_and_invalid_or_running_metadata_are_conservative(self):
        for status in ("waiting_player", "paused"):
            self.assertEqual(resume_policy({"task_status": status}), "continue")
        for status in ("running", "partial", "blocked", "cancelled", "failed"):
            self.assertEqual(resume_policy({"task_status": status}), "inspect")
        for metadata in ({}, {"version": 2}, {"state": "paused", "effects_settled": False,
                                               "resume_policy": "continue"}, Lifecycle().model_dump()):
            self.assertEqual(resume_policy({"task_status": "waiting_player", "lifecycle": metadata}), "inspect")

    def test_all_operation_types_use_the_same_runtime_policy(self):
        # No inventory receipt is required to preserve a task; effect checking
        # is separate and remains operation-specific.
        for operation in ("gather_resource", "craft_item", "transfer_item", "furnace_add_input", "place_block"):
            for reason in ("partial", "waiting_player", "budget", "tool_failure"):
                state = RuntimeState(goal_text="original", evidence=Evidence())
                state.evidence.goal.kind = "action"
                state.evidence.actions.add(operation)
                AgentRuntime._stop_lifecycle(None, state, reason)
                self.assertEqual(state.lifecycle.resume_policy, "continue")
                self.assertEqual(state.lifecycle.state, "waiting_player" if reason == "waiting_player" else "paused")

    def test_cleanup_cannot_erase_unknown_effect_barrier(self):
        state = RuntimeState(goal_text="test", pending=True)
        state.evidence.goal.kind = "action"
        AgentRuntime._stop_lifecycle(None, state, "timeout")
        state.pending = False
        AgentRuntime._stop_lifecycle(None, state, "waiting_player")
        self.assertEqual(state.lifecycle.state, "needs_inspection")

    def test_query_tasks_can_resume_after_budget_without_authorizing_actions(self):
        state = RuntimeState(goal_text="查询多个地点")
        state.evidence.goal.kind = "query"
        AgentRuntime._stop_lifecycle(None, state, "budget")
        self.assertEqual(state.lifecycle.resume_policy, "continue")
        self.assertEqual(state.lifecycle.stop_reason, "budget")
        self.assertFalse(state.evidence.actions)

    def test_clarification_guard_cannot_be_overridden_by_finish_reason(self):
        state = RuntimeState(goal_text="test", stop_guard="clarification")
        state.evidence.goal.kind = "action"
        AgentRuntime._stop_lifecycle(None, state, "waiting_player")
        self.assertEqual(state.lifecycle.resume_policy, "none")

    def test_old_finish_arguments_and_structured_reasons_validate(self):
        self.assertIsNone(FinishArgs(status="partial", summary="test").reason)
        self.assertEqual(FinishArgs(status="partial", summary="test", reason="waiting_player").reason, "waiting_player")
        with self.assertRaises(ValueError):
            FinishArgs(status="partial", summary="test", reason="arbitrary")

    def test_unknown_nested_receipts_are_preserved_but_known_failures_are_settled(self):
        self.assertFalse(unknown_effects({"success": False, "error": {"code": "MATERIALS_MISSING"}}))
        self.assertTrue(unknown_effects({"success": False, "error": {"code": "SKILL_FAILED"}, "data": {
            "steps": [{"result": {"success": False, "data": {"status": "uncertain"}}}]}}))
