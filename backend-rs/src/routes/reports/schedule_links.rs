//! Linked schedule metadata, mirroring Python's report_link_service.

use std::collections::{BTreeSet, HashMap};

use serde_json::Value;
use sqlx::PgPool;

use super::{ReportLinkMetadata, SCHEDULE_COLUMNS, ScheduleRow, group_key};
use crate::error::ApiError;
use crate::pyfmt::py_str;

// SCHEDULE_SYNC_FIELDS from report_link_service.py. Run timestamps are local.
fn compare_schedule_fields(a: &ScheduleRow, b: &ScheduleRow) -> bool {
    a.name == b.name
        && a.periodicity == b.periodicity
        && a.schedule_type == b.schedule_type
        && a.schedule_days == b.schedule_days
        && a.quarter_start_month == b.quarter_start_month
        && a.period_window == b.period_window
        && a.lookback_value == b.lookback_value
        && a.lookback_unit == b.lookback_unit
        && a.force_standard_days == b.force_standard_days
        && a.show_expense_lookahead == b.show_expense_lookahead
        && a.is_enabled == b.is_enabled
        && a.ai_provider == b.ai_provider
        && a.ai_provider_fallback == b.ai_provider_fallback
        && a.generate_ai_summary == b.generate_ai_summary
        && a.chart_horizon == b.chart_horizon
        && a.chart_lookahead_multiplier == b.chart_lookahead_multiplier
        && a.show_minimap == b.show_minimap
        && a.retention_count == b.retention_count
        && a.retention_days == b.retention_days
}

pub(super) fn recipient_keys(recipients: Option<&Value>) -> Vec<(String, String)> {
    let mut keys = Vec::new();
    if let Some(Value::Array(items)) = recipients {
        for item in items {
            let key = match item.get("email") {
                Some(email) => (
                    py_str(email),
                    item.get("color_scheme")
                        .map_or_else(|| "dark".into(), py_str),
                ),
                None => (py_str(item), "dark".into()),
            };
            keys.push(key);
        }
    }
    keys.sort_unstable();
    keys
}

pub(super) async fn load_schedule_links(
    db: &PgPool,
    owner_id: i32,
    schedules: &[ScheduleRow],
) -> Result<HashMap<i32, ReportLinkMetadata>, ApiError> {
    let groups: Vec<&str> = schedules
        .iter()
        .filter_map(|schedule| group_key(schedule.link_group_id.as_deref()))
        .collect::<BTreeSet<_>>()
        .into_iter()
        .collect();
    if groups.is_empty() {
        return Ok(HashMap::new());
    }
    let siblings: Vec<ScheduleRow> = sqlx::query_as(&format!(
        "SELECT {SCHEDULE_COLUMNS} FROM reporting.report_schedules \
         WHERE user_id = $1 AND link_group_id = ANY($2)"
    ))
    .bind(owner_id)
    .bind(&groups)
    .fetch_all(db)
    .await?;
    let ids: Vec<i32> = siblings.iter().map(|row| row.id).collect();
    let linked_goals: Vec<(i32, String, String)> = sqlx::query_as(
        "SELECT links.schedule_id, COALESCE(goals.link_group_id, ''), goals.name \
         FROM reporting.report_schedule_goals links \
         JOIN reporting.report_goals goals ON goals.id = links.goal_id AND goals.user_id = $2 \
         WHERE links.schedule_id = ANY($1) \
         ORDER BY links.schedule_id, COALESCE(goals.link_group_id, ''), goals.name",
    )
    .bind(&ids)
    .bind(owner_id)
    .fetch_all(db)
    .await?;
    let mut goals_by_schedule: HashMap<i32, Vec<(String, String)>> = HashMap::new();
    for (id, group, name) in linked_goals {
        goals_by_schedule.entry(id).or_default().push((group, name));
    }
    let mut by_group: HashMap<&str, Vec<&ScheduleRow>> = HashMap::new();
    for sibling in &siblings {
        if let Some(group) = group_key(sibling.link_group_id.as_deref()) {
            by_group.entry(group).or_default().push(sibling);
        }
    }
    Ok(schedules
        .iter()
        .filter_map(|schedule| {
            let siblings = by_group.get(group_key(schedule.link_group_id.as_deref())?)?;
            let account_ids = siblings
                .iter()
                .filter_map(|sibling| sibling.account_id)
                .collect::<BTreeSet<_>>()
                .into_iter()
                .collect();
            let recipients = recipient_keys(schedule.recipients.as_ref());
            let goal_keys = goals_by_schedule.get(&schedule.id);
            let has_drift = siblings.iter().any(|sibling| {
                sibling.id != schedule.id
                    && (!compare_schedule_fields(schedule, sibling)
                        || goal_keys != goals_by_schedule.get(&sibling.id)
                        || recipients != recipient_keys(sibling.recipients.as_ref()))
            });
            Some((
                schedule.id,
                ReportLinkMetadata {
                    account_ids,
                    has_drift,
                },
            ))
        })
        .collect())
}
