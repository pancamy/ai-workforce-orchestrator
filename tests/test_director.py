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
