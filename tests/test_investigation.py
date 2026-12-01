import json

from workforce.investigation import RepositoryInvestigator
from workforce.schemas import Task, ToolResult

FILES = {
    "README.md": "A local finance research CLI for historical market data and simulated backtesting.",
    "pyproject.toml": "[project]\nname = 'market-engine'\ndependencies = ['SQLAlchemy', 'pandas']\n",
    "main.py": "from market.app import run\n\nif __name__ == '__main__':\n    run()\n",
    "src/app.py": "from data import load_prices\nfrom models import forecast\n\ndef run():\n    prices = load_prices()\n    return forecast(prices)\n",
    "src/data.py": "def load_prices():\n    return read_ohlc_from_database()\n",
    "src/models.py": "def forecast(prices):\n    return prices.close.rolling(20).mean()\n",
    "tests/test_app.py": "def test_run(): pass\n",
}


class FakeTools:
    def __init__(self):
        self.direct_executor = object()
        self.calls = []

    def dispatch(self, name, arguments):
        self.calls.append((name, dict(arguments)))
        if name == "list_files" and arguments["path"] == ".":
            return ToolResult(ok=True, output="README.md\npyproject.toml\nmain.py\nsrc\ndata")
        if name == "search_code" and not arguments.get("query"):
            return ToolResult(ok=True, output=(
                "No literal query was provided. Exact files under the requested directory:\n"
                "src/app.py\nsrc/data.py\nsrc/models.py\ntests/test_app.py"
            ))
        if name == "search_code":
            return ToolResult(ok=True, output="src/data.py:1:def load_prices():")
        if name == "read_file":
            content = FILES.get(arguments["path"])
            if content is None:
                return ToolResult(ok=False, output="missing")
            return ToolResult(ok=True, output=content)
        return ToolResult(ok=False, output="unsupported")


class InvestigationModel:
    def __init__(self, synthesis_responses=None, planned_files=None):
        self.calls = []
        self.synthesis_responses = iter(synthesis_responses or [])
        self.planned_files = planned_files or ["README.md", "pyproject.toml", "main.py", "src/app.py",
                                               "src/data.py", "src/models.py"]

    def complete(self, system, prompt):
        self.calls.append((system, prompt))
        if "repository investigation planner" in system:
            return json.dumps({
                "files": self.planned_files,
                "search_terms": ["load_prices"],
                "questions": ["How do prices reach forecasts?", "Which persistence and model layers are used?"],
            })
        try:
            return json.dumps({"response": next(self.synthesis_responses)})
        except StopIteration:
            return json.dumps({"response": self.good_response()})

    @staticmethod
    def good_response():
        return (
            "## Kesimpulan\nRepository ini adalah CLI riset lokal untuk data pasar historis, bukan sistem "
            "eksekusi order. README.md menjelaskan backtesting simulasi; pyproject.toml menunjukkan SQLAlchemy "
            "dan pandas sebagai dependensi.\n\n## Alur yang teramati\nmain.py memanggil run() dari market.app. "
            "Di src/app.py, run() memanggil load_prices() lalu forecast(prices); src/data.py mengambil OHLC "
            "dari database, sedangkan src/models.py menghitung rolling mean 20 periode.\n\n## Risiko dan tindak lanjut\n"
            "Bukti ini menunjukkan jalur entrypoint dan prediksi sederhana, tetapi belum membuktikan seluruh "
            "strategi validasi, evaluasi, atau batasan risiko. Baca modul database dan backtesting sebelum "
            "mengubah pipeline atau mengandalkan hasil prediksi."
        )


