import json
import subprocess
from pathlib import Path

import pytest

from workforce.training.model_training import ModelTrainer, ModelTrainingError


@pytest.fixture
def setup_training(tmp_path, monkeypatch):
    project = tmp_path / "project with spaces"
    project.mkdir()
    dataset = tmp_path / "data"
    dataset.mkdir()
    line = json.dumps({"messages": [{"role": "user", "content": "question"},
                                    {"role": "assistant", "content": "answer"}]}) + "\n"
    for split in ("train", "valid"):
        (dataset / f"{split}.jsonl").write_text(line, encoding="utf-8")
    calls = []
    losses = [2.0, 1.5]
    monkeypatch.setattr(ModelTrainer, "_executable", staticmethod(lambda name: f"/bin/{name}"))

    def run(args, timeout, cwd=None):
        calls.append((args, timeout, cwd))
        if "--train" in args:
            Path(args[args.index("--adapter-path") + 1]).mkdir()
        elif args[0].endswith("mlx_lm.fuse"):
            Path(args[args.index("--save-path") + 1]).mkdir()
        elif "--test" in args:
            return f"Test loss {losses.pop(0):.3f}, Test ppl 3.000."
        return ""

    monkeypatch.setattr(ModelTrainer, "_run", staticmethod(run))
    return ModelTrainer(project, "mlx-community/model", "workforce"), dataset, calls, losses


def test_training_evaluation_and_explicit_promotion(setup_training):
    trainer, dataset, calls, _ = setup_training
    candidate = trainer.train(dataset)
    snapshot = Path(candidate["dataset_dir"])
    assert candidate["evaluation_split"] == "validation_reused_as_test"
    assert (snapshot / "test.jsonl").read_bytes() == (dataset / "valid.jsonl").read_bytes()
    assert (snapshot / "train.jsonl").stat().st_mode & 0o777 == 0o600
    assert Path(candidate["modelfile"]).read_text().startswith("FROM ./fused\n")
    (dataset / "valid.jsonl").write_text("changed", encoding="utf-8")
    result = trainer.evaluate(candidate)
    assert result["baseline_loss"] == 2.0 and result["candidate_loss"] == 1.5
    assert result["evaluation_passed"]
    assert calls[2][0][-1] == ""
    assert calls[2][0][calls[2][0].index("--test-batches") + 1] == "-1"
    promoted = trainer.promote(result)
    assert promoted["promoted"] and promoted["ollama_name"] == candidate["candidate_name"]
    assert trainer.get(candidate["candidate_id"])["promoted"]
    assert calls[-1][0][1] == "create"
    assert calls[-1][2] == Path(candidate["modelfile"]).parent


def test_independent_test_dataset_and_failed_gate(setup_training):
    trainer, dataset, _, losses = setup_training
    (dataset / "test.jsonl").write_bytes((dataset / "valid.jsonl").read_bytes())
    candidate = trainer.train(dataset)
    losses[:] = [1.0, 2.0]
    result = trainer.evaluate(candidate)
    assert result["evaluation_split"] == "test"
    assert not result["evaluation_passed"]
    with pytest.raises(ModelTrainingError, match="pass before promotion"):
        trainer.promote(result)


def test_dataset_mutation_and_failed_reevaluation_invalidate_gate(setup_training):
    trainer, dataset, _, _ = setup_training
    candidate = trainer.train(dataset)
    candidate = trainer.evaluate(candidate)
    (Path(candidate["dataset_dir"]) / "test.jsonl").write_text(
        (dataset / "train.jsonl").read_text().replace("answer", "different"), encoding="utf-8")
    with pytest.raises(ModelTrainingError, match="dataset changed"):
        trainer.evaluate(candidate)
    assert not trainer.get(candidate["candidate_id"])["evaluation_passed"]
    with pytest.raises(ModelTrainingError, match="pass before promotion"):
        trainer.promote(candidate)


@pytest.mark.parametrize("output", ["Test loss nan", "Test loss inf", "nothing", "Test loss -1"])
def test_invalid_loss_fails_closed(output):
    with pytest.raises(ModelTrainingError, match="finite test loss"):
        ModelTrainer._loss(output)


def test_invalid_dataset_and_candidate_id_rejected(setup_training):
    trainer, dataset, _, _ = setup_training
    (dataset / "valid.jsonl").write_text('{"messages": []}\n', encoding="utf-8")
    with pytest.raises(ModelTrainingError, match="Invalid dataset"):
        trainer.train(dataset)
    with pytest.raises(ModelTrainingError, match="Invalid candidate ID"):
        trainer.get("../../outside")


def test_subprocess_failure_is_reported(monkeypatch):
    def fail(*args, **kwargs):
        raise subprocess.TimeoutExpired("trainer", 1)
    monkeypatch.setattr(subprocess, "run", fail)
    with pytest.raises(ModelTrainingError, match="Could not run"):
        ModelTrainer._run(["/bin/trainer"], 1)