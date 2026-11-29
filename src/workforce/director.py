from __future__ import annotations

import re

from workforce.employees import EMPLOYEES
from workforce.llm import ModelProvider, parse_json_response
from workforce.schemas import Task


class Director:
    def __init__(self, model: ModelProvider):
        self.model = model

    def plan(self, objective: str) -> list[Task]:
        roles = ", ".join(k for k in EMPLOYEES if k != "director")
        system = ("You are the AI Director. Return only valid JSON. Plan, do not claim work was done. "
                  "Avoid risky or destructive actions.")
        prompt = (
            f"Plan one task for a focused code change, at most three concise tasks otherwise, using only these roles: {roles}. "
            "Preserve the objective's target, scope and safety constraints in every task; "
            "repeat explicit restrictions in each task description. "
            "The workflow automatically performs independent code review and pytest QA; "
            "do not create separate code_reviewer or qa_engineer tasks for the same change. "
            "never add changes when the objective says not to modify. "
            "Dependencies are 0-indexed integers referring only to earlier tasks: "
            "task 0 has [], task 1 may have [0], task 2 may have [0,1]. "
            "Use [] for independent tasks. Keep titles and descriptions short. "
            'Return {"tasks":[{"title":"...","description":"...",'
            '"role":"...","depends_on":[]}]}.\n'
            f"\nObjective: {objective}")
        correction = ""
        last_error: TypeError | ValueError | None = None
        for attempt in range(3):
            response_text = self.model.complete(system, prompt + correction)
            try:
                response = parse_json_response(response_text)
                tasks = self._parse_tasks(response)
                return self._consolidate_focused_change(objective, tasks)
            except (TypeError, ValueError) as exc:
                last_error = exc
                if attempt < 2:
                    correction = (
                        f"\nYour previous plan failed validation: {type(exc).__name__}: {exc}. "
                        "Return a corrected complete JSON plan. Dependencies may only refer to earlier tasks "
                        "using exact earlier task titles or zero-based earlier indices. Do not use self, "
                        "forward, duplicate, or ambiguous dependencies."
                    )
        raise ValueError(f"Director failed to produce a valid plan after three attempts: {last_error}") from last_error

    @staticmethod
    def _parse_tasks(response: dict) -> list[Task]:
        items = response.get("tasks")
        if not isinstance(items, list) or not 1 <= len(items) <= 5:
            raise ValueError("Director must return between one and five tasks")
        tasks: list[Task] = []
        prior_titles: dict[str, list[int]] = {}
        for index, item in enumerate(items):
            if not isinstance(item, dict):
                raise TypeError("Each planned task must be an object")
            role = item.get("role")
            if role not in EMPLOYEES or role == "director":
                raise ValueError(f"Director assigned invalid role: {role}")
            title = str(item.get("title", "")).strip()
            description = str(item.get("description", "")).strip()
            if not title or not description:
                raise ValueError("Every planned task requires a non-empty title and description")
            deps = item.get("depends_on", [])
            if not isinstance(deps, list):
                raise TypeError("Task dependencies must be a list of earlier task indices or titles")
            dependency_indices: list[int] = []
            for dependency in deps:
                if type(dependency) is int:
                    dependency_index = dependency
                elif isinstance(dependency, str):
                    matches = prior_titles.get(dependency.strip(), [])
                    if len(matches) != 1:
                        raise ValueError("Task dependency title must uniquely identify an earlier task")
                    dependency_index = matches[0]
                else:
                    raise ValueError("Task dependency must be an earlier task index or exact title")
                if dependency_index < 0 or dependency_index >= index:
                    raise ValueError("Task dependency must refer only to an earlier planned task")
                if dependency_index in dependency_indices:
                    raise ValueError("Task dependencies must not contain duplicates")
                dependency_indices.append(dependency_index)
            task = Task(title=title, description=description, role=role,
                        dependencies=[tasks[dep].id for dep in dependency_indices])
            tasks.append(task)
            prior_titles.setdefault(title, []).append(index)
        return tasks

    @staticmethod
    def _consolidate_focused_change(objective: str, tasks: list[Task]) -> list[Task]:
        """Avoid redundant planner tasks when the workflow already owns review and QA.

        For a focused implementation objective with one implementation role, fold
        architectural inspection, test execution, review, and reporting subtasks
        into that implementation task. The graph still performs its own independent
        model review and sandboxed pytest gate before marking the task complete.
        """
        change_request = re.search(
            r"\b(fix|repair|correct|implement|add|update|change|refactor|create|remove|"
            r"perbaiki|ubah|tambah|buat|hapus)\b",
            objective.lower(),
        )
        if not change_request or len(tasks) < 2:
            return tasks
        implementation_roles = {"python_developer", "data_engineer", "ml_engineer", "devops_engineer"}
        workflow_roles = implementation_roles | {"software_architect", "qa_engineer", "code_reviewer"}
        if any(task.role not in workflow_roles for task in tasks):
            return tasks
        candidates = [task for task in tasks if task.role in implementation_roles]
        if len({task.role for task in candidates}) != 1 or not candidates:
            return tasks
        implementation = candidates[0]
        details = []
        for task in tasks:
            detail = f"- {task.title}: {task.description}"
            if detail not in details:
                details.append(detail)
        implementation.description = (
            f"Overall objective: {objective}\n"
            "Carry out the implementation plan below. The workflow will independently review the "
            "result and run sandboxed tests before completion:\n" + "\n".join(details)
        )
        implementation.dependencies = []
        return [implementation]