def test_investigator_collects_multiple_layers_and_returns_cited_analysis():
    tools = FakeTools()
    model = InvestigationModel()
    investigator = RepositoryInvestigator(model, tools)

    result = investigator.execute(Task(
        title="Study architecture", description="Pelajari arsitektur proyek ini secara mendalam.",
    ), context="Previous discussion: user asked for a read-only architecture review.")

    assert result.status == "completed"
    assert "main.py" in result.summary and "src/app.py" in result.summary
    assert "src/data.py" in result.summary and "src/models.py" in result.summary
    assert "OHLC" in result.summary
    read_paths = [args["path"] for name, args in tools.calls if name == "read_file"]
    assert {"README.md", "pyproject.toml", "main.py", "src/app.py", "src/data.py"}.issubset(read_paths)
    assert any(name == "search_code" and args.get("query") == "load_prices"
               for name, args in tools.calls)
    assert len(result.actions) <= 20
    synthesis_prompt = next(prompt for system, prompt in model.calls
                            if "senior technical investigator" in system)
    plan_prompt = next(prompt for system, prompt in model.calls
                       if "repository investigation planner" in system)
    assert "observed in-repository dependencies" in synthesis_prompt
    assert "run calls observed names" in synthesis_prompt
    assert "declared project name=market-engine" in synthesis_prompt
    assert "natural Indonesian" in next(system for system, _ in model.calls
                                         if "senior technical investigator" in system)
    assert "README.md" in plan_prompt
    assert "src/models.py" in plan_prompt


def test_inventory_traverses_multiple_packages_and_architecture_layers():
    tree = {
        ".": ["README.md", "src"],
        "src": ["src/market_prediction", "src/trading_engine"],
        "src/market_prediction": [
            "src/market_prediction/cli.py", "src/market_prediction/data",
            "src/market_prediction/prediction", "src/market_prediction/risk",
            "src/market_prediction/backtesting", "src/market_prediction/database",
        ],
        "src/market_prediction/data": ["src/market_prediction/data/loader.py"],
        "src/market_prediction/prediction": ["src/market_prediction/prediction/engine.py"],
        "src/market_prediction/risk": ["src/market_prediction/risk/limits.py"],
        "src/market_prediction/backtesting": ["src/market_prediction/backtesting/runner.py"],
        "src/market_prediction/database": ["src/market_prediction/database/models.py"],
        "src/trading_engine": ["src/trading_engine/forex", "src/trading_engine/stock"],
        "src/trading_engine/forex": ["src/trading_engine/forex/providers"],
        "src/trading_engine/forex/providers": ["src/trading_engine/forex/providers/vendor.py"],
        "src/trading_engine/stock": ["src/trading_engine/stock/providers"],
        "src/trading_engine/stock/providers": ["src/trading_engine/stock/providers/idx.py"],
    }

    class HierarchicalTools:
        direct_executor = None

        def __init__(self):
            self.listed = []

        def dispatch(self, name, arguments):
            assert name == "list_files"
            directory = arguments["path"]
            self.listed.append(directory)
            if directory == ".":
                return ToolResult(ok=True, output="README.md\nsrc")
            return ToolResult(ok=True, output="\n".join(tree.get(directory, [])))

    tools = HierarchicalTools()
    inventory, roots = RepositoryInvestigator(InvestigationModel(), tools)._inventory([])

    assert roots == ["src"]
    for path in (
        "src/market_prediction/data/loader.py",
        "src/market_prediction/prediction/engine.py",
        "src/market_prediction/risk/limits.py",
        "src/market_prediction/backtesting/runner.py",
        "src/trading_engine/forex/providers/vendor.py",
        "src/trading_engine/stock/providers/idx.py",
    ):
        assert path in inventory


def test_investigator_rejects_plan_paths_outside_observed_safe_inventory():
    tools = FakeTools()
    model = InvestigationModel(planned_files=["../../outside.py", "data/private.yaml", "src/app.py"])

    result = RepositoryInvestigator(model, tools).execute(
        Task(title="Inspect source", description="Explain the project architecture")
    )

    read_paths = [args["path"] for name, args in tools.calls if name == "read_file"]
    assert result.status == "completed"
    assert "../../outside.py" not in read_paths
    assert "data/private.yaml" not in read_paths
    assert all(path in FILES for path in read_paths)


def test_investigator_retries_ungrounded_synthesis_then_returns_cited_partial_map():
    generic = "A typical finance app has data, models, and a user interface." * 3
    model = InvestigationModel(synthesis_responses=[generic, generic])
    result = RepositoryInvestigator(model, FakeTools()).execute(
        Task(title="Investigate architecture", description="Pelajari arsitektur proyek ini")
    )

    assert result.status == "completed"
    assert "Dari file yang benar-benar saya baca" in result.summary
    assert "src/app.py" in result.summary
    assert "src/data.py" in result.summary
    assert "aplikasi serta tes tidak dijalankan" in result.summary
    assert sum("senior technical investigator" in system for system, _ in model.calls) == 2


