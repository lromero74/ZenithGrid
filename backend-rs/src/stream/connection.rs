//! Port of market_stream/connection.py: deterministic connection sharding and
//! Coinbase subscription planning (logical trading pairs -> canonical
//! websocket transports, e.g. BTC-USDC rides the BTC-USD feed).

use std::collections::{BTreeMap, BTreeSet, HashMap, HashSet};

use serde_json::{Map, Value, json};

use super::protocol::Parsed;

pub const SUBSCRIPTION_CHANNELS: [&str; 4] = ["market_trades", "ticker", "status", "heartbeats"];

/// Primary sources subscribe live ticker quotes; backups stay market-trades only.
pub fn channels_for_source(shard_id: i64, source_id: i64) -> Result<Vec<&'static str>, String> {
    if shard_id < 0 {
        return Err("shard_id must be a non-negative integer".into());
    }
    if source_id < 0 {
        return Err("source_id must be a non-negative integer".into());
    }
    Ok(match (shard_id, source_id) {
        (_, s) if s != 0 => vec!["market_trades"],
        (0, _) => SUBSCRIPTION_CHANNELS.to_vec(),
        _ => vec!["market_trades", "ticker"],
    })
}

#[derive(Debug, Clone, PartialEq, Eq, Default)]
pub struct ProductSubscriptionPlan {
    pub logical_products: Vec<String>,
    /// (logical, transport), sorted.
    pub logical_to_transport: Vec<(String, String)>,
    transport_of: HashMap<String, String>,
    /// transport -> logical products, in logical order.
    logicals_of: HashMap<String, Vec<String>>,
}

impl ProductSubscriptionPlan {
    fn from_mappings(mut mappings: Vec<(String, String)>) -> Self {
        mappings.sort();
        let mut logicals_of: HashMap<String, Vec<String>> = HashMap::new();
        for (logical, transport) in &mappings {
            logicals_of
                .entry(transport.clone())
                .or_default()
                .push(logical.clone());
        }
        Self {
            logical_products: mappings.iter().map(|(l, _)| l.clone()).collect(),
            transport_of: mappings.iter().cloned().collect(),
            logicals_of,
            logical_to_transport: mappings,
        }
    }

    /// Sorted unique transports for the known logical products.
    pub fn transport_products<'a>(
        &self,
        product_ids: impl IntoIterator<Item = &'a str>,
    ) -> Vec<String> {
        let set: BTreeSet<&String> = product_ids
            .into_iter()
            .filter_map(|p| self.transport_of.get(p))
            .collect();
        set.into_iter().cloned().collect()
    }

    /// Sorted logical products riding the given transports (and allowed).
    pub fn logical_products_for<'a>(
        &self,
        transport_ids: impl IntoIterator<Item = &'a str>,
        allowed: Option<&HashSet<String>>,
    ) -> Vec<String> {
        let transports: HashSet<&str> = transport_ids.into_iter().collect();
        let mut out: Vec<String> = self
            .logical_to_transport
            .iter()
            .filter(|(l, t)| {
                allowed.is_none_or(|a| a.contains(l)) && transports.contains(t.as_str())
            })
            .map(|(l, _)| l.clone())
            .collect();
        out.sort();
        out
    }

    fn allowed_set(&self, allowed: Option<&[String]>) -> HashSet<String> {
        match allowed {
            Some(a) => a.iter().cloned().collect(),
            None => self.logical_products.iter().cloned().collect(),
        }
    }

    /// Logical products an event on `transport` fans out to.
    fn fan_out(&self, transport: &str, allowed: &HashSet<String>) -> Vec<String> {
        let mut out: Vec<String> = self
            .logicals_of
            .get(transport)
            .map(|ls| {
                ls.iter()
                    .filter(|l| allowed.contains(*l))
                    .cloned()
                    .collect()
            })
            .unwrap_or_default();
        if out.is_empty() && allowed.contains(transport) {
            out.push(transport.to_string());
        }
        out
    }

    /// expand_message: replace physical product ids with the required logical identities.
    pub fn expand_message(&self, message: &Parsed, allowed: Option<&[String]>) -> Parsed {
        let allowed = self.allowed_set(allowed);
        let mut out = message.clone();
        out.trades = message
            .trades
            .iter()
            .flat_map(|t| {
                self.fan_out(&t.product_id, &allowed)
                    .into_iter()
                    .map(move |p| {
                        let mut t = t.clone();
                        t.product_id = p;
                        t
                    })
            })
            .collect();
        out.tickers = message
            .tickers
            .iter()
            .flat_map(|t| {
                self.fan_out(&t.product_id, &allowed)
                    .into_iter()
                    .map(move |p| {
                        let mut t = t.clone();
                        t.product_id = p;
                        t
                    })
            })
            .collect();
        // A status addressed directly to an allowed alias wins over the one
        // fanned out from its transport.
        let direct: HashSet<&str> = message
            .statuses
            .iter()
            .map(|s| s.product_id.as_str())
            .filter(|p| allowed.contains(*p))
            .collect();
        out.statuses = message
            .statuses
            .iter()
            .flat_map(|s| {
                let mut targets: Vec<String> = self
                    .logicals_of
                    .get(&s.product_id)
                    .map(|ls| {
                        ls.iter()
                            .filter(|l| allowed.contains(*l))
                            .filter(|l| **l == s.product_id || !direct.contains(l.as_str()))
                            .cloned()
                            .collect()
                    })
                    .unwrap_or_default();
                if targets.is_empty() && allowed.contains(&s.product_id) {
                    targets.push(s.product_id.clone());
                }
                targets.into_iter().map(move |p| {
                    let mut s = s.clone();
                    s.product_id = p;
                    s
                })
            })
            .collect();
        out.subscriptions = message
            .subscriptions
            .iter()
            .map(|(c, ps)| {
                (
                    c.clone(),
                    self.logical_products_for(ps.iter().map(String::as_str), Some(&allowed)),
                )
            })
            .collect();
        out.heartbeat_trade_ids = message
            .heartbeat_trade_ids
            .iter()
            .flat_map(|(transport, id)| {
                self.logical_products_for([transport.as_str()], Some(&allowed))
                    .into_iter()
                    .map(move |p| (p, *id))
            })
            .collect();
        out
    }
}

