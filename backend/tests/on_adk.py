"""With TEST_RUNTIME=adk every test runs its agents on ADK, unless they name a runtime. These do not
hold there, each for its reason; they are skipped, and run as ever without the setting."""

SAVED = "it reads the conversation Classic saves; ADK keeps a session (tests/test_adk_runtime.py)"
ADDRESS = "its team has an outside agent given by its address, which works only on Classic"
NAMED = "it compares Classic with ADK, and names Classic by leaving the runtime out"

NOT_ON_ADK = {
    "test_engine_action_log.py::test_a_run_is_the_same_with_the_log_on_or_off": "ADK always keeps the action log",
    "test_outcome_unknown.py::test_with_the_log_off_nothing_changes": "ADK always keeps the action log",
    "test_recovery.py::test_a_parent_that_reaches_a_child_still_held_is_put_down_not_told_it_is_running": (
        "on ADK the parent waits for the child instead (tests/test_adk_teams.py)"
    ),
    **dict.fromkeys(
        (
            "test_engine_action_log.py::test_interrupted_before_the_call_started_it_carries_on_and_runs_it_once",
            "test_engine_action_log.py::test_interrupted_after_a_class_d_call_ran_it_is_never_repeated",
            "test_engine_action_log.py::test_interrupted_after_write_file_ran_it_finds_its_file_and_carries_on",
            "test_engine_action_log.py::test_interrupted_after_present_result_ran_it_shows_the_result_once",
            "test_engine_action_log.py::test_a_delegated_run_stopped_with_its_parent_is_carried_on_not_started_again",
            "test_engine_action_log.py::test_interrupted_after_the_call_was_recorded_it_is_answered_from_the_log",
            "test_engine_action_log.py::test_a_crash_while_carrying_out_an_approved_call_never_repeats_it",
            "test_engine_action_log.py::test_a_rejection_is_not_given_again_when_a_later_turn_is_approved",
            "test_outcome_checks.py::test_a_call_cut_short_asks_whether_it_happened_and_the_run_waits",
        ),
        SAVED,
    ),
    **dict.fromkeys(
        (
            "test_teams.py::test_a_team_working_in_parallel",
            "test_credentials_everywhere.py::test_no_credential_is_in_any_answer_any_table_or_anything_sent_out",
            "test_evals_platform.py::test_a_team_contacts_no_outside_agent_and_its_workers_are_held_to_the_rules",
            "test_worker_keys.py::test_an_agent_saved_before_this_still_works_and_shows_its_key_to_nobody",
            "test_worker_keys.py::test_an_outside_agent_that_repeats_its_key_does_not_put_it_in_the_run",
        ),
        ADDRESS,
    ),
    **dict.fromkeys(
        (
            "test_a2a.py::test_what_a_team_needs_before_it_is_published",
            "test_a2a_runs.py::test_what_a_team_may_not_ask",
            "test_adk_runtime.py::test_with_adk_switched_off_recovery_fails_the_run_with_the_reason",
            "test_adk_teams.py::test_the_same_team_makes_the_same_result_on_classic",
            "test_adk_teams.py::test_teams_that_ask_each_other_do_not_go_round",
            "test_evals_api.py::test_a_case_is_added_changed_run_live_then_recorded_and_deleted",
            "test_recovery.py::test_only_single_agent_runs_with_the_log_are_resumable",
            "test_runtime_move.py::",
            "test_runtime_switch.py::",
            "test_sandbox.py::test_a_runtime_not_enabled_here_or_an_oversized_agent_is_refused",
        ),
        NAMED,
    ),
}


def why_not(nodeid: str) -> str | None:
    test = nodeid.replace("\\", "/").rsplit("tests/", 1)[-1]
    for t, why in NOT_ON_ADK.items():
        if test == t or test.startswith(t if t.endswith("::") else f"{t}["):
            return why
    return None
