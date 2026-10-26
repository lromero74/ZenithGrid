//! Market stream ("quote warmer") service port of backend/app/market_stream
//! (decision D, docs/MODULAR_SERVICES.md). Python is authoritative; parity is
//! pinned by golden fixtures built from recorded live Coinbase frames
//! (parity/stream/).

pub mod backfill;
pub mod candle_builder;
pub mod candle_history_reader;
pub mod candle_store;
pub mod checkpoint;
pub mod close_feed;
pub mod close_finalizer;
pub mod connection;
pub mod models;
pub mod pipeline;
pub mod protocol;
pub mod pydecimal;
pub mod repair_coordination;
pub mod repair_runner;
pub mod rest_budget;
pub mod rollups;
pub mod service;
pub mod source_guard;
pub mod timeframes;