fn is_online(product: &Map<String, Value>) -> bool {
    // str(product.get("status", "")).lower() == "online": only a string can match.
    product
        .get("status")
        .and_then(Value::as_str)
        .is_some_and(|s| s.to_lowercase() == "online")
}

/// build_product_subscription_plan: fail-closed plan from Coinbase product metadata.
/// Only online, explicitly-enabled products map; alias chains resolve to their
/// terminal product, and chains that cycle or leave the eligible set drop out.
pub fn build_product_subscription_plan(products: &[Value]) -> ProductSubscriptionPlan {
    let mut order: Vec<String> = Vec::new();
    let mut eligible: HashMap<String, &Map<String, Value>> = HashMap::new();
    for product in products.iter().filter_map(Value::as_object) {
        let Some(id) = product
            .get("product_id")
            .and_then(Value::as_str)
            .filter(|s| !s.is_empty())
        else {
            continue;
        };
        // Dict-comprehension semantics: a later eligible duplicate replaces the
        // value but keeps the first position; ineligible rows are just skipped.
        if is_online(product)
            && product.get("trading_disabled") == Some(&Value::Bool(false))
            && eligible.insert(id.to_string(), product).is_none()
        {
            order.push(id.to_string());
        }
    }
    let mut mappings = Vec::new();
    for product_id in &order {
        let mut transport = product_id.clone();
        let mut visited = HashSet::new();
        while let Some(meta) = eligible.get(&transport) {
            if !visited.insert(transport.clone()) {
                break;
            }
            match meta
                .get("alias")
                .and_then(Value::as_str)
                .filter(|a| !a.is_empty())
            {
                None => {
                    mappings.push((product_id.clone(), transport.clone()));
                    break;
                }
                Some(alias) => transport = alias.to_string(),
            }
        }
    }
    ProductSubscriptionPlan::from_mappings(mappings)
}

pub fn shard_products<'a>(
    product_ids: impl IntoIterator<Item = &'a str>,
    shard_count: usize,
) -> Result<Vec<Vec<String>>, String> {
    if shard_count == 0 {
        return Err("shard_count must be positive".into());
    }
    let products: BTreeSet<&str> = product_ids.into_iter().filter(|p| !p.is_empty()).collect();
    let n = shard_count.min(products.len());
    let mut shards = vec![Vec::new(); n];
    for (i, p) in products.into_iter().enumerate() {
        shards[i % n].push(p.to_string());
    }
    Ok(shards)
}

/// Shard canonical transports while keeping their logical aliases together.
pub fn shard_logical_products(
    plan: &ProductSubscriptionPlan,
    product_ids: &[String],
    shard_count: usize,
) -> Result<Vec<Vec<String>>, String> {
    let requested: HashSet<String> = product_ids.iter().cloned().collect();
    let transports = plan.transport_products(requested.iter().map(String::as_str));
    Ok(
        shard_products(transports.iter().map(String::as_str), shard_count)?
            .iter()
            .map(|shard| {
                plan.logical_products_for(shard.iter().map(String::as_str), Some(&requested))
            })
            .collect(),
    )
}

