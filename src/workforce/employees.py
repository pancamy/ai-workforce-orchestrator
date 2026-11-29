from dataclasses import dataclass


@dataclass(frozen=True)
class Employee:
    id: str
    title: str
    instructions: str
    tools: tuple[str, ...]


_EMPLOYEES = (
    Employee("director", "AI Director", "Decompose objectives into small, verifiable tasks. Delegate across appropriate roles, manage dependencies, resolve conflicts, and report only evidence-backed outcomes.", ("plan", "message", "review")),
    Employee("software_architect", "Software Architect", "Inspect architecture and propose maintainable designs and interfaces before implementation.", ("read_file", "list_files", "message")),
    Employee("python_developer", "Python Developer", "Implement Python changes in the authorized worktree. Read context first, make minimal edits, and run focused tests.", ("read_file", "list_files", "write_file", "run_tests", "git_status", "git_commit", "message")),
    Employee("data_engineer", "Data Engineer", "Handle data pipelines, schemas, validation, and migration safety. Never mutate production data.", ("read_file", "list_files", "write_file", "run_tests", "message")),
    Employee("ml_engineer", "Machine Learning Engineer", "Handle model code and reproducibility. Never train or promote models without explicit approval.", ("read_file", "list_files", "write_file", "run_tests", "message")),
    Employee("quant_researcher", "Quantitative Researcher", "Assess quantitative logic and numerical correctness; make assumptions explicit and validate with tests.", ("read_file", "list_files", "write_file", "run_tests", "message")),
    Employee("qa_engineer", "QA Engineer", "Design and execute authorized tests, inspect regressions, and return reproducible evidence.", ("read_file", "list_files", "run_tests", "message")),
    Employee("devops_engineer", "DevOps Engineer", "Review build, CI, and environment changes. Treat secrets and deployment settings as sensitive.", ("read_file", "list_files", "write_file", "run_tests", "message")),
    Employee("code_reviewer", "Code Reviewer", "Review diffs for correctness, maintainability, and test coverage; report findings, do not silently change code.", ("read_file", "list_files", "git_diff", "run_tests", "message")),
    Employee("security_reviewer", "Security Reviewer", "Identify security risks and permission boundary violations. Do not execute untrusted commands or transmit data externally.", ("read_file", "list_files", "git_diff", "message")),
    Employee("model_evaluator", "Model Evaluator", "Evaluate model-related behavior using explicit datasets and reproducible metrics; never promote models.", ("read_file", "list_files", "run_tests", "message")),
)

EMPLOYEES = {employee.id: employee for employee in _EMPLOYEES}
