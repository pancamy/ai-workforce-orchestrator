import json
from pathlib import Path

import pytest

from workforce.persistence.conversation import (
    ConversationalIntelligence,
    IntentCategory,
    format_conversation_context,
)
from workforce.persistence.database import Database


class RoutingModel:
    def __init__(self, category=IntentCategory.QUESTION_ANSWERING, *, response="Jawaban ringkas."):
        self.category = category
        self.response = response
        self.prompts = []

    def complete(self, system, prompt):
        self.prompts.append((system, prompt))
        if "Classify the user's latest intent" in system:
            return json.dumps({"category": self.category.value, "confidence": 0.99})
        if "Update a compact, factual conversation memory" in system:
            return json.dumps({"summary": "Topik: arsitektur; temuan terverifikasi: parser memvalidasi input."})
        return json.dumps({"response": self.response})


def test_model_classification_uses_history_but_classifies_latest_turn():
    model = RoutingModel(IntentCategory.FOLLOW_UP)
    intelligence = ConversationalIntelligence(model)

    result = intelligence.classify(
        "Jadi kesimpulannya apa setelah kamu mempelajari?",
        "USER: Pelajari arsitektur repository tanpa mengubah kode.\n"
        "ASSISTANT: Parser menerima input tanpa validasi.",
    )

    assert result.category is IntentCategory.FOLLOW_UP
    assert result.source == "model"
    assert "latest user message" in model.prompts[0][1].lower()


@pytest.mark.parametrize(
    ("text", "has_context", "expected"),
    [
        ("Jadi kesimpulannya apa setelah kamu mempelajari?", True, IntentCategory.FOLLOW_UP),
        ("Apa sebenarnya penyebab masalah ini?", False, IntentCategory.DEBUGGING),
        ("Jelaskan arsitektur aplikasi ini.", False, IntentCategory.CODE_INVESTIGATION),
        ("Menurutmu apa yang harus diperbaiki?", False, IntentCategory.CODE_INVESTIGATION),
        ("Apa perbedaan kedua pendekatan tersebut?", True, IntentCategory.QUESTION_ANSWERING),
        ("Lanjutkan analisis sebelumnya.", True, IntentCategory.FOLLOW_UP),
        ("Tolong perbaiki bug pada modul ini.", False, IntentCategory.CODE_IMPLEMENTATION),
        ("Refactor fungsi tersebut.", False, IntentCategory.REFACTORING),
        ("Jalankan seluruh testing.", False, IntentCategory.TESTING),
        ("Add regression tests for this module.", False, IntentCategory.CODE_IMPLEMENTATION),
        ("Implementasikan rekomendasi yang sudah kamu berikan.", True,
         IntentCategory.CODE_IMPLEMENTATION),
        ("Apa yang kita diskusikan kemarin?", True, IntentCategory.FOLLOW_UP),
        ("Lanjutkan dari checkpoint sebelumnya.", True, IntentCategory.FOLLOW_UP),
        ("Apakah kamu masih ingat keputusan arsitektur yang kita buat?", True,
         IntentCategory.FOLLOW_UP),
    ],
)
def test_fallback_intent_categories(text, has_context, expected):
    actual = ConversationalIntelligence._classify_fallback(text, has_context=has_context)
    assert actual is expected


def test_question_intents_do_not_enter_conversational_code_change_category():
    for question in (
        "Apa sebenarnya penyebab masalah ini?",
        "Jelaskan arsitektur aplikasi ini.",
        "Apa perbedaan kedua pendekatan tersebut?",
        "Menurutmu apa yang harus diperbaiki?",
    ):
        category = ConversationalIntelligence._classify_fallback(question, has_context=True)
        assert category not in {IntentCategory.CODE_IMPLEMENTATION, IntentCategory.REFACTORING}


def test_model_implementation_guess_is_overridden_for_advice_question():
    model = RoutingModel(IntentCategory.CODE_IMPLEMENTATION)
    result = ConversationalIntelligence(model).classify(
        "Menurutmu apa yang harus diperbaiki?", "Temuan sebelumnya: parser tidak memvalidasi input."
    )

    assert result.category is IntentCategory.FOLLOW_UP


def test_spring_boot_scaffold_request_overrides_read_only_model_classification():
    model = RoutingModel(IntentCategory.CODE_INVESTIGATION)
    request = (
        "saat ini aku ingin mengembangkan aplikasi menggunakan spring boot tentang "
        "perhitungan kalkulator, nah pertama aku ingin kamu bantu buatkan base project spring-boot ya"
    )

    result = ConversationalIntelligence(model).classify(request)

    assert result.category is IntentCategory.CODE_IMPLEMENTATION


@pytest.mark.parametrize("objective", [
    "Bantu buatkan base project Spring Boot.",
    "Aku ingin mengembangkan aplikasi kalkulator.",
    "Please help me create a base project.",
])
def test_explicit_project_creation_phrases_route_to_implementation(objective):
    assert ConversationalIntelligence._explicit_intent(objective, has_context=False) is (
        IntentCategory.CODE_IMPLEMENTATION
    )


