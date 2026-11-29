from __future__ import annotations

from workforce.employees import EMPLOYEES
from workforce.llm import ModelProvider, parse_json_response
from workforce.schemas import Task


class Director:
    def __init__(self, model: ModelProvider):
        self.model = model

    def plan(self, objective: str) -> list[Task]:
        roles = ", ".join(k for k in EMPLOYEES if k != "director")
        response = parse_json_response(self.model.complete(
            "You are the AI Director. Plan carefully, do not claim work has been done. "
            "Avoid risky or destructive actions. Return only valid JSON.",
            f"Break this software maintenance objective into 1-5 independent or dependent tasks. "
            f"Use only these employee role ids: {roles}. Dependencies reference earlier task indices "
            f"as integers. Return {{\"tasks\":[{{\"title\":str,\"description\":str,"
            f"\"role\":str,\"depends_on\":[integer]}}]}}. Objective: {objective}"))
        items = response.get("tasks")
        if not isinstance(items, list) or not 1 <= len(items) <= 5:
            raise ValueError("Director must return between one and five tasks")
        tasks: list[Task] = []
        for index, item in enumerate(items):
            if not isinstance(item, dict):
                raise TypeError("Each planned task must be an object")
            role = item.get("role")
            if role not in EMPLOYEES or role == "director":
                raise ValueError(f"Director assigned invalid role: {role}")
            deps = item.get("depends_on", [])
            if not isinstance(deps, list) or any(not isinstance(dep, int) or dep < 0 or dep >= index for dep in deps):
                raise ValueError("Task dependency must refer only to an earlier planned task")
            tasks.append(Task(title=str(item["title"]), description=str(item["description"]), role=role,
                              dependencies=[tasks[dep].id for dep in deps]))
        return tasks