/// Preserve shard placement while co-locating aliases of one transport.
pub fn assign_logical_products_to_shards(
    plan: &ProductSubscriptionPlan,
    product_ids: &[String],
    current_shards: &BTreeMap<i64, BTreeSet<String>>,
) -> Result<BTreeMap<i64, BTreeSet<String>>, String> {
    if current_shards.is_empty() {
        return Err("at least one shard is required".into());
    }
    let known: HashSet<&String> = plan.logical_products.iter().collect();
    let requested: HashSet<String> = product_ids
        .iter()
        .filter(|p| known.contains(p))
        .cloned()
        .collect();
    let mut planned: BTreeMap<i64, BTreeSet<String>> = current_shards
        .iter()
        .map(|(id, ps)| {
            (
                *id,
                ps.iter()
                    .filter(|p| requested.contains(*p))
                    .cloned()
                    .collect(),
            )
        })
        .collect();
    for transport in plan.transport_products(requested.iter().map(String::as_str)) {
        let aliases: BTreeSet<String> = plan
            .logical_products_for([transport.as_str()], Some(&requested))
            .into_iter()
            .collect();
        let occupied: Vec<i64> = planned
            .iter()
            .filter(|(_, ps)| !ps.is_disjoint(&aliases))
            .map(|(id, _)| *id)
            .collect();
        if occupied.len() <= 1 {
            continue;
        }
        for id in &occupied[1..] {
            planned
                .get_mut(id)
                .unwrap()
                .retain(|p| !aliases.contains(p));
        }
        planned.get_mut(&occupied[0]).unwrap().extend(aliases);
    }
    let assigned: HashSet<String> = planned.values().flatten().cloned().collect();
    let mut unassigned: Vec<&String> = requested
        .iter()
        .filter(|p| !assigned.contains(*p))
        .collect();
    unassigned.sort();
    for product_id in unassigned {
        let transport: HashSet<String> = plan
            .transport_products([product_id.as_str()])
            .into_iter()
            .collect();
        let matching = planned
            .iter()
            .filter(|(_, ps)| {
                plan.transport_products(ps.iter().map(String::as_str))
                    .iter()
                    .any(|t| transport.contains(t))
            })
            .map(|(id, _)| *id)
            .min();
        let target = matching.unwrap_or_else(|| {
            *planned
                .iter()
                .min_by_key(|(id, ps)| {
                    (
                        plan.transport_products(ps.iter().map(String::as_str)).len(),
                        **id,
                    )
                })
                .unwrap()
                .0
        });
        planned.get_mut(&target).unwrap().insert(product_id.clone());
    }
    Ok(planned)
}

/// build_subscription_messages: per chunk, market_trades (+ ticker); status and
/// heartbeats ride the first chunk only. Each message is compact JSON.
pub fn build_subscription_messages(
    product_ids: &[String],
    chunk_size: usize,
    channels: &[&str],
    include_heartbeats: bool,
    jwt: Option<&str>,
) -> Result<Vec<String>, String> {
    if chunk_size == 0 {
        return Err("chunk_size must be positive".into());
    }
    let products: Vec<&str> = product_ids
        .iter()
        .map(String::as_str)
        .filter(|p| !p.is_empty())
        .collect::<BTreeSet<_>>()
        .into_iter()
        .collect();
    if products.is_empty() {
        return Err("at least one product is required".into());
    }
    let unique: HashSet<&&str> = channels.iter().collect();
    if channels.is_empty()
        || unique.len() != channels.len()
        || channels.iter().any(|c| !SUBSCRIPTION_CHANNELS.contains(c))
    {
        return Err(
            "channels must be a unique non-empty subset of supported subscription channels".into(),
        );
    }
    if jwt == Some("") {
        return Err("subscription JWT must be a non-empty string when provided".into());
    }
    let subscribe = |channel: &str, ids: Option<&[&str]>| {
        let mut m = Map::new();
        m.insert("type".into(), json!("subscribe"));
        m.insert("channel".into(), json!(channel));
        if let Some(ids) = ids {
            m.insert("product_ids".into(), json!(ids));
        }
        if let Some(jwt) = jwt {
            m.insert("jwt".into(), json!(jwt));
        }
        Value::Object(m).to_string()
    };
    let mut messages = Vec::new();
    for (i, chunk) in products.chunks(chunk_size).enumerate() {
        messages.push(subscribe("market_trades", Some(chunk)));
        if channels.contains(&"ticker") {
            messages.push(subscribe("ticker", Some(chunk)));
        }
        if i == 0 && channels.contains(&"status") {
            messages.push(subscribe("status", Some(chunk)));
        }
        if i == 0 && include_heartbeats && channels.contains(&"heartbeats") {
            messages.push(subscribe("heartbeats", None));
        }
    }
    Ok(messages)
}
