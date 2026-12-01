import json

import pytest

from workforce.orchestration.director import Director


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
        Director._parse_tasks(model.response)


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
        Director._parse_tasks(model.response)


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
    director = Director(model)
    tasks = director.plan("Fix addition")
    assert model.calls == 3
    assert len(tasks) == 1
    assert tasks[0].role == "python_developer"
    assert "Fix addition" in tasks[0].description
    assert "Task dependency" not in tasks[0].description
    assert director.last_plan_fallback == "Task dependency must refer only to an earlier planned task"


def test_director_invalid_plan_fallback_keeps_analysis_read_only():
    class InvalidModel:
        def complete(self, system, prompt):
            pytest.fail("Read-only analysis planning must not require model-generated task JSON")

    director = Director(InvalidModel())
    objective = "Cari tahu kenapa model saham tetap tidak aktif"
    tasks = director.plan(objective)

    assert len(tasks) == 1
    assert tasks[0].role == "software_architect"
    assert objective in tasks[0].description
    assert director.last_plan_fallback is None


@pytest.mark.parametrize("objective", [
    "Pelajari StockPrediction dan diskusi dulu saja, jangan lakukan perubahan apapun",
    "Study this repository; do not make any changes",
    "Inspect only and report issues; no edits",
    "Cari tahu kenapa model tidak active tanpa mengubah source",
])
def test_director_detects_analysis_only_and_enforces_architect_role(objective):
    assert Director.is_read_only_objective(objective)
    model = FakeModel({"tasks": [
        {"title": "Fix model", "description": "Edit activation code", "role": "ml_engineer",
         "depends_on": []},
        {"title": "Run tests", "description": "Run tests", "role": "qa_engineer",
         "depends_on": []},
    ]})

    tasks = Director(model).plan(objective, single_task=True)

    assert len(tasks) == 1
    assert tasks[0].role == "software_architect"
    assert "READ-ONLY ANALYSIS" in tasks[0].description
    assert "Do not edit/write files" in tasks[0].description
    assert "Planner notes" not in tasks[0].description


def test_director_keeps_explicit_implementation_request_writable():
    objective = "Investigate and fix the stock model activation issue"
    assert not Director.is_read_only_objective(objective)


def test_director_keeps_long_form_indonesian_scaffold_request_writable():
    objective = (
        "saat ini aku ingin mengembangkan aplikasi menggunakan spring boot tentang "
        "perhitungan kalkulator, nah pertama aku ingin kamu bantu buatkan base project spring-boot ya"
    )

    assert not Director.is_read_only_objective(objective)
    assert Director._implementation_role(objective) == "java_developer"


def test_director_direct_mode_collapses_stock_activation_work_into_one_ml_task():
    model = FakeModel({"tasks": [
        {"title": "Inspect registry", "description": "Trace the promotion guard.",
         "role": "software_architect", "depends_on": []},
        {"title": "Inspect evidence", "description": "Trace fold registration.",
         "role": "data_engineer", "depends_on": [0]},
        {"title": "Implement", "description": "Add valid evidence-bound activation.",
         "role": "ml_engineer", "depends_on": [1]},
        {"title": "Test", "description": "Add promotion tests.",
         "role": "qa_engineer", "depends_on": [2]},
    ]})
    objective = "Implement the valid stock model activation path and add regression tests"

    tasks = Director(model).plan(objective, single_task=True)

    assert len(tasks) == 1
    assert tasks[0].role == "ml_engineer"
    assert tasks[0].dependencies == []
    assert objective in tasks[0].description
    assert "Inspect registry" in tasks[0].description
    assert "Inspect evidence" in tasks[0].description
    assert "Add promotion tests" in tasks[0].description