def test_synthesis_rejects_repository_paths_that_were_not_inspected():
    response = (
        "## Arsitektur\n" + "Penjelasan faktual berdasarkan source yang diperiksa. " * 20
        + " Entry point tampak di main.py dan CLI berada di src/market_prediction/cli.py. "
        + "Provider eksternal berada di src/trading_engine/forex/providers/mt5.py."
    )

    assert not RepositoryInvestigator._response_is_grounded(
        response, ["main.py", "src/market_prediction/cli.py", "src/market_prediction/config.py"],
    )


def test_synthesis_rejects_repeated_report_headings():
    response = (
        "1. **Identifikasi modul**\n" + "Specific architecture evidence. " * 20
        + " main.py and src/market_prediction/cli.py show the entrypoint.\n"
        + "2. **Identifikasi modul**\n" + "More source evidence. " * 10
    )

    assert not RepositoryInvestigator._response_is_grounded(
        response, ["main.py", "src/market_prediction/cli.py"],
    )


def test_synthesis_requires_the_users_language():
    english = "The architecture is described in README.md and main.py. " * 20
    indonesian = "Arsitektur teramati berdasarkan README.md dan main.py. " * 20

    assert not RepositoryInvestigator._response_matches_language(
        "Pelajari arsitektur StockPrediction", english,
    )
    assert RepositoryInvestigator._response_matches_language(
        "Pelajari arsitektur StockPrediction", indonesian,
    )


def test_investigator_bounds_large_python_file_and_keeps_symbol_index():
    large = ("from package import thing\n" + ("x = 1\n" * 1000)
             + "\ndef build_pipeline(data):\n    prices = load_prices(data)\n    return prices\n")

    rendered = RepositoryInvestigator._render_file("src/pipeline.py", large)

    assert len(rendered) <= 2_500
    assert "build_pipeline" in rendered
    assert "return prices" in rendered


def test_large_python_sample_retains_function_body_statements():
    large = "x = 1\n" * 1000 + "\ndef load_prices():\n    return read_ohlc_from_database()\n"

    rendered = RepositoryInvestigator._render_file("src/data.py", large)

    assert "def load_prices():" in rendered
    assert "return read_ohlc_from_database()" in rendered


def test_source_code_ranks_ahead_of_subsystem_readmes():
    assert RepositoryInvestigator._priority("src/core/engine.py") < RepositoryInvestigator._priority(
        "src/trading_engine/forex/analysis/README.md",
    )


def test_implementation_modules_rank_ahead_of_package_initializers():
    for module in (
        "data/loader.py", "prediction/engine.py", "risk/limits.py",
        "backtesting/runner.py", "stock/providers/idx.py", "forex/providers/mt5.py",
    ):
        implementation = f"src/market_prediction/{module}"
        initializer = f"src/market_prediction/{module.rsplit('/', 1)[0]}/__init__.py"
        assert RepositoryInvestigator._priority(implementation) < RepositoryInvestigator._priority(initializer)


def test_source_package_data_is_allowed_but_dataset_root_is_excluded():
    assert RepositoryInvestigator._safe_source_path("src/market_prediction/data/loader.py")
    assert not RepositoryInvestigator._safe_source_path("data/private_dataset.py")


def test_schema_filenames_are_not_misclassified_as_data_or_forex_layers():
    assert RepositoryInvestigator._evidence_category("src/trading_engine/forex/data/schemas.py") == "schemas"
    assert RepositoryInvestigator._evidence_category("src/trading_engine/forex/ml/schemas.py") == "schemas"
    assert RepositoryInvestigator._evidence_category("src/trading_engine/forex/data/loader.py") == "data"


