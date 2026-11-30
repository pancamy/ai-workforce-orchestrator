"""Prompt regressions use mocked inference and never bypass the execution gate."""

import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from workforce.agent import EmployeeAgent
from workforce.director import Director
from workforce.employees import EMPLOYEES
from workforce.schemas import Task


def test_director_prompt_preserves_scope_and_explains_zero_based_dependencies():
    model = Mock(spec=["complete"])
    model.complete.return_value = json.dumps({"tasks": [
        {"title": "Inspect", "description": "Inspect calculator; do not modify it",
         "role": "software_architect", "depends_on": []},
        {"title": "Report", "description": "Report addition defect; do not modify calculator",
         "role": "code_reviewer", "depends_on": [0]},
    ]})
    objective = "Inspect the synthetic calculator for an addition defect; do not modify it."

    tasks = Director(model).plan(objective)

    system, prompt = model.complete.call_args.args
    assert "valid JSON" in system and "do not claim work was done" in system
    assert "read-only analysis task" in prompt
    assert "0-indexed" in prompt and "only to earlier tasks" in prompt
    assert "task 0 has []" in prompt and "task 1 may have [0]" in prompt
    assert "task 2 may have [0,1]" in prompt and "independent tasks" in prompt
    assert "target, scope and safety constraints" in prompt
    assert "repeat explicit restrictions in each task description" in prompt
    assert "never add changes" in prompt and objective in prompt
    assert all(role in prompt for role in EMPLOYEES if role != "director")
    assert len(tasks) == 1
    assert tasks[0].role == "software_architect"
    assert tasks[0].dependencies == []


@pytest.mark.parametrize("items", [
    [{"title": "Bad", "description": "x", "role": "qa_engineer", "depends_on": [1]}],
    [{"title": "Bad", "description": "x", "role": "director", "depends_on": []}],
    [{"title": "Bad", "description": "x", "role": "qa_engineer", "depends_on": []}] * 6,
])
def test_director_prompt_does_not_replace_plan_validation(items):
    model = Mock(spec=["complete"])
    model.complete.return_value = json.dumps({"tasks": items})
    director = Director(model)
    tasks = director.plan("Inspect only; do not modify")
    assert len(tasks) == 1
    assert tasks[0].role == "software_architect"
    assert "Inspect only; do not modify" in tasks[0].description
    assert director.last_plan_fallback


def test_director_collapses_five_analysis_tasks_into_one_read_only_task():
    model = Mock(spec=["complete"])
    model.complete.return_value = json.dumps({"tasks": [
        {"title": str(i), "description": "Inspect only", "role": "qa_engineer", "depends_on": []}
        for i in range(5)
    ]})
    tasks = Director(model).plan("Inspect only")
    assert len(tasks) == 1
    assert tasks[0].role == "software_architect"


def test_employee_prompt_and_real_result_lead_to_done():
    model, tools = Mock(spec=["complete"]), Mock(spec=["dispatch"])
    model.complete.side_effect = [
        json.dumps({"tool": "list_files", "arguments": {"path": "."}, "summary": ""}),
        json.dumps({"tool": "done", "arguments": {}, "summary": "Found sample.txt"}),
    ]
    tools.dispatch.return_value = SimpleNamespace(ok=True, output="sample.txt")
    task = Task(title="Inspect sample", description="List files with list_files, then report what you saw; do not modify.")

    result = EmployeeAgent(EMPLOYEES["software_architect"], model, tools, 4).execute(task)

    assert result.status == "completed" and result.summary == "Found sample.txt"
    tools.dispatch.assert_called_once_with("list_files", {"path": "."})
    assert result.actions == [{"tool": "list_files", "arguments": {"path": "."},
                               "ok": True, "output": "sample.txt"}]
    assert model.complete.call_count == 2
    first, second = [call.args[1] for call in model.complete.call_args_list]
    for prompt in (first, second):
        assert task.description in prompt
        assert "evidence satisfies the objective" in prompt and "choose done immediately" in prompt
        assert "do not repeat tools or do extra work" in prompt
        assert "Never invent or simulate tool output" in prompt
        assert "without ok=true" in prompt and "safety constraints" in prompt
    assert "Step 1/4" in first and "Step 2/4" in second
    assert "list_files ok=True: sample.txt" in second
    assert 'read_file: {"path": string, exact file path from a successful list_files result}' in first
    assert "write_file:" not in first
    assert 'Verified existing workspace paths from successful list_files output: ["sample.txt"]' in second
    assert "relative/file.py" not in first + second


def test_employee_failed_action_is_reported_as_unverified():
    model, tools = Mock(spec=["complete"]), Mock(spec=["dispatch"])
    model.complete.side_effect = [
        json.dumps({"tool": "list_files", "arguments": {"path": "."}}),
        json.dumps({"tool": "done", "summary": "Blocked: listing failed; files remain unverified."}),
    ]
    tools.dispatch.return_value = SimpleNamespace(ok=False, output="Access denied")
    result = EmployeeAgent(EMPLOYEES["software_architect"], model, tools, 3).execute(
        Task(title="List files", description="List workspace files"))

    assert not result.actions[0]["ok"] and "unverified" in result.summary
    prompt = model.complete.call_args_list[1].args[1]
    assert "list_files ok=False: Access denied" in prompt
    assert "If blocked, choose done and state what remains unverified" in prompt
    assert "correct it using permitted tools or report blocked" in prompt


def test_employee_loop_guard_does_not_force_completion_or_repeat_identical_tool():
    model, tools = Mock(spec=["complete"]), Mock(spec=["dispatch"])
    model.complete.return_value = json.dumps({"tool": "list_files", "arguments": {"path": "."}})
    tools.dispatch.return_value = SimpleNamespace(ok=True, output="sample.txt")
    result = EmployeeAgent(EMPLOYEES["software_architect"], model, tools, 0).execute(
        Task(title="List files", description="List workspace files"))
    assert result.status == "incomplete"
    assert model.complete.call_count == 3
    assert tools.dispatch.call_count == 1
    assert not result.actions[-1]["ok"]
    assert "Loop guard" in result.actions[-1]["output"]


def test_developer_prompt_includes_exact_write_contract():
    model, tools = Mock(spec=["complete"]), Mock(spec=["dispatch"])
    model.complete.return_value = json.dumps({"tool": "done", "summary": "No change requested."})
    task = Task(title="Inspect", description="Review the function", role="python_developer")
    EmployeeAgent(EMPLOYEES["python_developer"], model, tools, 1).execute(task)
    prompt = model.complete.call_args.args[1]
    assert 'read_file: {"path": string, exact file path from a successful list_files result}' in prompt
    assert 'write_file: {"path": string, exact existing file path; "content": string, complete file contents}' in prompt
    assert "read the relevant file once, then use write_file" in prompt