def test_failed_investigation_response_does_not_use_generic_model_answer():
    model = RoutingModel(response="A stock prediction system typically uses LSTM.")
    evidence = (
        "Objective: Study architecture\nTasks: 1; verified completed: 0\n"
        "- Study architecture [failed]: Investigation incomplete: no source files were read."
    )

    response = ConversationalIntelligence(model).respond("Study the repository", "", evidence=evidence)

    assert "Belum ada kesimpulan yang terverifikasi" in response
    assert "LSTM" not in response
    assert not model.prompts


def test_completed_investigation_response_uses_verified_findings_only():
    model = RoutingModel(response="A stock prediction system typically uses LSTM.")
    evidence = (
        "Objective: Study architecture\nTasks: 1; verified completed: 1\n"
        "- Study architecture [completed]: Implementation evidence: README.md documents a local Python CLI.\n"
        "Independent code review: approved.\nSandboxed QA: passed."
    )

    response = ConversationalIntelligence(model).respond(
        "Study the repository", "", evidence=evidence, evidence_only=True,
    )

    assert response == "Temuan dari pemeriksaan repository:\n\nREADME.md documents a local Python CLI."
    assert "LSTM" not in response
    assert not model.prompts


@pytest.mark.parametrize("message", [
    "pelajari arsitecture stockprediction ya",
    "Jelaskan arsitektur aplikasi ini.",
])
def test_explicit_repository_study_overrides_generic_model_explanation(message):
    model = RoutingModel(IntentCategory.EXPLANATION)

    result = ConversationalIntelligence(model).classify(message)

    assert result.category is IntentCategory.CODE_INVESTIGATION


def test_conversation_threads_and_turns_survive_reopen_and_are_project_isolated(tmp_path: Path):
    path = tmp_path / "state.sqlite"
    db = Database(path)
    project_one = db.create_conversation("/repo/one")
    project_two = db.create_conversation("/repo/two")
    general = db.create_conversation(None)
    db.add_conversation_turn(project_one["id"], "user", "Pelajari StockPrediction")
    db.add_conversation_turn(project_one["id"], "assistant", "Parser tidak memvalidasi input.")

    reopened = Database(path)
    assert reopened.get_conversation(project_one["id"], "/repo/one")["id"] == project_one["id"]
    assert reopened.get_conversation(project_one["id"], "/repo/two") is None
    assert reopened.latest_conversation("/repo/two")["id"] == project_two["id"]
    assert reopened.latest_conversation(None)["id"] == general["id"]
    assert [turn["role"] for turn in reopened.conversation_turns(project_one["id"])] == [
        "user", "assistant",
    ]


def test_nullable_project_scope_sql_casts_postgresql_parameters():
    clause = Database._conversation_scope_clause()

    assert clause.count("CAST(? AS TEXT)") == 2


def test_summary_advances_incrementally_without_deleting_original_turns(tmp_path: Path):
    db = Database(tmp_path / "state.sqlite")
    thread = db.create_conversation("/repo")
    for index in range(14):
        db.add_conversation_turn(thread["id"], "user", f"Pertanyaan penting {index}")
    model = RoutingModel()
    intelligence = ConversationalIntelligence(model)

    assert intelligence.maybe_summarize(db, thread["id"], keep_recent=8)
    updated = db.get_conversation(thread["id"], "/repo")
    assert "parser" in updated["summary"].casefold()
    assert updated["summary_through_turn_id"] == 6
    assert len(db.conversation_turns(thread["id"], limit=100)) == 14
    context = format_conversation_context(updated["summary"], db.conversation_turns(thread["id"], limit=8))
    assert "Topik: arsitektur" in context
    assert "Pertanyaan penting 13" in context


def test_conversation_delete_is_project_scoped(tmp_path: Path):
    db = Database(tmp_path / "state.sqlite")
    first = db.create_conversation("/repo/one")
    second = db.create_conversation("/repo/two")

    assert not db.delete_conversation(first["id"], "/repo/two")
    assert db.get_conversation(first["id"], "/repo/one") is not None
    assert db.delete_conversation(first["id"], "/repo/one")
    assert db.get_conversation(second["id"], "/repo/two") is not None


def test_summarization_keeps_recent_turns_out_of_summary_batch(tmp_path: Path):
    db = Database(tmp_path / "state.sqlite")
    thread = db.create_conversation("/repo")
    for index in range(15):
        db.add_conversation_turn(thread["id"], "user", f"Turn {index}")
    model = RoutingModel()
    intelligence = ConversationalIntelligence(model)

    assert intelligence.maybe_summarize(db, thread["id"], keep_recent=8)
    summary_prompt = model.prompts[-1][1]
    assert "Turn 0" in summary_prompt and "Turn 6" in summary_prompt
    assert "Turn 7" not in summary_prompt
