"""T-v3-drift-asymmetric schema: nullable over/under columns on accounts (NULL = legacy threshold)."""

from pathlib import Path

from sqlalchemy import Float

from app.models.trading import Account


def test_account_model_has_nullable_over_and_under_columns():
    for name in ("rebalance_drift_over_pct", "rebalance_drift_under_pct"):
        column = Account.__table__.columns[name]
        assert isinstance(column.type, Float), name
        assert column.nullable is True, name
        assert column.default is None, name  # NULL means: use rebalance_drift_threshold_pct


def test_migration_114_adds_both_columns_idempotently():
    # Read the file's AST rather than importing it: the name `migrations` is shadowed by tests/migrations.
    import ast

    path = Path(__file__).resolve().parents[3] / "migrations" / "114_drift_over_under.py"
    tree = ast.parse(path.read_text(encoding="utf-8"))
    columns = next(
        ast.literal_eval(node.value) for node in tree.body
        if isinstance(node, ast.Assign) and any(getattr(t, "id", None) == "COLUMNS" for t in node.targets)
    )
    assert columns == [
        "rebalance_drift_over_pct FLOAT NULL",
        "rebalance_drift_under_pct FLOAT NULL",
    ]
    assert any(isinstance(n, ast.FunctionDef) and n.name == "run" for n in tree.body)
