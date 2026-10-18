//! Port of `app/trading_engine/signal_processor/buy_ceiling_reservation.py` —
//! the per-bot "admitted but not yet persisted" new-position slot machinery.
//!
//! This is fund-safety relevant: the ceiling test is
//! `open_positions_count + in-flight < max_deals`, so a leaked slot ratchets the
//! bot's deal cap down one per failed cycle and it stops opening deals forever.
//! The Python `ContextVar` handle (one reservation per pair task) becomes the
//! owned [`CeilingReservation`] value here; the module-level dict becomes
//! [`CeilingReservations`], which the caller owns.
//!
//! Python is authoritative; `tests/golden_signal_buy.rs` pins the claim/release
//! sequences against `parity/golden/signal_buy.json`.
//!
//! Left at the Python boundary: the `logger.debug` release line and the
//! `ContextVar` task-locality (Rust callers pass the reservation explicitly).

use std::collections::BTreeMap;

/// In-flight new-position admissions per bot, keyed on `bot.id`
/// (`_bot_ceiling_reservations`). Entries are removed as soon as they hit zero,
/// exactly like Python, so the map only holds bots with an admission in flight.
#[derive(Debug, Default, Clone)]
pub struct CeilingReservations {
    in_flight: BTreeMap<i64, i64>,
}

/// One admitted-but-not-yet-persisted slot (`_CeilingReservation`).
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct CeilingReservation {
    pub bot_id: i64,
    pub released: bool,
}

impl CeilingReservations {
    pub fn new() -> Self {
        Self::default()
    }

    /// `_bot_ceiling_reservations.get(bot.id, 0)`.
    pub fn get(&self, bot_id: i64) -> i64 {
        self.in_flight.get(&bot_id).copied().unwrap_or(0)
    }

    /// The claim the preflight performs on admission:
    /// `_bot_ceiling_reservations[bot.id] = in_flight + 1`.
    pub fn claim(&mut self, bot_id: i64) -> CeilingReservation {
        let next = self.get(bot_id) + 1;
        self.in_flight.insert(bot_id, next);
        CeilingReservation {
            bot_id,
            released: false,
        }
    }

    /// Port of `_release_ceiling_reservation`: give the slot back, idempotently.
    /// Returns the remaining in-flight count as Python's debug line reports it
    /// (`max(remaining, 0)`), for callers that log it. A reservation already
    /// released is a no-op and returns the current count.
    pub fn release(&mut self, reservation: &mut CeilingReservation) -> i64 {
        if reservation.released {
            return self.get(reservation.bot_id);
        }
        reservation.released = true;
        let remaining = self.get(reservation.bot_id) - 1;
        if remaining > 0 {
            self.in_flight.insert(reservation.bot_id, remaining);
        } else {
            self.in_flight.remove(&reservation.bot_id);
        }
        remaining.max(0)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn claim_release_round_trip_removes_the_entry() {
        let mut r = CeilingReservations::new();
        let mut slot = r.claim(7);
        assert_eq!(r.get(7), 1);
        assert_eq!(r.release(&mut slot), 0);
        assert_eq!(r.get(7), 0);
        // idempotent
        assert_eq!(r.release(&mut slot), 0);
        assert_eq!(r.get(7), 0);
    }

    #[test]
    fn two_claims_release_independently() {
        let mut r = CeilingReservations::new();
        let mut a = r.claim(1);
        let mut b = r.claim(1);
        assert_eq!(r.get(1), 2);
        assert_eq!(r.release(&mut a), 1);
        assert_eq!(r.get(1), 1);
        assert_eq!(r.release(&mut b), 0);
        assert_eq!(r.get(1), 0);
    }
}
