//! Linked-goal response metadata, mirroring Python's report_link_service.

use std::collections::{BTreeSet, HashMap};

use chrono::NaiveDate;
use sqlx::PgPool;

use super::{ExpenseRow, GOAL_COLUMNS, GoalRow, ReportLinkMetadata, group_key, items_for_goals};
use crate::error::ApiError;
use crate::pyfmt::no_neg_zero;

// GOAL_SYNC_FIELDS in report_link_service.py. Expense target_value is derived.
fn compare_goal_fields(a: &GoalRow, b: &GoalRow) -> bool {
    a.name == b.name
        && a.target_type == b.target_type
        && a.target_currency == b.target_currency
        && (a.target_type == "expenses" || a.target_value == b.target_value)
        && a.target_balance_value == b.target_balance_value
        && a.target_profit_value == b.target_profit_value
        && a.income_period == b.income_period
        && a.lookback_days == b.lookback_days
        && a.time_horizon_months == b.time_horizon_months
        && a.start_date == b.start_date
        && a.target_date == b.target_date
        && a.is_active == b.is_active
        && a.expense_period == b.expense_period
        && a.tax_withholding_pct == b.tax_withholding_pct
        && a.expense_sort_mode == b.expense_sort_mode
        && a.chart_horizon == b.chart_horizon
        && a.show_minimap == b.show_minimap
        && a.minimap_threshold_days == b.minimap_threshold_days
}

#[derive(Debug, PartialEq)]
enum ItemSyncValue<'a> {
    Text(Option<&'a str>),
    Float(Option<f64>),
    Int(Option<i32>),
    Bool(Option<bool>),
    Date(Option<NaiveDate>),
}

// ITEM_SYNC_FIELDS in report_link_service.py. Saved balances are per-account.
fn item_config_key(item: &ExpenseRow) -> [ItemSyncValue<'_>; 20] {
    use ItemSyncValue::{Bool, Date, Float, Int, Text};
    [
        Text(Some(&item.category)),
        Text(Some(&item.name)),
        Float(Some(no_neg_zero(item.amount))),
        Text(Some(&item.frequency)),
        Int(item.frequency_n),
        Text(item.frequency_anchor.as_deref()),
        Int(item.due_day),
        Int(item.due_month),
        Text(item.login_url.as_deref()),
        Text(item.amount_mode.as_deref()),
        Float(item.percent_of_income.map(no_neg_zero)),
        Text(item.percent_basis.as_deref()),
        Bool(item.is_active),
        Int(item.sort_order),
        Text(Some(&item.item_type)),
        Float(item.savings_target_amount.map(no_neg_zero)),
        Date(item.savings_target_date),
        Bool(Some(item.savings_is_recurring)),
        Int(item.savings_recurrence_months),
        Float(item.assumed_growth_rate_pct.map(no_neg_zero)),
    ]
}

