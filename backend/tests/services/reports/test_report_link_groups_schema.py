"""Schema and migration checks for reporting link_group_id columns."""

import ast
from pathlib import Path

from sqlalchemy import String

from app.models.reporting import ExpenseItem, ReportGoal, ReportSchedule


def test_reporting_models_have_nullable_link_group_id_columns():
    for model in (ReportGoal, ExpenseItem, ReportSchedule):
        column = model.__table__.columns["link_group_id"]
        assert isinstance(column.type, String), model.__name__
        assert column.nullable is True, model.__name__
        assert column.default is None, model.__name__


def test_migration_115_adds_link_group_id_to_all_three_tables():
    path = Path(__file__).resolve().parents[3] / "migrations" / "115_report_link_groups.py"
    tree = ast.parse(path.read_text(encoding="utf-8"))
    tables = next(
        ast.literal_eval(node.value)
        for node in tree.body
        if isinstance(node, ast.Assign)
        and any(getattr(t, "id", None) == "TABLES" for t in node.targets)
    )
    assert tables == ["report_goals", "expense_items", "report_schedules"]
    assert any(isinstance(n, ast.FunctionDef) and n.name == "run" for n in tree.body)