def test_planner_supplements_schema_picks_with_distinct_architecture_layers():
    inventory = [
        "main.py", "README.md", "pyproject.toml", "src/market_prediction/cli.py",
        "src/trading_engine/core/schemas.py", "src/trading_engine/forex/data/schemas.py",
        "src/trading_engine/forex/ml/schemas.py", "src/market_prediction/database/models.py",
        "src/market_prediction/data/loader.py", "src/market_prediction/prediction/engine.py",
        "src/market_prediction/risk/planner.py", "src/market_prediction/backtesting/runner.py",
    ]
    model = InvestigationModel(planned_files=[
        "src/trading_engine/core/schemas.py", "src/trading_engine/forex/data/schemas.py",
        "src/trading_engine/forex/ml/schemas.py", "src/market_prediction/database/models.py",
    ])

    selected, _, _ = RepositoryInvestigator(model, FakeTools())._plan(
        "Study architecture", "", inventory, ["src"],
    )

    assert len([path for path in selected if RepositoryInvestigator._evidence_category(path) == "schemas"]) == 1
    assert any("prediction/" in path for path in selected)
    assert any("risk/" in path for path in selected)
    assert any("backtesting/" in path for path in selected)


def test_static_analysis_extracts_import_edges_declarations_and_calls():
    facts = RepositoryInvestigator._static_python_analysis([
        ("src/data.py", "def load_prices():\n    return []\n"),
        ("src/app.py", (
            "from data import load_prices\n\n"
            "def run():\n    prices = load_prices()\n    return prices\n"
        )),
    ])

    assert "src/app.py: observed in-repository dependencies: data -> src/data.py" in facts
    assert "src/app.py: function run" in facts
    assert "run calls observed names: load_prices" in facts


def test_static_analysis_resolves_relative_package_imports():
    facts = RepositoryInvestigator._static_python_analysis([
        ("src/engine/database/__init__.py", "from .connection import Database\n"),
        ("src/engine/database/connection.py", "class Database:\n    pass\n"),
    ])

    assert ("src/engine/database/__init__.py: observed in-repository dependencies: "
            "engine.database.connection -> src/engine/database/connection.py") in facts


def test_static_call_analysis_filters_schema_and_orm_helpers():
    facts = RepositoryInvestigator._static_python_analysis([
        ("src/database/models.py", (
            "from sqlalchemy import String\n"
            "class Registry:\n"
            "    name = mapped_column(String)\n"
        )),
    ])

    assert "calls observed names" not in facts


def test_evidence_fallback_names_inspected_architecture_layers():
    files = [
        ("main.py", "def main():\n    pass\n"),
        ("src/engine/data/loader.py", "def load():\n    pass\n"),
        ("src/engine/prediction/model.py", "def predict():\n    pass\n"),
        ("src/engine/database/store.py", "def save():\n    pass\n"),
        ("src/engine/risk/limits.py", "def check():\n    pass\n"),
        ("src/engine/backtesting/run.py", "def run():\n    pass\n"),
    ]
    summary = RepositoryInvestigator._evidence_fallback(
        "Pelajari arsitektur", files, RepositoryInvestigator._static_python_analysis(files),
    )

    for path in ("src/engine/data/loader.py", "src/engine/prediction/model.py",
                 "src/engine/database/store.py", "src/engine/risk/limits.py",
                 "src/engine/backtesting/run.py"):
        assert path in summary


def test_evidence_fallback_reports_declared_runtime_and_dependencies():
    raw_files = [
        ("pyproject.toml", ("[project]\nname='engine'\nrequires-python='>=3.12'\n"
                            "dependencies=['pandas>=2', 'SQLAlchemy>=2']\n")),
        ("README.md", "A local historical market research CLI."),
        ("main.py", "def main():\n    run_cli()\n"),
        ("src/engine/data.py", "def load_bars():\n    return []\n"),
    ]
    summary = RepositoryInvestigator._evidence_fallback(
        "Pelajari arsitektur proyek", raw_files,
        RepositoryInvestigator._static_python_analysis(raw_files),
    )

    assert "Python requirement=>=3.12" in summary
    assert "pandas, SQLAlchemy" in summary
    assert "historical market research CLI" in summary
    assert "data/ingestion" in summary
    assert "risk" in summary


def test_pytest_collect_only_parser_returns_bounded_exact_node_ids():
    output = """
tests/test_cli.py::test_main
tests/test_cli.py::TestRouting::test_question
collecting ...
2 tests collected
"""

    assert RepositoryInvestigator.parse_pytest_collect_only(output, limit=1) == [
        "tests/test_cli.py::test_main",
    ]