fn compare_goal_items(a: &[ExpenseRow], b: &[ExpenseRow]) -> bool {
    fn split_items(
        items: &[ExpenseRow],
    ) -> (
        HashMap<&str, [ItemSyncValue<'_>; 20]>,
        Vec<[ItemSyncValue<'_>; 20]>,
    ) {
        let mut grouped = HashMap::new();
        let mut local = Vec::new();
        for item in items {
            let key = item_config_key(item);
            match group_key(item.link_group_id.as_deref()) {
                Some(group) => {
                    grouped.insert(group, key);
                }
                None => local.push(key),
            }
        }
        // Only the ordering uses the debug form. Equality uses typed values.
        local.sort_by_cached_key(|key| format!("{key:?}"));
        (grouped, local)
    }
    split_items(a) == split_items(b)
}

/// Siblings can be on separate accounts belonging to the same goal owner.
/// Resolve them in two batched queries, reusing any expense items loaded for list responses.
pub(super) async fn load_goal_links(
    db: &PgPool,
    owner_id: i32,
    goals: &[GoalRow],
    loaded_items: &HashMap<i32, Vec<ExpenseRow>>,
) -> Result<HashMap<i32, ReportLinkMetadata>, ApiError> {
    let groups: Vec<&str> = goals
        .iter()
        .filter_map(|goal| group_key(goal.link_group_id.as_deref()))
        .collect::<BTreeSet<_>>()
        .into_iter()
        .collect();
    if groups.is_empty() {
        return Ok(HashMap::new());
    }
    let siblings: Vec<GoalRow> = sqlx::query_as(&format!(
        "SELECT {GOAL_COLUMNS} FROM reporting.report_goals \
         WHERE user_id = $1 AND link_group_id = ANY($2)"
    ))
    .bind(owner_id)
    .bind(&groups)
    .fetch_all(db)
    .await?;
    let missing: Vec<i32> = siblings
        .iter()
        .map(|goal| goal.id)
        .filter(|id| !loaded_items.contains_key(id))
        .collect();
    let missing_items = items_for_goals(db, &missing).await?;
    let items = |id| {
        loaded_items
            .get(&id)
            .or_else(|| missing_items.get(&id))
            .map_or(&[][..], Vec::as_slice)
    };
    let mut by_group: HashMap<&str, Vec<&GoalRow>> = HashMap::new();
    for sibling in &siblings {
        if let Some(group) = group_key(sibling.link_group_id.as_deref()) {
            by_group.entry(group).or_default().push(sibling);
        }
    }

    Ok(goals
        .iter()
        .filter_map(|goal| {
            let siblings = by_group.get(group_key(goal.link_group_id.as_deref())?)?;
            let account_ids = siblings
                .iter()
                .filter_map(|sibling| sibling.account_id)
                .collect::<BTreeSet<_>>()
                .into_iter()
                .collect();
            let has_drift = siblings.iter().any(|sibling| {
                sibling.id != goal.id
                    && (!compare_goal_fields(goal, sibling)
                        || !compare_goal_items(items(goal.id), items(sibling.id)))
            });
            Some((
                goal.id,
                ReportLinkMetadata {
                    account_ids,
                    has_drift,
                },
            ))
        })
        .collect())
}

#[cfg(test)]
mod tests {
    use super::*;
    use chrono::NaiveDateTime;

    fn goal(target_type: &str, target_value: f64, group: Option<&str>) -> GoalRow {
        let t: NaiveDateTime = "2026-09-01T12:00:00".parse().unwrap();
        GoalRow {
            id: 1,
            user_id: 2,
            account_id: Some(1),
            name: "G".to_string(),
            target_type: target_type.to_string(),
            target_currency: "USD".to_string(),
            target_value,
            target_balance_value: None,
            target_profit_value: None,
            income_period: None,
            lookback_days: None,
            expense_period: Some("monthly".to_string()),
            tax_withholding_pct: Some(0.0),
            expense_sort_mode: Some("amount_asc".to_string()),
            time_horizon_months: 12,
            start_date: t,
            target_date: t,
            is_active: Some(true),
            achieved_at: None,
            created_at: None,
            chart_horizon: None,
            show_minimap: None,
            minimap_threshold_days: None,
            link_group_id: group.map(str::to_string),
        }
    }

    fn item(group: Option<&str>, amount: f64, balance: f64) -> ExpenseRow {
        ExpenseRow {
            id: 1,
            goal_id: 2,
            category: "Housing".to_string(),
            name: "Rent".to_string(),
            amount,
            frequency: "monthly".to_string(),
            frequency_n: None,
            frequency_anchor: None,
            due_day: None,
            due_month: None,
            login_url: None,
            amount_mode: Some("fixed".to_string()),
            percent_of_income: None,
            percent_basis: None,
            is_active: Some(true),
            sort_order: Some(0),
            created_at: None,
            item_type: "expense".to_string(),
            savings_target_amount: None,
            savings_target_date: None,
            savings_is_recurring: false,
            savings_recurrence_months: None,
            assumed_growth_rate_pct: None,
            savings_current_balance: balance,
            link_group_id: group.map(str::to_string),
        }
    }

    #[test]
    fn expenses_pair_skips_target_value_but_mixed_pair_does_not() {
        // report_link_service.py:129-131: skip only when BOTH expenses-type.
        let a = goal("expenses", 100.0, Some("grp"));
        let b = goal("expenses", 999.0, Some("grp"));
        assert!(compare_goal_fields(&a, &b));
        let mut c = goal("expenses", 999.0, Some("grp"));
        c.target_type = "balance".to_string();
        assert!(!compare_goal_fields(&a, &c));
    }

    #[test]
    fn items_match_by_group_and_ignore_saved_balances() {
        // report_link_service.py:150-159: grouped by id, balances excluded.
        let a = vec![item(Some("g1"), 50.0, 0.0)];
        let b = vec![item(Some("g1"), 50.0, 1234.5)];
        assert!(compare_goal_items(&a, &b));
        let c = vec![item(Some("g2"), 50.0, 0.0)];
        assert!(!compare_goal_items(&a, &c));
        // Ungrouped items compare as multisets, order-insensitive.
        let d = vec![item(None, 50.0, 0.0), item(None, 70.0, 0.0)];
        let mut e = vec![item(None, 70.0, 0.0)];
        e[0].id = 9;
        let mut f = vec![item(None, 50.0, 0.0)];
        f[0].id = 8;
        e.extend(f);
        assert!(compare_goal_items(&d, &e));
        e.push(item(None, 50.0, 0.0));
        assert!(!compare_goal_items(&d, &e));
        assert!(compare_goal_items(
            &[item(None, -0.0, 0.0)],
            &[item(None, 0.0, 0.0)]
        ));
    }

    #[test]
    fn empty_group_id_is_ungrouped() {
        // Python truthiness: "" groups nothing (report_link_service.py:150).
        assert!(compare_goal_items(
            &[item(Some(""), 1.0, 0.0)],
            &[item(None, 1.0, 0.0)]
        ));
        assert_eq!(group_key(Some("")), None);
    }
}
