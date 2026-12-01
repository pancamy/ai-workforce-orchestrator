from workforce.core.employees import EMPLOYEES


def test_all_required_employee_roles_are_registered():
    assert len(EMPLOYEES) == 11
    assert "director" in EMPLOYEES
    assert "security_reviewer" in EMPLOYEES
    assert all(employee.instructions and employee.tools for employee in EMPLOYEES.values())
