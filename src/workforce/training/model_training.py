from __future__ import annotations

import hashlib
import json
import math
import os
import re
import shutil
import stat
import subprocess
import sys
import uuid
from pathlib import Path
from typing import Any


class ModelTrainingError(RuntimeError):
    pass


class ModelTrainer:
    """Train an MLX candidate; never change the configured Ollama model automatically."""

    def __init__(self, project: Path, base_model: str, target_model: str,
                 iters: int = 120, batch_size: int = 1, num_layers: int = 4):
        self.project = project.expanduser().resolve(strict=True)
        self.base_model = base_model
        self.target_model = target_model
        self.iters = iters
        self.batch_size = batch_size
        self.num_layers = num_layers
        self.root = self.project / ".workforce" / "training"
        if not base_model.strip() or any(value < 1 for value in (iters, batch_size, num_layers)):
            raise ModelTrainingError("Base model and positive training parameters are required")

    def _prepare(self) -> None:
        for directory in (self.project / ".workforce", self.root):
            directory.mkdir(mode=0o700, exist_ok=True)
            info = directory.lstat()
            if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid()
                    or stat.S_IMODE(info.st_mode) != 0o700):
                raise ModelTrainingError(f"Directory must be private and user-owned (0700): {directory}")

    @staticmethod
    def _executable(name: str) -> str:
        found = shutil.which(name)
        local = Path(sys.executable).parent / name
        executable = Path(found) if found else local
        if not executable.is_file() or not os.access(executable, os.X_OK):
            raise ModelTrainingError(f"Executable not available: {name}")
        return str(executable.resolve())

    @staticmethod
    def _run(args: list[str], timeout: int, cwd: Path | None = None) -> str:
        try:
            result = subprocess.run(args, capture_output=True, timeout=timeout, check=False, cwd=cwd)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise ModelTrainingError(f"Could not run {Path(args[0]).name}: {exc}") from exc
        if result.returncode:
            detail = (result.stderr or result.stdout).decode("utf-8", "replace")[-4000:]
            raise ModelTrainingError(f"{Path(args[0]).name} failed ({result.returncode}): {detail}")
        return result.stdout.decode("utf-8", "replace")

    def _record_path(self, candidate_id: str) -> Path:
        try:
            if str(uuid.UUID(candidate_id)) != candidate_id:
                raise ValueError
        except (ValueError, TypeError, AttributeError) as exc:
            raise ModelTrainingError("Invalid candidate ID") from exc
        return self.root / f"candidate-{candidate_id}.json"

    def _save(self, record: dict[str, Any]) -> None:
        path = self._record_path(record["candidate_id"])
        temporary = self.root / f".{uuid.uuid4()}.tmp"
        descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
                json.dump(record, stream, ensure_ascii=False, indent=2)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)

    def get(self, candidate_id: str) -> dict[str, Any]:
        self._prepare()
        try:
            record = json.loads(self._record_path(candidate_id).read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise ModelTrainingError(f"Candidate not found or invalid: {candidate_id}") from exc
        if not isinstance(record, dict) or record.get("candidate_id") != candidate_id:
            raise ModelTrainingError("Invalid candidate record")
        return record

    def status(self) -> list[dict[str, Any]]:
        self._prepare()
        candidates = []
        for path in self.root.glob("candidate-*.json"):
            try:
                candidates.append((path.stat().st_mtime, self.get(path.stem.removeprefix("candidate-"))))
            except (OSError, ModelTrainingError):
                continue
        return [record for _, record in sorted(candidates, key=lambda item: item[0], reverse=True)]

    @staticmethod
    def _dataset_bytes(path: Path) -> bytes:
        try:
            content = path.read_bytes()
            lines = content.decode("utf-8").splitlines()
            if not lines:
                raise ValueError("empty dataset")
            for line in lines:
                record = json.loads(line)
                messages = record.get("messages") if isinstance(record, dict) else None
                if (not isinstance(messages, list) or len(messages) < 2
                        or any(not isinstance(message, dict)
                               or message.get("role") not in {"system", "user", "assistant"}
                               or not isinstance(message.get("content"), str)
                               or not message["content"].strip() for message in messages)
                        or messages[-1]["role"] != "assistant"):
                    raise ValueError("expected non-empty chat messages ending with assistant")
        except (OSError, UnicodeError, json.JSONDecodeError, ValueError) as exc:
            raise ModelTrainingError(f"Invalid dataset {path}: {exc}") from exc
        return content

    def train(self, dataset_dir: Path, candidate_name: str | None = None) -> dict[str, Any]:
        self._prepare()
        data = {name: self._dataset_bytes(dataset_dir / f"{name}.jsonl")
                for name in ("train", "valid")}
        has_test = (dataset_dir / "test.jsonl").exists()
        data["test"] = self._dataset_bytes(dataset_dir / "test.jsonl") if has_test else data["valid"]
        if any(len(data[split].splitlines()) < self.batch_size for split in ("train", "valid")):
            raise ModelTrainingError("Train and validation examples must each be at least the batch size")
        lora, fuse = self._executable("mlx_lm.lora"), self._executable("mlx_lm.fuse")
        candidate_id = str(uuid.uuid4())
        name = candidate_name or f"{self.target_model}-{candidate_id[:8]}"
        if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]*(?::[a-zA-Z0-9][a-zA-Z0-9._-]*)?", name):
            raise ModelTrainingError("Invalid Ollama candidate name")
        candidate_dir = self.root / f"candidate-{candidate_id}"
        candidate_dir.mkdir(mode=0o700)
        snapshot = candidate_dir / "dataset"
        snapshot.mkdir(mode=0o700)
        for split, content in data.items():
            path = snapshot / f"{split}.jsonl"
            path.write_bytes(content)
            path.chmod(0o600)
        adapter_dir, fused_dir = candidate_dir / "adapters", candidate_dir / "fused"
        self._run([lora, "--model", self.base_model, "--train", "--data", str(snapshot),
                   "--adapter-path", str(adapter_dir), "--iters", str(self.iters),
                   "--batch-size", str(self.batch_size), "--num-layers", str(self.num_layers)], 3600)
        self._run([fuse, "--model", self.base_model, "--adapter-path", str(adapter_dir),
                   "--save-path", str(fused_dir), "--dequantize"], 3600)
        modelfile = candidate_dir / "Modelfile"
        modelfile.write_text("FROM ./fused\nPARAMETER temperature 0.1\nPARAMETER num_ctx 4096\n", encoding="utf-8")
        modelfile.chmod(0o600)
        record = {
            "candidate_id": candidate_id, "candidate_name": name, "base_model": self.base_model,
            "status": "trained", "adapter_dir": str(adapter_dir), "fused_dir": str(fused_dir),
            "modelfile": str(modelfile), "dataset_dir": str(snapshot),
            "dataset_sha256": {name: hashlib.sha256(content).hexdigest() for name, content in data.items()},
            "evaluation_split": "test" if has_test else "validation_reused_as_test",
            "iters": self.iters, "batch_size": self.batch_size, "num_layers": self.num_layers,
            "evaluated": False, "promoted": False,
        }
        self._save(record)
        return record

    def _verify_dataset(self, record: dict[str, Any]) -> Path:
        dataset = self.root / f"candidate-{record['candidate_id']}" / "dataset"
        for split in ("train", "valid", "test"):
            content = self._dataset_bytes(dataset / f"{split}.jsonl")
            if hashlib.sha256(content).hexdigest() != record.get("dataset_sha256", {}).get(split):
                raise ModelTrainingError(f"Candidate dataset changed: {split}.jsonl")
        return dataset

    @staticmethod
    def _loss(output: str) -> float:
        match = re.search(r"\btest loss\s*[:=]?\s*([+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?)", output, re.IGNORECASE)
        loss = float(match.group(1)) if match else math.nan
        if not math.isfinite(loss) or loss < 0:
            raise ModelTrainingError("MLX-LM did not report a finite test loss")
        return loss

    def evaluate(self, candidate: dict[str, Any], max_loss_increase: float = 0.0) -> dict[str, Any]:
        if not math.isfinite(max_loss_increase) or max_loss_increase < 0:
            raise ModelTrainingError("Maximum loss increase must be finite and non-negative")
        record = self.get(candidate.get("candidate_id", ""))
        record.update(evaluated=False, evaluation_passed=False)
        self._save(record)
        dataset = self._verify_dataset(record)
        lora = self._executable("mlx_lm.lora")
        common = [lora, "--model", record["base_model"], "--data", str(dataset),
                  "--test", "--test-batches", "-1", "--batch-size", "1"]
        baseline = self._loss(self._run([*common, "--adapter-path", ""], 1800))
        adapter = self.root / f"candidate-{record['candidate_id']}" / "adapters"
        loss = self._loss(self._run([*common, "--adapter-path", str(adapter)], 1800))
        record.update(evaluated=True, baseline_loss=baseline, candidate_loss=loss,
                      max_loss_increase=max_loss_increase,
                      evaluation_passed=loss <= baseline + max_loss_increase)
        self._save(record)
        return record

    def promote(self, candidate: dict[str, Any]) -> dict[str, Any]:
        record = self.get(candidate.get("candidate_id", ""))
        if not record.get("evaluated") or not record.get("evaluation_passed"):
            raise ModelTrainingError("Candidate must be evaluated and pass before promotion")
        self._verify_dataset(record)
        candidate_dir = self.root / f"candidate-{record['candidate_id']}"
        modelfile = candidate_dir / "Modelfile"
        if not modelfile.is_file() or not (candidate_dir / "fused").is_dir():
            raise ModelTrainingError("Candidate Modelfile or fused model is missing")
        ollama = self._executable("ollama")
        self._run([ollama, "create", record["candidate_name"], "-f", str(modelfile)], 1800, cwd=candidate_dir)
        record.update(promoted=True, ollama_name=record["candidate_name"])
        self._save(record)
        return record