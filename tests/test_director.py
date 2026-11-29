import json

import pytest

from workforce.director import Director


class FakeModel:
    def __init__(self, response):
        self.response = response

    def complete(self, system, prompt):
        return json.dumps(self.response)


def test_director_validates_role_and_dependencies():
    model = FakeModel({"tasks": [
        {"title": "Inspect", "description": "Read code", "role": "software_architect", "depends_on": []},
        {"title": "Test", "description": "Run tests", "role": "qa_engineer", "depends_on": [0]},
    ]})
    tasks = Director(model).plan("Improve validation")
    assert tasks[1].dependencies == [tasks[0].id]


def test_director_rejects_forward_dependencies():
    model = FakeModel({"tasks": [{"title": "Bad", "description": "x", "role": "qa_engineer", "depends_on": [0]}]})
    with pytest.raises(ValueError):
        Director(model).plan("test")


def test_director_resolves_exact_titles_for_prior_dependencies():
    model = FakeModel({"tasks": [
        {"title": "Inspect calculator", "description": "Read source", "role": "software_architect",
         "depends_on": []},
        {"title": "Fix addition", "description": "Correct the sum", "role": "python_developer",
         "depends_on": ["Inspect calculator"]},
        {"title": "Verify tests", "description": "Run tests", "role": "qa_engineer",
         "depends_on": ["Fix addition"]},
    ]})
    tasks = Director(model).plan("Review addition design")
    assert tasks[1].dependencies == [tasks[0].id]
    assert tasks[2].dependencies == [tasks[1].id]


@pytest.mark.parametrize("dependency", [True, 3, "missing title", "Repeated title"])
def test_director_rejects_invalid_title_and_boolean_dependencies(dependency):
    model = FakeModel({"tasks": [
        {"title": "Repeated title", "description": "First", "role": "software_architect",
         "depends_on": []},
        {"title": "Repeated title", "description": "Second", "role": "qa_engineer",
         "depends_on": []},
        {"title": "Third", "description": "Third task", "role": "python_developer",
         "depends_on": [dependency]},
    ]})
    with pytest.raises(ValueError):
        Director(model).plan("test")


def test_director_retries_invalid_dependency_then_accepts_corrected_plan():
    model = FakeModel({"tasks": []})
    model.complete = lambda system, prompt: json.dumps(
        {"tasks": [{"title": "Fix", "description": "Fix addition", "role": "python_developer",
                    "depends_on": [0]}]}
    ) if "failed validation" not in prompt else json.dumps(
        {"tasks": [{"title": "Fix", "description": "Fix addition", "role": "python_developer",
                    "depends_on": []}]}
    )
    tasks = Director(model).plan("Fix addition")
    assert len(tasks) == 1 and tasks[0].dependencies == []


def test_director_stops_after_bounded_invalid_plan_retries():
    class InvalidModel:
        def __init__(self):
            self.calls = 0

        def complete(self, system, prompt):
            self.calls += 1
            return json.dumps({"tasks": [{"title": "Self", "description": "bad",
                                           "role": "python_developer", "depends_on": [0]}]})

    model = InvalidModel()
    with pytest.raises(ValueError, match="after three attempts"):
        Director(model).plan("Fix addition")
    assert model.calls == 3
