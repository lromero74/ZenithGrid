--
-- PostgreSQL database dump
--

\restrict BQWlKPbKb52iTHJCv5tLVJveHEtn0tPDVXFKT5wpiJBSq7dGKovMcTQsryCWq6v

-- Dumped from database version 16.14
-- Dumped by pg_dump version 16.14

SET statement_timeout = 0;
SET lock_timeout = 0;
SET idle_in_transaction_session_timeout = 0;
SET client_encoding = 'UTF8';
SET standard_conforming_strings = on;
SELECT pg_catalog.set_config('search_path', '', false);
SET check_function_bodies = false;
SET xmloption = content;
SET client_min_messages = warning;
SET row_security = off;

--
-- Name: auth; Type: SCHEMA; Schema: -; Owner: -
--

CREATE SCHEMA auth;


--
-- Name: content; Type: SCHEMA; Schema: -; Owner: -
--

CREATE SCHEMA content;


--
-- Name: reporting; Type: SCHEMA; Schema: -; Owner: -
--

CREATE SCHEMA reporting;


--
-- Name: social; Type: SCHEMA; Schema: -; Owner: -
--

CREATE SCHEMA social;


--
-- Name: system; Type: SCHEMA; Schema: -; Owner: -
--

CREATE SCHEMA system;


--
-- Name: trading; Type: SCHEMA; Schema: -; Owner: -
--

CREATE SCHEMA trading;


SET default_tablespace = '';

SET default_table_access_method = heap;

--
-- Name: account_invitations; Type: TABLE; Schema: auth; Owner: -
--

CREATE TABLE auth.account_invitations (
    id integer NOT NULL,
    account_id integer NOT NULL,
    invited_email character varying(255) NOT NULL,
    invited_by_user_id integer NOT NULL,
    role character varying(20) NOT NULL,
    token character varying(64) NOT NULL,
    expires_at timestamp without time zone NOT NULL,
    accepted_at timestamp without time zone,
    declined_at timestamp without time zone,
    revoked_at timestamp without time zone,
    created_at timestamp without time zone NOT NULL
);


--
-- Name: account_invitations_id_seq; Type: SEQUENCE; Schema: auth; Owner: -
--

CREATE SEQUENCE auth.account_invitations_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: account_invitations_id_seq; Type: SEQUENCE OWNED BY; Schema: auth; Owner: -
--

ALTER SEQUENCE auth.account_invitations_id_seq OWNED BY auth.account_invitations.id;


--
-- Name: account_membership_events; Type: TABLE; Schema: auth; Owner: -
--

CREATE TABLE auth.account_membership_events (
    id integer NOT NULL,
    account_id integer NOT NULL,
    actor_user_id integer,
    target_user_id integer,
    event_type character varying(30) NOT NULL,
    old_role character varying(20),
    new_role character varying(20),
    notes character varying(255),
    created_at timestamp without time zone NOT NULL
);


--
-- Name: account_membership_events_id_seq; Type: SEQUENCE; Schema: auth; Owner: -
--

CREATE SEQUENCE auth.account_membership_events_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: account_membership_events_id_seq; Type: SEQUENCE OWNED BY; Schema: auth; Owner: -
--

ALTER SEQUENCE auth.account_membership_events_id_seq OWNED BY auth.account_membership_events.id;


--
-- Name: account_memberships; Type: TABLE; Schema: auth; Owner: -
--

CREATE TABLE auth.account_memberships (
    id integer NOT NULL,
    account_id integer NOT NULL,
    user_id integer NOT NULL,
    role character varying(20) NOT NULL,
    invited_by_user_id integer,
    joined_at timestamp without time zone NOT NULL,
    expires_at timestamp without time zone
);


--
-- Name: account_memberships_id_seq; Type: SEQUENCE; Schema: auth; Owner: -
--

CREATE SEQUENCE auth.account_memberships_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: account_memberships_id_seq; Type: SEQUENCE OWNED BY; Schema: auth; Owner: -
--

ALTER SEQUENCE auth.account_memberships_id_seq OWNED BY auth.account_memberships.id;


--
-- Name: active_sessions; Type: TABLE; Schema: auth; Owner: -
--

CREATE TABLE auth.active_sessions (
    id integer NOT NULL,
    user_id integer NOT NULL,
    session_id character varying(36) NOT NULL,
    ip_address character varying(45),
    user_agent character varying(512),
    created_at timestamp without time zone,
    expires_at timestamp without time zone,
    ended_at timestamp without time zone,
    is_active boolean
);


--
-- Name: active_sessions_id_seq; Type: SEQUENCE; Schema: auth; Owner: -
--

CREATE SEQUENCE auth.active_sessions_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: active_sessions_id_seq; Type: SEQUENCE OWNED BY; Schema: auth; Owner: -
--

ALTER SEQUENCE auth.active_sessions_id_seq OWNED BY auth.active_sessions.id;


--
-- Name: email_verification_tokens; Type: TABLE; Schema: auth; Owner: -
--

CREATE TABLE auth.email_verification_tokens (
    id integer NOT NULL,
    user_id integer NOT NULL,
    token character varying NOT NULL,
    verification_code character varying,
    token_type character varying NOT NULL,
    created_at timestamp without time zone,
    expires_at timestamp without time zone NOT NULL,
    used_at timestamp without time zone
);


--
-- Name: email_verification_tokens_id_seq; Type: SEQUENCE; Schema: auth; Owner: -
--

CREATE SEQUENCE auth.email_verification_tokens_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: email_verification_tokens_id_seq; Type: SEQUENCE OWNED BY; Schema: auth; Owner: -
--

ALTER SEQUENCE auth.email_verification_tokens_id_seq OWNED BY auth.email_verification_tokens.id;


--
-- Name: group_roles; Type: TABLE; Schema: auth; Owner: -
--

CREATE TABLE auth.group_roles (
    group_id integer NOT NULL,
    role_id integer NOT NULL
);


--
-- Name: groups; Type: TABLE; Schema: auth; Owner: -
--

CREATE TABLE auth.groups (
    id integer NOT NULL,
    name character varying(100) NOT NULL,
    description character varying(255),
    is_system boolean,
    session_policy json,
    created_at timestamp without time zone
);


--
-- Name: groups_id_seq; Type: SEQUENCE; Schema: auth; Owner: -
--

CREATE SEQUENCE auth.groups_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: groups_id_seq; Type: SEQUENCE OWNED BY; Schema: auth; Owner: -
--

ALTER SEQUENCE auth.groups_id_seq OWNED BY auth.groups.id;


--
-- Name: permissions; Type: TABLE; Schema: auth; Owner: -
--

CREATE TABLE auth.permissions (
    id integer NOT NULL,
    name character varying(100) NOT NULL,
    description character varying(255)
);


--
-- Name: permissions_id_seq; Type: SEQUENCE; Schema: auth; Owner: -
--

CREATE SEQUENCE auth.permissions_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: permissions_id_seq; Type: SEQUENCE OWNED BY; Schema: auth; Owner: -
--

ALTER SEQUENCE auth.permissions_id_seq OWNED BY auth.permissions.id;


--
-- Name: rate_limit_attempts; Type: TABLE; Schema: auth; Owner: -
--

CREATE TABLE auth.rate_limit_attempts (
    id integer NOT NULL,
    category character varying(30) NOT NULL,
    key character varying(255) NOT NULL,
    attempted_at timestamp without time zone NOT NULL
);


--
-- Name: rate_limit_attempts_id_seq; Type: SEQUENCE; Schema: auth; Owner: -
--

CREATE SEQUENCE auth.rate_limit_attempts_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: rate_limit_attempts_id_seq; Type: SEQUENCE OWNED BY; Schema: auth; Owner: -
--

ALTER SEQUENCE auth.rate_limit_attempts_id_seq OWNED BY auth.rate_limit_attempts.id;


--
-- Name: revoked_tokens; Type: TABLE; Schema: auth; Owner: -
--

CREATE TABLE auth.revoked_tokens (
    id integer NOT NULL,
    jti character varying NOT NULL,
    user_id integer NOT NULL,
    revoked_at timestamp without time zone,
    expires_at timestamp without time zone NOT NULL
);


--
-- Name: revoked_tokens_id_seq; Type: SEQUENCE; Schema: auth; Owner: -
--

CREATE SEQUENCE auth.revoked_tokens_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: revoked_tokens_id_seq; Type: SEQUENCE OWNED BY; Schema: auth; Owner: -
--

ALTER SEQUENCE auth.revoked_tokens_id_seq OWNED BY auth.revoked_tokens.id;


--
-- Name: role_permissions; Type: TABLE; Schema: auth; Owner: -
--

CREATE TABLE auth.role_permissions (
    role_id integer NOT NULL,
    permission_id integer NOT NULL
);


--
-- Name: roles; Type: TABLE; Schema: auth; Owner: -
--

CREATE TABLE auth.roles (
    id integer NOT NULL,
    name character varying(50) NOT NULL,
    description character varying(255),
    is_system boolean,
    requires_mfa boolean,
    created_at timestamp without time zone
);


--
-- Name: roles_id_seq; Type: SEQUENCE; Schema: auth; Owner: -
--

CREATE SEQUENCE auth.roles_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: roles_id_seq; Type: SEQUENCE OWNED BY; Schema: auth; Owner: -
--

ALTER SEQUENCE auth.roles_id_seq OWNED BY auth.roles.id;


--
-- Name: trusted_devices; Type: TABLE; Schema: auth; Owner: -
--

CREATE TABLE auth.trusted_devices (
    id integer NOT NULL,
    user_id integer NOT NULL,
    device_id character varying NOT NULL,
    device_name character varying,
    ip_address character varying,
    location character varying,
    created_at timestamp without time zone,
    expires_at timestamp without time zone NOT NULL
);


--
-- Name: trusted_devices_id_seq; Type: SEQUENCE; Schema: auth; Owner: -
--

CREATE SEQUENCE auth.trusted_devices_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: trusted_devices_id_seq; Type: SEQUENCE OWNED BY; Schema: auth; Owner: -
--

ALTER SEQUENCE auth.trusted_devices_id_seq OWNED BY auth.trusted_devices.id;


--
-- Name: user_groups; Type: TABLE; Schema: auth; Owner: -
--

CREATE TABLE auth.user_groups (
    user_id integer NOT NULL,
    group_id integer NOT NULL
);


--
-- Name: users; Type: TABLE; Schema: auth; Owner: -
--

CREATE TABLE auth.users (
    id integer NOT NULL,
    email character varying NOT NULL,
    hashed_password character varying NOT NULL,
    is_active boolean,
    is_superuser boolean,
    display_name character varying,
    last_seen_history_count integer,
    last_seen_failed_count integer,
    terms_accepted_at timestamp without time zone,
    email_verified boolean,
    email_verified_at timestamp without time zone,
    totp_secret character varying,
    mfa_enabled boolean,
    mfa_email_enabled boolean,
    created_at timestamp without time zone,
    updated_at timestamp without time zone,
    last_login_at timestamp without time zone,
    tokens_valid_after timestamp without time zone,
    session_policy_override json,
    admin_display_name character varying(50)
);


--
-- Name: users_id_seq; Type: SEQUENCE; Schema: auth; Owner: -
--

CREATE SEQUENCE auth.users_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: users_id_seq; Type: SEQUENCE OWNED BY; Schema: auth; Owner: -
--

ALTER SEQUENCE auth.users_id_seq OWNED BY auth.users.id;


--
-- Name: ai_provider_credentials; Type: TABLE; Schema: content; Owner: -
--

CREATE TABLE content.ai_provider_credentials (
    id integer NOT NULL,
    user_id integer NOT NULL,
    provider character varying NOT NULL,
    api_key character varying NOT NULL,
    is_active boolean,
    created_at timestamp without time zone,
    updated_at timestamp without time zone,
    last_used_at timestamp without time zone
);


--
-- Name: ai_provider_credentials_id_seq; Type: SEQUENCE; Schema: content; Owner: -
--

CREATE SEQUENCE content.ai_provider_credentials_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: ai_provider_credentials_id_seq; Type: SEQUENCE OWNED BY; Schema: content; Owner: -
--

ALTER SEQUENCE content.ai_provider_credentials_id_seq OWNED BY content.ai_provider_credentials.id;


--
-- Name: article_tts; Type: TABLE; Schema: content; Owner: -
--

CREATE TABLE content.article_tts (
    id integer NOT NULL,
    article_id integer NOT NULL,
    voice_id character varying NOT NULL,
    audio_path character varying NOT NULL,
    word_timings text,
    file_size_bytes integer,
    content_hash character varying(8),
    created_at timestamp without time zone,
    created_by_user_id integer
);


--
-- Name: article_tts_id_seq; Type: SEQUENCE; Schema: content; Owner: -
--

CREATE SEQUENCE content.article_tts_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: article_tts_id_seq; Type: SEQUENCE OWNED BY; Schema: content; Owner: -
--

ALTER SEQUENCE content.article_tts_id_seq OWNED BY content.article_tts.id;


--
-- Name: content_sources; Type: TABLE; Schema: content; Owner: -
--

CREATE TABLE content.content_sources (
    id integer NOT NULL,
    source_key character varying NOT NULL,
    name character varying NOT NULL,
    type character varying NOT NULL,
    url character varying NOT NULL,
    website character varying,
    description character varying,
    channel_id character varying,
    is_system boolean,
    is_enabled boolean,
    category character varying NOT NULL,
    content_scrape_allowed boolean,
    crawl_delay_seconds integer,
    user_id integer,
    created_at timestamp without time zone
);


--
-- Name: content_sources_id_seq; Type: SEQUENCE; Schema: content; Owner: -
--

CREATE SEQUENCE content.content_sources_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: content_sources_id_seq; Type: SEQUENCE OWNED BY; Schema: content; Owner: -
--

ALTER SEQUENCE content.content_sources_id_seq OWNED BY content.content_sources.id;


--
-- Name: news_articles; Type: TABLE; Schema: content; Owner: -
--

CREATE TABLE content.news_articles (
    id integer NOT NULL,
    title character varying NOT NULL,
    url character varying NOT NULL,
    source character varying NOT NULL,
    published_at timestamp without time zone,
    summary text,
    author character varying,
    original_thumbnail_url character varying,
    cached_thumbnail_path character varying,
    image_data text,
    category character varying NOT NULL,
    source_id integer,
    fetched_at timestamp without time zone,
    created_at timestamp without time zone,
    content text,
    content_fetched_at timestamp without time zone,
    content_fetch_failed boolean,
    has_issue boolean
);


--
-- Name: news_articles_id_seq; Type: SEQUENCE; Schema: content; Owner: -
--

CREATE SEQUENCE content.news_articles_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: news_articles_id_seq; Type: SEQUENCE OWNED BY; Schema: content; Owner: -
--

ALTER SEQUENCE content.news_articles_id_seq OWNED BY content.news_articles.id;


--
-- Name: user_article_tts_history; Type: TABLE; Schema: content; Owner: -
--

CREATE TABLE content.user_article_tts_history (
    id integer NOT NULL,
    user_id integer NOT NULL,
    article_id integer NOT NULL,
    last_voice_id character varying NOT NULL,
    last_played_at timestamp without time zone
);


--
-- Name: user_article_tts_history_id_seq; Type: SEQUENCE; Schema: content; Owner: -
--

CREATE SEQUENCE content.user_article_tts_history_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: user_article_tts_history_id_seq; Type: SEQUENCE OWNED BY; Schema: content; Owner: -
--

ALTER SEQUENCE content.user_article_tts_history_id_seq OWNED BY content.user_article_tts_history.id;


--
-- Name: user_content_seen_status; Type: TABLE; Schema: content; Owner: -
--

CREATE TABLE content.user_content_seen_status (
    id integer NOT NULL,
    user_id integer NOT NULL,
    content_type character varying NOT NULL,
    content_id integer NOT NULL,
    seen_at timestamp without time zone
);


--
-- Name: user_content_seen_status_id_seq; Type: SEQUENCE; Schema: content; Owner: -
--

CREATE SEQUENCE content.user_content_seen_status_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: user_content_seen_status_id_seq; Type: SEQUENCE OWNED BY; Schema: content; Owner: -
--

ALTER SEQUENCE content.user_content_seen_status_id_seq OWNED BY content.user_content_seen_status.id;


--
-- Name: user_source_subscriptions; Type: TABLE; Schema: content; Owner: -
--

CREATE TABLE content.user_source_subscriptions (
    id integer NOT NULL,
    user_id integer NOT NULL,
    source_id integer NOT NULL,
    is_subscribed boolean,
    user_category character varying,
    retention_days integer,
    created_at timestamp without time zone
);


--
-- Name: user_source_subscriptions_id_seq; Type: SEQUENCE; Schema: content; Owner: -
--

CREATE SEQUENCE content.user_source_subscriptions_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: user_source_subscriptions_id_seq; Type: SEQUENCE OWNED BY; Schema: content; Owner: -
--

ALTER SEQUENCE content.user_source_subscriptions_id_seq OWNED BY content.user_source_subscriptions.id;


--
-- Name: user_voice_subscriptions; Type: TABLE; Schema: content; Owner: -
--

CREATE TABLE content.user_voice_subscriptions (
    id integer NOT NULL,
    user_id integer NOT NULL,
    voice_id character varying NOT NULL,
    is_enabled boolean,
    created_at timestamp without time zone
);


--
-- Name: user_voice_subscriptions_id_seq; Type: SEQUENCE; Schema: content; Owner: -
--

CREATE SEQUENCE content.user_voice_subscriptions_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: user_voice_subscriptions_id_seq; Type: SEQUENCE OWNED BY; Schema: content; Owner: -
--

ALTER SEQUENCE content.user_voice_subscriptions_id_seq OWNED BY content.user_voice_subscriptions.id;


--
-- Name: video_articles; Type: TABLE; Schema: content; Owner: -
--

CREATE TABLE content.video_articles (
    id integer NOT NULL,
    title character varying NOT NULL,
    url character varying NOT NULL,
    video_id character varying NOT NULL,
    source character varying NOT NULL,
    channel_name character varying NOT NULL,
    published_at timestamp without time zone,
    description text,
    thumbnail_url character varying,
    category character varying NOT NULL,
    source_id integer,
    fetched_at timestamp without time zone,
    created_at timestamp without time zone
);


--
-- Name: video_articles_id_seq; Type: SEQUENCE; Schema: content; Owner: -
--

CREATE SEQUENCE content.video_articles_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: video_articles_id_seq; Type: SEQUENCE OWNED BY; Schema: content; Owner: -
--

ALTER SEQUENCE content.video_articles_id_seq OWNED BY content.video_articles.id;


--
-- Name: account_transfers; Type: TABLE; Schema: reporting; Owner: -
--

CREATE TABLE reporting.account_transfers (
    id integer NOT NULL,
    user_id integer NOT NULL,
    account_id integer NOT NULL,
    external_id character varying,
    transfer_type character varying NOT NULL,
    amount double precision NOT NULL,
    currency character varying NOT NULL,
    amount_usd double precision,
    occurred_at timestamp without time zone NOT NULL,
    source character varying,
    original_type character varying,
    created_at timestamp without time zone
);


--
-- Name: account_transfers_id_seq; Type: SEQUENCE; Schema: reporting; Owner: -
--

CREATE SEQUENCE reporting.account_transfers_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: account_transfers_id_seq; Type: SEQUENCE OWNED BY; Schema: reporting; Owner: -
--

ALTER SEQUENCE reporting.account_transfers_id_seq OWNED BY reporting.account_transfers.id;


--
-- Name: account_value_snapshots; Type: TABLE; Schema: reporting; Owner: -
--

CREATE TABLE reporting.account_value_snapshots (
    id integer NOT NULL,
    account_id integer NOT NULL,
    user_id integer NOT NULL,
    snapshot_date timestamp without time zone NOT NULL,
    total_value_btc double precision NOT NULL,
    total_value_usd double precision NOT NULL,
    usd_portion_usd double precision,
    btc_portion_btc double precision,
    unrealized_pnl_usd double precision,
    unrealized_pnl_btc double precision,
    btc_usd_price double precision,
    created_at timestamp without time zone
);


--
-- Name: account_value_snapshots_id_seq; Type: SEQUENCE; Schema: reporting; Owner: -
--

CREATE SEQUENCE reporting.account_value_snapshots_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: account_value_snapshots_id_seq; Type: SEQUENCE OWNED BY; Schema: reporting; Owner: -
--

ALTER SEQUENCE reporting.account_value_snapshots_id_seq OWNED BY reporting.account_value_snapshots.id;


--
-- Name: donations; Type: TABLE; Schema: reporting; Owner: -
--

CREATE TABLE reporting.donations (
    id integer NOT NULL,
    user_id integer,
    amount double precision NOT NULL,
    currency character varying(10) DEFAULT 'USD'::character varying NOT NULL,
    payment_method character varying(50) NOT NULL,
    tx_reference character varying(255),
    donor_name character varying(100),
    notes text,
    status character varying(20) DEFAULT 'pending'::character varying NOT NULL,
    confirmed_by integer,
    donation_date timestamp without time zone DEFAULT CURRENT_TIMESTAMP NOT NULL,
    created_at timestamp without time zone DEFAULT CURRENT_TIMESTAMP,
    updated_at timestamp without time zone DEFAULT CURRENT_TIMESTAMP
);


--
-- Name: donations_id_seq; Type: SEQUENCE; Schema: reporting; Owner: -
--

CREATE SEQUENCE reporting.donations_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: donations_id_seq; Type: SEQUENCE OWNED BY; Schema: reporting; Owner: -
--

ALTER SEQUENCE reporting.donations_id_seq OWNED BY reporting.donations.id;


--
-- Name: expense_items; Type: TABLE; Schema: reporting; Owner: -
--

CREATE TABLE reporting.expense_items (
    id integer NOT NULL,
    goal_id integer NOT NULL,
    user_id integer NOT NULL,
    category character varying NOT NULL,
    name character varying NOT NULL,
    amount double precision NOT NULL,
    frequency character varying NOT NULL,
    frequency_n integer,
    frequency_anchor character varying,
    due_day integer,
    due_month integer,
    login_url character varying,
    amount_mode character varying,
    percent_of_income double precision,
    percent_basis character varying,
    is_active boolean,
    sort_order integer,
    created_at timestamp without time zone,
    updated_at timestamp without time zone,
    item_type character varying(20) DEFAULT 'expense'::character varying NOT NULL,
    savings_target_amount double precision,
    savings_target_date date,
    savings_is_recurring boolean DEFAULT false NOT NULL,
    savings_recurrence_months integer,
    assumed_growth_rate_pct double precision,
    savings_current_balance double precision DEFAULT 0.0 NOT NULL,
    link_group_id character varying(64)
);


--
-- Name: expense_items_id_seq; Type: SEQUENCE; Schema: reporting; Owner: -
--

CREATE SEQUENCE reporting.expense_items_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: expense_items_id_seq; Type: SEQUENCE OWNED BY; Schema: reporting; Owner: -
--

ALTER SEQUENCE reporting.expense_items_id_seq OWNED BY reporting.expense_items.id;


--
-- Name: goal_progress_snapshots; Type: TABLE; Schema: reporting; Owner: -
--

CREATE TABLE reporting.goal_progress_snapshots (
    id integer NOT NULL,
    goal_id integer NOT NULL,
    user_id integer NOT NULL,
    snapshot_date timestamp without time zone NOT NULL,
    current_value double precision NOT NULL,
    target_value double precision NOT NULL,
    progress_pct double precision NOT NULL,
    on_track boolean NOT NULL,
    created_at timestamp without time zone
);


--
-- Name: goal_progress_snapshots_id_seq; Type: SEQUENCE; Schema: reporting; Owner: -
--

CREATE SEQUENCE reporting.goal_progress_snapshots_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: goal_progress_snapshots_id_seq; Type: SEQUENCE OWNED BY; Schema: reporting; Owner: -
--

ALTER SEQUENCE reporting.goal_progress_snapshots_id_seq OWNED BY reporting.goal_progress_snapshots.id;


--
-- Name: metric_snapshots; Type: TABLE; Schema: reporting; Owner: -
--

CREATE TABLE reporting.metric_snapshots (
    id integer NOT NULL,
    metric_name character varying NOT NULL,
    value double precision NOT NULL,
    recorded_at timestamp without time zone NOT NULL
);


--
-- Name: metric_snapshots_id_seq; Type: SEQUENCE; Schema: reporting; Owner: -
--

CREATE SEQUENCE reporting.metric_snapshots_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: metric_snapshots_id_seq; Type: SEQUENCE OWNED BY; Schema: reporting; Owner: -
--

ALTER SEQUENCE reporting.metric_snapshots_id_seq OWNED BY reporting.metric_snapshots.id;


--
-- Name: prop_firm_equity_snapshots; Type: TABLE; Schema: reporting; Owner: -
--

CREATE TABLE reporting.prop_firm_equity_snapshots (
    id integer NOT NULL,
    account_id integer NOT NULL,
    equity double precision NOT NULL,
    daily_drawdown_pct double precision,
    total_drawdown_pct double precision,
    daily_pnl double precision,
    is_killed boolean,
    "timestamp" timestamp without time zone
);


--
-- Name: prop_firm_equity_snapshots_id_seq; Type: SEQUENCE; Schema: reporting; Owner: -
--

CREATE SEQUENCE reporting.prop_firm_equity_snapshots_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: prop_firm_equity_snapshots_id_seq; Type: SEQUENCE OWNED BY; Schema: reporting; Owner: -
--

ALTER SEQUENCE reporting.prop_firm_equity_snapshots_id_seq OWNED BY reporting.prop_firm_equity_snapshots.id;


--
-- Name: prop_firm_state; Type: TABLE; Schema: reporting; Owner: -
--

CREATE TABLE reporting.prop_firm_state (
    id integer NOT NULL,
    account_id integer NOT NULL,
    initial_deposit double precision NOT NULL,
    daily_start_equity double precision,
    daily_start_timestamp timestamp without time zone,
    current_equity double precision,
    current_equity_timestamp timestamp without time zone,
    is_killed boolean,
    kill_reason character varying,
    kill_timestamp timestamp without time zone,
    daily_pnl double precision,
    total_pnl double precision,
    created_at timestamp without time zone,
    updated_at timestamp without time zone
);


--
-- Name: prop_firm_state_id_seq; Type: SEQUENCE; Schema: reporting; Owner: -
--

CREATE SEQUENCE reporting.prop_firm_state_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: prop_firm_state_id_seq; Type: SEQUENCE OWNED BY; Schema: reporting; Owner: -
--

ALTER SEQUENCE reporting.prop_firm_state_id_seq OWNED BY reporting.prop_firm_state.id;


--
-- Name: report_goals; Type: TABLE; Schema: reporting; Owner: -
--

CREATE TABLE reporting.report_goals (
    id integer NOT NULL,
    user_id integer NOT NULL,
    account_id integer,
    name character varying NOT NULL,
    target_type character varying NOT NULL,
    target_currency character varying NOT NULL,
    target_value double precision NOT NULL,
    target_balance_value double precision,
    target_profit_value double precision,
    income_period character varying,
    lookback_days integer,
    time_horizon_months integer NOT NULL,
    start_date timestamp without time zone NOT NULL,
    target_date timestamp without time zone NOT NULL,
    is_active boolean,
    achieved_at timestamp without time zone,
    created_at timestamp without time zone,
    updated_at timestamp without time zone,
    expense_period character varying,
    tax_withholding_pct double precision,
    expense_sort_mode character varying,
    chart_horizon character varying,
    show_minimap boolean,
    minimap_threshold_days integer,
    link_group_id character varying(64)
);


--
-- Name: report_goals_id_seq; Type: SEQUENCE; Schema: reporting; Owner: -
--

CREATE SEQUENCE reporting.report_goals_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: report_goals_id_seq; Type: SEQUENCE OWNED BY; Schema: reporting; Owner: -
--

ALTER SEQUENCE reporting.report_goals_id_seq OWNED BY reporting.report_goals.id;


--
-- Name: report_schedule_goals; Type: TABLE; Schema: reporting; Owner: -
--

CREATE TABLE reporting.report_schedule_goals (
    id integer NOT NULL,
    schedule_id integer NOT NULL,
    goal_id integer NOT NULL
);


--
-- Name: report_schedule_goals_id_seq; Type: SEQUENCE; Schema: reporting; Owner: -
--

CREATE SEQUENCE reporting.report_schedule_goals_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: report_schedule_goals_id_seq; Type: SEQUENCE OWNED BY; Schema: reporting; Owner: -
--

ALTER SEQUENCE reporting.report_schedule_goals_id_seq OWNED BY reporting.report_schedule_goals.id;


--
-- Name: report_schedules; Type: TABLE; Schema: reporting; Owner: -
--

CREATE TABLE reporting.report_schedules (
    id integer NOT NULL,
    user_id integer NOT NULL,
    account_id integer,
    name character varying NOT NULL,
    periodicity character varying NOT NULL,
    schedule_type character varying,
    schedule_days character varying,
    quarter_start_month integer,
    period_window character varying,
    lookback_value integer,
    lookback_unit character varying,
    force_standard_days character varying,
    show_expense_lookahead boolean,
    is_enabled boolean,
    recipients json,
    ai_provider character varying,
    generate_ai_summary boolean,
    last_run_at timestamp without time zone,
    next_run_at timestamp without time zone,
    created_at timestamp without time zone,
    updated_at timestamp without time zone,
    chart_horizon character varying,
    chart_lookahead_multiplier double precision,
    show_minimap boolean,
    retention_count integer,
    retention_days integer,
    link_group_id character varying(64),
    ai_provider_fallback boolean DEFAULT false
);


--
-- Name: report_schedules_id_seq; Type: SEQUENCE; Schema: reporting; Owner: -
--

CREATE SEQUENCE reporting.report_schedules_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: report_schedules_id_seq; Type: SEQUENCE OWNED BY; Schema: reporting; Owner: -
--

ALTER SEQUENCE reporting.report_schedules_id_seq OWNED BY reporting.report_schedules.id;


--
-- Name: reports; Type: TABLE; Schema: reporting; Owner: -
--

CREATE TABLE reporting.reports (
    id integer NOT NULL,
    user_id integer NOT NULL,
    account_id integer,
    schedule_id integer,
    period_start timestamp without time zone NOT NULL,
    period_end timestamp without time zone NOT NULL,
    periodicity character varying NOT NULL,
    report_data json,
    html_content text,
    pdf_content bytea,
    ai_summary text,
    ai_provider_used character varying,
    delivery_status character varying NOT NULL,
    delivered_at timestamp without time zone,
    delivery_recipients json,
    delivery_error text,
    created_at timestamp without time zone,
    generation_status character varying DEFAULT 'complete'::character varying NOT NULL,
    generation_error text
);


--
-- Name: reports_id_seq; Type: SEQUENCE; Schema: reporting; Owner: -
--

CREATE SEQUENCE reporting.reports_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: reports_id_seq; Type: SEQUENCE OWNED BY; Schema: reporting; Owner: -
--

ALTER SEQUENCE reporting.reports_id_seq OWNED BY reporting.reports.id;


--
-- Name: blocked_users; Type: TABLE; Schema: social; Owner: -
--

CREATE TABLE social.blocked_users (
    id integer NOT NULL,
    blocker_id integer NOT NULL,
    blocked_id integer NOT NULL,
    created_at timestamp without time zone DEFAULT CURRENT_TIMESTAMP
);


--
-- Name: blocked_users_id_seq; Type: SEQUENCE; Schema: social; Owner: -
--

CREATE SEQUENCE social.blocked_users_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: blocked_users_id_seq; Type: SEQUENCE OWNED BY; Schema: social; Owner: -
--

ALTER SEQUENCE social.blocked_users_id_seq OWNED BY social.blocked_users.id;


--
-- Name: chat_channel_members; Type: TABLE; Schema: social; Owner: -
--

CREATE TABLE social.chat_channel_members (
    id integer NOT NULL,
    channel_id integer NOT NULL,
    user_id integer NOT NULL,
    role character varying DEFAULT 'member'::character varying,
    last_read_at timestamp without time zone,
    joined_at timestamp without time zone DEFAULT CURRENT_TIMESTAMP
);


--
-- Name: chat_channel_members_id_seq; Type: SEQUENCE; Schema: social; Owner: -
--

CREATE SEQUENCE social.chat_channel_members_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: chat_channel_members_id_seq; Type: SEQUENCE OWNED BY; Schema: social; Owner: -
--

ALTER SEQUENCE social.chat_channel_members_id_seq OWNED BY social.chat_channel_members.id;


--
-- Name: chat_channels; Type: TABLE; Schema: social; Owner: -
--

CREATE TABLE social.chat_channels (
    id integer NOT NULL,
    type character varying NOT NULL,
    name character varying,
    created_by integer NOT NULL,
    created_at timestamp without time zone DEFAULT CURRENT_TIMESTAMP,
    updated_at timestamp without time zone DEFAULT CURRENT_TIMESTAMP
);


--
-- Name: chat_channels_id_seq; Type: SEQUENCE; Schema: social; Owner: -
--

CREATE SEQUENCE social.chat_channels_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: chat_channels_id_seq; Type: SEQUENCE OWNED BY; Schema: social; Owner: -
--

ALTER SEQUENCE social.chat_channels_id_seq OWNED BY social.chat_channels.id;


--
-- Name: chat_message_reactions; Type: TABLE; Schema: social; Owner: -
--

CREATE TABLE social.chat_message_reactions (
    id integer NOT NULL,
    message_id integer NOT NULL,
    user_id integer NOT NULL,
    emoji character varying(32) NOT NULL,
    created_at timestamp without time zone DEFAULT now()
);


--
-- Name: chat_message_reactions_id_seq; Type: SEQUENCE; Schema: social; Owner: -
--

CREATE SEQUENCE social.chat_message_reactions_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: chat_message_reactions_id_seq; Type: SEQUENCE OWNED BY; Schema: social; Owner: -
--

ALTER SEQUENCE social.chat_message_reactions_id_seq OWNED BY social.chat_message_reactions.id;


--
-- Name: chat_messages; Type: TABLE; Schema: social; Owner: -
--

CREATE TABLE social.chat_messages (
    id integer NOT NULL,
    channel_id integer NOT NULL,
    sender_id integer NOT NULL,
    content character varying(2000) NOT NULL,
    edited_at timestamp without time zone,
    deleted_at timestamp without time zone,
    created_at timestamp without time zone DEFAULT CURRENT_TIMESTAMP,
    reply_to_id integer,
    is_pinned boolean DEFAULT false,
    media_url character varying(500)
);


--
-- Name: chat_messages_id_seq; Type: SEQUENCE; Schema: social; Owner: -
--

CREATE SEQUENCE social.chat_messages_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: chat_messages_id_seq; Type: SEQUENCE OWNED BY; Schema: social; Owner: -
--

ALTER SEQUENCE social.chat_messages_id_seq OWNED BY social.chat_messages.id;


--
-- Name: friend_requests; Type: TABLE; Schema: social; Owner: -
--

CREATE TABLE social.friend_requests (
    id integer NOT NULL,
    from_user_id integer NOT NULL,
    to_user_id integer NOT NULL,
    created_at timestamp without time zone DEFAULT CURRENT_TIMESTAMP
);


--
-- Name: friend_requests_id_seq; Type: SEQUENCE; Schema: social; Owner: -
--

CREATE SEQUENCE social.friend_requests_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: friend_requests_id_seq; Type: SEQUENCE OWNED BY; Schema: social; Owner: -
--

ALTER SEQUENCE social.friend_requests_id_seq OWNED BY social.friend_requests.id;


--
-- Name: friendships; Type: TABLE; Schema: social; Owner: -
--

CREATE TABLE social.friendships (
    id integer NOT NULL,
    user_id integer NOT NULL,
    friend_id integer NOT NULL,
    created_at timestamp without time zone DEFAULT CURRENT_TIMESTAMP
);


--
-- Name: friendships_id_seq; Type: SEQUENCE; Schema: social; Owner: -
--

CREATE SEQUENCE social.friendships_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: friendships_id_seq; Type: SEQUENCE OWNED BY; Schema: social; Owner: -
--

ALTER SEQUENCE social.friendships_id_seq OWNED BY social.friendships.id;


--
-- Name: game_high_scores; Type: TABLE; Schema: social; Owner: -
--

CREATE TABLE social.game_high_scores (
    id integer NOT NULL,
    user_id integer NOT NULL,
    game_id character varying NOT NULL,
    score integer DEFAULT 0 NOT NULL,
    updated_at timestamp without time zone DEFAULT CURRENT_TIMESTAMP,
    score_type character varying(20) DEFAULT 'high_score'::character varying NOT NULL,
    difficulty character varying(20)
);


--
-- Name: game_high_scores_id_seq; Type: SEQUENCE; Schema: social; Owner: -
--

CREATE SEQUENCE social.game_high_scores_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: game_high_scores_id_seq; Type: SEQUENCE OWNED BY; Schema: social; Owner: -
--

ALTER SEQUENCE social.game_high_scores_id_seq OWNED BY social.game_high_scores.id;


--
-- Name: game_history_visibility; Type: TABLE; Schema: social; Owner: -
--

CREATE TABLE social.game_history_visibility (
    id integer NOT NULL,
    user_id integer NOT NULL,
    default_visibility character varying DEFAULT 'all_friends'::character varying,
    game_overrides json
);


--
-- Name: game_history_visibility_id_seq; Type: SEQUENCE; Schema: social; Owner: -
--

CREATE SEQUENCE social.game_history_visibility_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: game_history_visibility_id_seq; Type: SEQUENCE OWNED BY; Schema: social; Owner: -
--

ALTER SEQUENCE social.game_history_visibility_id_seq OWNED BY social.game_history_visibility.id;


--
-- Name: game_result_players; Type: TABLE; Schema: social; Owner: -
--

CREATE TABLE social.game_result_players (
    id integer NOT NULL,
    game_result_id integer NOT NULL,
    user_id integer NOT NULL,
    placement integer,
    score integer,
    is_winner boolean DEFAULT false,
    stats json
);


--
-- Name: game_result_players_id_seq; Type: SEQUENCE; Schema: social; Owner: -
--

CREATE SEQUENCE social.game_result_players_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: game_result_players_id_seq; Type: SEQUENCE OWNED BY; Schema: social; Owner: -
--

ALTER SEQUENCE social.game_result_players_id_seq OWNED BY social.game_result_players.id;


--
-- Name: game_results; Type: TABLE; Schema: social; Owner: -
--

CREATE TABLE social.game_results (
    id integer NOT NULL,
    room_id character varying NOT NULL,
    game_id character varying NOT NULL,
    mode character varying NOT NULL,
    started_at timestamp without time zone NOT NULL,
    finished_at timestamp without time zone DEFAULT CURRENT_TIMESTAMP,
    result_data json,
    tournament_id integer
);


--
-- Name: game_results_id_seq; Type: SEQUENCE; Schema: social; Owner: -
--

CREATE SEQUENCE social.game_results_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: game_results_id_seq; Type: SEQUENCE OWNED BY; Schema: social; Owner: -
--

ALTER SEQUENCE social.game_results_id_seq OWNED BY social.game_results.id;


--
-- Name: tournament_delete_votes; Type: TABLE; Schema: social; Owner: -
--

CREATE TABLE social.tournament_delete_votes (
    id integer NOT NULL,
    tournament_id integer NOT NULL,
    user_id integer NOT NULL,
    voted_at timestamp without time zone DEFAULT CURRENT_TIMESTAMP
);


--
-- Name: tournament_delete_votes_id_seq; Type: SEQUENCE; Schema: social; Owner: -
--

CREATE SEQUENCE social.tournament_delete_votes_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: tournament_delete_votes_id_seq; Type: SEQUENCE OWNED BY; Schema: social; Owner: -
--

ALTER SEQUENCE social.tournament_delete_votes_id_seq OWNED BY social.tournament_delete_votes.id;


--
-- Name: tournament_players; Type: TABLE; Schema: social; Owner: -
--

CREATE TABLE social.tournament_players (
    id integer NOT NULL,
    tournament_id integer NOT NULL,
    user_id integer NOT NULL,
    total_score integer DEFAULT 0,
    placement integer,
    archived boolean DEFAULT false,
    joined_at timestamp without time zone DEFAULT CURRENT_TIMESTAMP
);


--
-- Name: tournament_players_id_seq; Type: SEQUENCE; Schema: social; Owner: -
--

CREATE SEQUENCE social.tournament_players_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: tournament_players_id_seq; Type: SEQUENCE OWNED BY; Schema: social; Owner: -
--

ALTER SEQUENCE social.tournament_players_id_seq OWNED BY social.tournament_players.id;


--
-- Name: tournaments; Type: TABLE; Schema: social; Owner: -
--

CREATE TABLE social.tournaments (
    id integer NOT NULL,
    name character varying NOT NULL,
    creator_id integer NOT NULL,
    game_ids json NOT NULL,
    config json,
    status character varying DEFAULT 'pending'::character varying,
    created_at timestamp without time zone DEFAULT CURRENT_TIMESTAMP,
    started_at timestamp without time zone,
    finished_at timestamp without time zone
);


--
-- Name: tournaments_id_seq; Type: SEQUENCE; Schema: social; Owner: -
--

CREATE SEQUENCE social.tournaments_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: tournaments_id_seq; Type: SEQUENCE OWNED BY; Schema: social; Owner: -
--

ALTER SEQUENCE social.tournaments_id_seq OWNED BY social.tournaments.id;


--
-- Name: ai_bot_logs; Type: TABLE; Schema: system; Owner: -
--

CREATE TABLE system.ai_bot_logs (
    id integer NOT NULL,
    bot_id integer,
    position_id integer,
    "timestamp" timestamp without time zone,
    thinking text,
    decision character varying,
    confidence double precision,
    current_price double precision,
    position_status character varying,
    product_id character varying,
    context json
);


--
-- Name: ai_bot_logs_id_seq; Type: SEQUENCE; Schema: system; Owner: -
--

CREATE SEQUENCE system.ai_bot_logs_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: ai_bot_logs_id_seq; Type: SEQUENCE OWNED BY; Schema: system; Owner: -
--

ALTER SEQUENCE system.ai_bot_logs_id_seq OWNED BY system.ai_bot_logs.id;


--
-- Name: alert_rules; Type: TABLE; Schema: system; Owner: -
--

CREATE TABLE system.alert_rules (
    id integer NOT NULL,
    user_id integer NOT NULL,
    account_id integer,
    rule_type character varying NOT NULL,
    threshold double precision NOT NULL,
    enabled boolean DEFAULT true NOT NULL,
    cooldown_minutes integer DEFAULT 360 NOT NULL,
    notify_email boolean DEFAULT false NOT NULL,
    last_triggered_at timestamp without time zone,
    created_at timestamp without time zone
);


--
-- Name: alert_rules_id_seq; Type: SEQUENCE; Schema: system; Owner: -
--

CREATE SEQUENCE system.alert_rules_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: alert_rules_id_seq; Type: SEQUENCE OWNED BY; Schema: system; Owner: -
--

ALTER SEQUENCE system.alert_rules_id_seq OWNED BY system.alert_rules.id;


--
-- Name: indicator_logs; Type: TABLE; Schema: system; Owner: -
--

CREATE TABLE system.indicator_logs (
    id integer NOT NULL,
    bot_id integer,
    "timestamp" timestamp without time zone,
    product_id character varying NOT NULL,
    phase character varying NOT NULL,
    conditions_met boolean NOT NULL,
    conditions_detail json NOT NULL,
    indicators_snapshot json,
    current_price double precision,
    evaluation_engine character varying,
    candle_start timestamp without time zone,
    candle_close timestamp without time zone,
    evaluation_latency_ms double precision
);


--
-- Name: indicator_logs_id_seq; Type: SEQUENCE; Schema: system; Owner: -
--

CREATE SEQUENCE system.indicator_logs_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: indicator_logs_id_seq; Type: SEQUENCE OWNED BY; Schema: system; Owner: -
--

ALTER SEQUENCE system.indicator_logs_id_seq OWNED BY system.indicator_logs.id;


--
-- Name: market_data; Type: TABLE; Schema: system; Owner: -
--

CREATE TABLE system.market_data (
    id integer NOT NULL,
    "timestamp" timestamp without time zone,
    price double precision,
    macd_value double precision,
    macd_signal double precision,
    macd_histogram double precision,
    volume double precision
);


--
-- Name: market_data_id_seq; Type: SEQUENCE; Schema: system; Owner: -
--

CREATE SEQUENCE system.market_data_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: market_data_id_seq; Type: SEQUENCE OWNED BY; Schema: system; Owner: -
--

ALTER SEQUENCE system.market_data_id_seq OWNED BY system.market_data.id;


--
-- Name: scanner_logs; Type: TABLE; Schema: system; Owner: -
--

CREATE TABLE system.scanner_logs (
    id integer NOT NULL,
    bot_id integer,
    "timestamp" timestamp without time zone,
    product_id character varying NOT NULL,
    scan_type character varying NOT NULL,
    decision character varying NOT NULL,
    reason text,
    current_price double precision,
    volume_ratio double precision,
    pattern_data json
);


--
-- Name: scanner_logs_id_seq; Type: SEQUENCE; Schema: system; Owner: -
--

CREATE SEQUENCE system.scanner_logs_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: scanner_logs_id_seq; Type: SEQUENCE OWNED BY; Schema: system; Owner: -
--

ALTER SEQUENCE system.scanner_logs_id_seq OWNED BY system.scanner_logs.id;


--
-- Name: schema_migrations; Type: TABLE; Schema: system; Owner: -
--

CREATE TABLE system.schema_migrations (
    name text NOT NULL,
    applied_at timestamp without time zone DEFAULT now() NOT NULL
);


--
-- Name: settings; Type: TABLE; Schema: system; Owner: -
--

CREATE TABLE system.settings (
    id integer NOT NULL,
    key character varying,
    value character varying,
    value_type character varying,
    description text,
    updated_at timestamp without time zone
);


--
-- Name: settings_id_seq; Type: SEQUENCE; Schema: system; Owner: -
--

CREATE SEQUENCE system.settings_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: settings_id_seq; Type: SEQUENCE OWNED BY; Schema: system; Owner: -
--

ALTER SEQUENCE system.settings_id_seq OWNED BY system.settings.id;


--
-- Name: telegram_settings; Type: TABLE; Schema: system; Owner: -
--

CREATE TABLE system.telegram_settings (
    id integer NOT NULL,
    user_id integer NOT NULL,
    bot_token character varying NOT NULL,
    chat_id character varying NOT NULL,
    notify_order_filled boolean DEFAULT true,
    notify_position_opened boolean DEFAULT true,
    notify_position_closed boolean DEFAULT true,
    notify_bot_started boolean DEFAULT true,
    notify_bot_stopped boolean DEFAULT true,
    commands_enabled boolean DEFAULT false,
    created_at timestamp without time zone DEFAULT now(),
    updated_at timestamp without time zone DEFAULT now(),
    webhook_secret character varying
);


--
-- Name: telegram_settings_id_seq; Type: SEQUENCE; Schema: system; Owner: -
--

CREATE SEQUENCE system.telegram_settings_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: telegram_settings_id_seq; Type: SEQUENCE OWNED BY; Schema: system; Owner: -
--

ALTER SEQUENCE system.telegram_settings_id_seq OWNED BY system.telegram_settings.id;


--
-- Name: accounts; Type: TABLE; Schema: trading; Owner: -
--

CREATE TABLE trading.accounts (
    id integer NOT NULL,
    user_id integer,
    name character varying NOT NULL,
    type character varying NOT NULL,
    is_default boolean,
    is_active boolean,
    exchange character varying,
    api_key_name character varying,
    api_private_key character varying,
    chain_id integer,
    wallet_address character varying,
    wallet_private_key character varying,
    rpc_url character varying,
    wallet_type character varying,
    created_at timestamp without time zone,
    updated_at timestamp without time zone,
    last_used_at timestamp without time zone,
    auto_buy_enabled boolean,
    auto_buy_check_interval_minutes integer,
    auto_buy_order_type character varying,
    auto_buy_usd_enabled boolean,
    auto_buy_usd_min double precision,
    auto_buy_usdc_enabled boolean,
    auto_buy_usdc_min double precision,
    auto_buy_usdt_enabled boolean,
    auto_buy_usdt_min double precision,
    is_paper_trading boolean,
    paper_balances character varying,
    perps_portfolio_uuid character varying,
    default_leverage integer,
    margin_type character varying,
    prop_firm character varying,
    prop_firm_config json,
    prop_daily_drawdown_pct double precision,
    prop_total_drawdown_pct double precision,
    prop_initial_deposit double precision,
    rebalance_enabled boolean DEFAULT false,
    rebalance_target_usd_pct double precision DEFAULT 34.0,
    rebalance_target_btc_pct double precision DEFAULT 33.0,
    rebalance_target_eth_pct double precision DEFAULT 33.0,
    rebalance_drift_threshold_pct double precision DEFAULT 5.0,
    rebalance_drift_over_pct double precision,
    rebalance_drift_under_pct double precision,
    rebalance_check_interval_minutes integer DEFAULT 60,
    rebalance_min_trade_usd double precision DEFAULT 50.0,
    rebalance_min_trade_pct double precision DEFAULT 5.0,
    rebalance_target_usdc_pct double precision DEFAULT 0.0,
    min_balance_usd double precision DEFAULT 0.0,
    min_balance_btc double precision DEFAULT 0.0,
    min_balance_eth double precision DEFAULT 0.0,
    min_balance_usdc double precision DEFAULT 0.0,
    dust_sweep_enabled boolean DEFAULT false,
    dust_sweep_threshold_usd double precision DEFAULT 5.0,
    dust_last_sweep_at timestamp without time zone,
    rebalance_target_usdt_pct double precision DEFAULT 0.0,
    min_balance_usdt double precision DEFAULT 0.0,
    speculative_allocation_pct double precision DEFAULT 0.0 NOT NULL,
    speculative_calibration_last_alerted_at timestamp without time zone,
    auto_liquidate_blacklisted boolean DEFAULT false NOT NULL
);


--
-- Name: accounts_id_seq; Type: SEQUENCE; Schema: trading; Owner: -
--

CREATE SEQUENCE trading.accounts_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: accounts_id_seq; Type: SEQUENCE OWNED BY; Schema: trading; Owner: -
--

ALTER SEQUENCE trading.accounts_id_seq OWNED BY trading.accounts.id;


--
-- Name: ai_opinion_log; Type: TABLE; Schema: trading; Owner: -
--

CREATE TABLE trading.ai_opinion_log (
    id integer NOT NULL,
    user_id integer NOT NULL,
    account_id integer,
    bot_id integer,
    position_id integer,
    product_id character varying NOT NULL,
    is_sell_check boolean NOT NULL,
    signal character varying NOT NULL,
    confidence integer NOT NULL,
    reasoning text,
    ai_model character varying,
    tool_calls json,
    created_at timestamp without time zone NOT NULL,
    outcome character varying,
    realized_pnl_pct double precision,
    closed_at timestamp without time zone,
    model_used character varying(80),
    input_tokens integer DEFAULT 0,
    output_tokens integer DEFAULT 0,
    cost_usd double precision DEFAULT 0,
    doubling_probability_score integer,
    speculative_score integer,
    speculative_components jsonb
);


--
-- Name: ai_opinion_log_id_seq; Type: SEQUENCE; Schema: trading; Owner: -
--

CREATE SEQUENCE trading.ai_opinion_log_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: ai_opinion_log_id_seq; Type: SEQUENCE OWNED BY; Schema: trading; Owner: -
--

ALTER SEQUENCE trading.ai_opinion_log_id_seq OWNED BY trading.ai_opinion_log.id;


--
-- Name: ai_team_runs; Type: TABLE; Schema: trading; Owner: -
--

CREATE TABLE trading.ai_team_runs (
    id integer NOT NULL,
    account_id integer NOT NULL,
    bot_id integer,
    product_id character varying NOT NULL,
    signal_output json,
    bull_output json,
    bear_output json,
    verdict_output json,
    plan_output json,
    final_action character varying DEFAULT 'hold'::character varying NOT NULL,
    created_at timestamp without time zone DEFAULT now()
);


--
-- Name: ai_team_runs_id_seq; Type: SEQUENCE; Schema: trading; Owner: -
--

CREATE SEQUENCE trading.ai_team_runs_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: ai_team_runs_id_seq; Type: SEQUENCE OWNED BY; Schema: trading; Owner: -
--

ALTER SEQUENCE trading.ai_team_runs_id_seq OWNED BY trading.ai_team_runs.id;


--
-- Name: automation_rules; Type: TABLE; Schema: trading; Owner: -
--

CREATE TABLE trading.automation_rules (
    id integer NOT NULL,
    user_id integer NOT NULL,
    account_id integer NOT NULL,
    name character varying NOT NULL,
    description text,
    trigger_type character varying NOT NULL,
    trigger_config json NOT NULL,
    action_type character varying NOT NULL,
    action_config json,
    enabled boolean DEFAULT true,
    last_fired_at timestamp without time zone,
    fire_count integer DEFAULT 0,
    created_at timestamp without time zone DEFAULT now(),
    updated_at timestamp without time zone DEFAULT now()
);


--
-- Name: automation_rules_id_seq; Type: SEQUENCE; Schema: trading; Owner: -
--

CREATE SEQUENCE trading.automation_rules_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: automation_rules_id_seq; Type: SEQUENCE OWNED BY; Schema: trading; Owner: -
--

ALTER SEQUENCE trading.automation_rules_id_seq OWNED BY trading.automation_rules.id;


--
-- Name: blacklisted_coins; Type: TABLE; Schema: trading; Owner: -
--

CREATE TABLE trading.blacklisted_coins (
    id integer NOT NULL,
    user_id integer,
    symbol character varying,
    reason text,
    created_at timestamp without time zone,
    exchange character varying(20)
);


--
-- Name: blacklisted_coins_id_seq; Type: SEQUENCE; Schema: trading; Owner: -
--

CREATE SEQUENCE trading.blacklisted_coins_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: blacklisted_coins_id_seq; Type: SEQUENCE OWNED BY; Schema: trading; Owner: -
--

ALTER SEQUENCE trading.blacklisted_coins_id_seq OWNED BY trading.blacklisted_coins.id;


--
-- Name: bot_products; Type: TABLE; Schema: trading; Owner: -
--

CREATE TABLE trading.bot_products (
    id integer NOT NULL,
    bot_id integer NOT NULL,
    product_id character varying NOT NULL,
    deselected boolean DEFAULT false NOT NULL,
    created_at timestamp without time zone
);


--
-- Name: bot_products_id_seq; Type: SEQUENCE; Schema: trading; Owner: -
--

CREATE SEQUENCE trading.bot_products_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: bot_products_id_seq; Type: SEQUENCE OWNED BY; Schema: trading; Owner: -
--

ALTER SEQUENCE trading.bot_products_id_seq OWNED BY trading.bot_products.id;


--
-- Name: bot_rebalancer_groups; Type: TABLE; Schema: trading; Owner: -
--

CREATE TABLE trading.bot_rebalancer_groups (
    id integer NOT NULL,
    account_id integer NOT NULL,
    base_currency character varying(20) NOT NULL,
    max_total_pct double precision DEFAULT 100.0 NOT NULL,
    overweight_tolerance_pct double precision DEFAULT 5.0 NOT NULL,
    enabled boolean DEFAULT true NOT NULL,
    created_at timestamp without time zone DEFAULT now() NOT NULL,
    adaptive_enabled boolean DEFAULT false NOT NULL,
    deal_exchange_enabled boolean DEFAULT false NOT NULL,
    adaptive_intensity character varying(10) DEFAULT 'medium'::character varying NOT NULL,
    max_floor_pct double precision,
    dynamic_max_enabled boolean DEFAULT false NOT NULL,
    dynamic_max_suggest_only boolean DEFAULT true NOT NULL,
    dm_effective_max_pct double precision,
    dm_stress double precision,
    dm_calm_streak integer,
    dm_state character varying(10),
    dm_computed_at timestamp without time zone
);


--
-- Name: bot_rebalancer_groups_id_seq; Type: SEQUENCE; Schema: trading; Owner: -
--

CREATE SEQUENCE trading.bot_rebalancer_groups_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: bot_rebalancer_groups_id_seq; Type: SEQUENCE OWNED BY; Schema: trading; Owner: -
--

ALTER SEQUENCE trading.bot_rebalancer_groups_id_seq OWNED BY trading.bot_rebalancer_groups.id;


--
-- Name: bot_template_products; Type: TABLE; Schema: trading; Owner: -
--

CREATE TABLE trading.bot_template_products (
    id integer NOT NULL,
    template_id integer NOT NULL,
    product_id character varying NOT NULL,
    created_at timestamp without time zone
);


--
-- Name: bot_template_products_id_seq; Type: SEQUENCE; Schema: trading; Owner: -
--

CREATE SEQUENCE trading.bot_template_products_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: bot_template_products_id_seq; Type: SEQUENCE OWNED BY; Schema: trading; Owner: -
--

ALTER SEQUENCE trading.bot_template_products_id_seq OWNED BY trading.bot_template_products.id;


--
-- Name: bot_templates; Type: TABLE; Schema: trading; Owner: -
--

CREATE TABLE trading.bot_templates (
    id integer NOT NULL,
    user_id integer,
    name character varying,
    description text,
    strategy_type character varying,
    strategy_config json,
    product_ids json,
    split_budget_across_pairs boolean,
    is_default boolean,
    created_at timestamp without time zone,
    updated_at timestamp without time zone
);


--
-- Name: bot_templates_id_seq; Type: SEQUENCE; Schema: trading; Owner: -
--

CREATE SEQUENCE trading.bot_templates_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: bot_templates_id_seq; Type: SEQUENCE OWNED BY; Schema: trading; Owner: -
--

ALTER SEQUENCE trading.bot_templates_id_seq OWNED BY trading.bot_templates.id;


--
-- Name: bots; Type: TABLE; Schema: trading; Owner: -
--

CREATE TABLE trading.bots (
    id integer NOT NULL,
    user_id integer,
    name character varying,
    description text,
    account_id integer,
    exchange_type character varying NOT NULL,
    chain_id integer,
    dex_router character varying,
    wallet_private_key character varying,
    rpc_url character varying,
    wallet_address character varying,
    market_type character varying,
    strategy_type character varying,
    strategy_config json,
    product_id character varying,
    product_ids json,
    split_budget_across_pairs boolean,
    is_active boolean,
    check_interval_seconds integer,
    reserved_btc_balance double precision,
    reserved_usd_balance double precision,
    budget_percentage double precision,
    reserved_usd_for_longs double precision,
    reserved_btc_for_shorts double precision,
    created_at timestamp without time zone,
    updated_at timestamp without time zone,
    last_signal_check timestamp without time zone,
    last_ai_check timestamp without time zone,
    total_running_seconds double precision DEFAULT 0.0,
    last_started_at timestamp without time zone,
    bot_rebalancer_enabled boolean DEFAULT false NOT NULL,
    bot_rebalancer_target_pct double precision DEFAULT 0.0 NOT NULL,
    soft_ceiling_effective_max integer,
    soft_ceiling_dynamic_max integer,
    dynamic_ceiling_recomputed_at timestamp without time zone,
    webhook_token character varying,
    seasonality_paused boolean DEFAULT false NOT NULL,
    link_group_id character varying(64)
);


--
-- Name: bots_id_seq; Type: SEQUENCE; Schema: trading; Owner: -
--

CREATE SEQUENCE trading.bots_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: bots_id_seq; Type: SEQUENCE OWNED BY; Schema: trading; Owner: -
--

ALTER SEQUENCE trading.bots_id_seq OWNED BY trading.bots.id;


--
-- Name: deal_exchange_events; Type: TABLE; Schema: trading; Owner: -
--

CREATE TABLE trading.deal_exchange_events (
    id bigint NOT NULL,
    account_id integer NOT NULL,
    group_id integer NOT NULL,
    cycle_key character varying(128) NOT NULL,
    kind character varying(32) NOT NULL,
    borrower_bot_id integer NOT NULL,
    borrower_points numeric(12,6) NOT NULL,
    borrower_points_frac text,
    dust_after numeric(12,6),
    payload jsonb,
    reverses_event_id bigint,
    created_at timestamp without time zone DEFAULT now() NOT NULL
);


--
-- Name: deal_exchange_events_id_seq; Type: SEQUENCE; Schema: trading; Owner: -
--

CREATE SEQUENCE trading.deal_exchange_events_id_seq
    AS bigint
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: deal_exchange_events_id_seq; Type: SEQUENCE OWNED BY; Schema: trading; Owner: -
--

ALTER SEQUENCE trading.deal_exchange_events_id_seq OWNED BY trading.deal_exchange_events.id;


--
-- Name: deal_exchange_legs; Type: TABLE; Schema: trading; Owner: -
--

CREATE TABLE trading.deal_exchange_legs (
    id bigint NOT NULL,
    event_id bigint NOT NULL,
    lender_bot_id integer NOT NULL,
    slots integer NOT NULL,
    points numeric(12,6) NOT NULL,
    dust_spent numeric(12,6) DEFAULT 0 NOT NULL,
    dust_created numeric(12,6) DEFAULT 0 NOT NULL,
    points_frac text,
    dust_spent_frac text,
    dust_created_frac text,
    created_at timestamp without time zone DEFAULT now() NOT NULL
);


--
-- Name: deal_exchange_legs_id_seq; Type: SEQUENCE; Schema: trading; Owner: -
--

CREATE SEQUENCE trading.deal_exchange_legs_id_seq
    AS bigint
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: deal_exchange_legs_id_seq; Type: SEQUENCE OWNED BY; Schema: trading; Owner: -
--

ALTER SEQUENCE trading.deal_exchange_legs_id_seq OWNED BY trading.deal_exchange_legs.id;


--
-- Name: order_history; Type: TABLE; Schema: trading; Owner: -
--

CREATE TABLE trading.order_history (
    id integer NOT NULL,
    "timestamp" timestamp without time zone NOT NULL,
    bot_id integer,
    position_id integer,
    product_id character varying NOT NULL,
    side character varying NOT NULL,
    order_type character varying NOT NULL,
    trade_type character varying NOT NULL,
    quote_amount double precision NOT NULL,
    base_amount double precision,
    price double precision,
    status character varying NOT NULL,
    order_id character varying,
    error_message text
);


--
-- Name: order_history_id_seq; Type: SEQUENCE; Schema: trading; Owner: -
--

CREATE SEQUENCE trading.order_history_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: order_history_id_seq; Type: SEQUENCE OWNED BY; Schema: trading; Owner: -
--

ALTER SEQUENCE trading.order_history_id_seq OWNED BY trading.order_history.id;


--
-- Name: pending_orders; Type: TABLE; Schema: trading; Owner: -
--

CREATE TABLE trading.pending_orders (
    id integer NOT NULL,
    position_id integer NOT NULL,
    bot_id integer NOT NULL,
    order_id character varying NOT NULL,
    product_id character varying NOT NULL,
    side character varying NOT NULL,
    order_type character varying NOT NULL,
    limit_price double precision NOT NULL,
    quote_amount double precision NOT NULL,
    base_amount double precision,
    trade_type character varying NOT NULL,
    status character varying NOT NULL,
    created_at timestamp without time zone NOT NULL,
    filled_at timestamp without time zone,
    canceled_at timestamp without time zone,
    filled_price double precision,
    filled_quote_amount double precision,
    filled_base_amount double precision,
    fills json,
    remaining_base_amount double precision,
    reserved_amount_quote double precision NOT NULL,
    reserved_amount_base double precision NOT NULL,
    time_in_force character varying NOT NULL,
    end_time timestamp without time zone,
    is_manual boolean NOT NULL,
    is_post_only boolean DEFAULT false,
    reprice_count integer DEFAULT 0
);


--
-- Name: pending_orders_id_seq; Type: SEQUENCE; Schema: trading; Owner: -
--

CREATE SEQUENCE trading.pending_orders_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: pending_orders_id_seq; Type: SEQUENCE OWNED BY; Schema: trading; Owner: -
--

ALTER SEQUENCE trading.pending_orders_id_seq OWNED BY trading.pending_orders.id;


--
-- Name: positions; Type: TABLE; Schema: trading; Owner: -
--

CREATE TABLE trading.positions (
    id integer NOT NULL,
    bot_id integer,
    account_id integer,
    user_id integer,
    user_attempt_number integer,
    user_deal_number integer,
    product_id character varying,
    status character varying,
    opened_at timestamp without time zone,
    closed_at timestamp without time zone,
    direction character varying,
    exchange_type character varying NOT NULL,
    chain_id integer,
    dex_router character varying,
    wallet_address character varying,
    strategy_config_snapshot json,
    initial_quote_balance double precision,
    max_quote_allowed double precision,
    total_quote_spent double precision,
    total_base_acquired double precision,
    average_buy_price double precision,
    entry_price double precision,
    short_entry_price double precision,
    short_average_sell_price double precision,
    short_total_sold_quote double precision,
    short_total_sold_base double precision,
    sell_price double precision,
    total_quote_received double precision,
    profit_quote double precision,
    profit_percentage double precision,
    btc_usd_price_at_open double precision,
    btc_usd_price_at_close double precision,
    profit_usd double precision,
    highest_price_since_tp double precision,
    trailing_tp_active boolean,
    highest_price_since_entry double precision,
    last_error_message character varying,
    last_error_timestamp timestamp without time zone,
    notes text,
    closing_via_limit boolean,
    limit_close_order_id character varying,
    trailing_stop_loss_price double precision,
    trailing_stop_loss_active boolean,
    entry_stop_loss double precision,
    entry_take_profit_target double precision,
    pattern_data text,
    exit_reason character varying,
    product_type character varying,
    leverage integer,
    perps_margin_type character varying,
    liquidation_price double precision,
    funding_fees_total double precision,
    tp_order_id character varying,
    sl_order_id character varying,
    tp_price double precision,
    sl_price double precision,
    unrealized_pnl double precision,
    previous_indicators json,
    entry_fees_quote double precision DEFAULT 0.0 NOT NULL,
    exit_fees_quote double precision DEFAULT 0.0 NOT NULL,
    exit_source character varying(32),
    exit_trigger_reason text,
    exit_process_role character varying(32),
    exit_hostname character varying(255),
    exit_order_id character varying(255),
    tp_condition_armed boolean DEFAULT false,
    execution_override character varying(32) DEFAULT NULL::character varying,
    safety_order_plan jsonb
);


--
-- Name: positions_id_seq; Type: SEQUENCE; Schema: trading; Owner: -
--

CREATE SEQUENCE trading.positions_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: positions_id_seq; Type: SEQUENCE OWNED BY; Schema: trading; Owner: -
--

ALTER SEQUENCE trading.positions_id_seq OWNED BY trading.positions.id;


--
-- Name: signals; Type: TABLE; Schema: trading; Owner: -
--

CREATE TABLE trading.signals (
    id integer NOT NULL,
    position_id integer,
    "timestamp" timestamp without time zone,
    signal_type character varying,
    macd_value double precision,
    macd_signal double precision,
    macd_histogram double precision,
    price double precision,
    action_taken character varying,
    reason text
);


--
-- Name: signals_id_seq; Type: SEQUENCE; Schema: trading; Owner: -
--

CREATE SEQUENCE trading.signals_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: signals_id_seq; Type: SEQUENCE OWNED BY; Schema: trading; Owner: -
--

ALTER SEQUENCE trading.signals_id_seq OWNED BY trading.signals.id;


--
-- Name: soft_block_config; Type: TABLE; Schema: trading; Owner: -
--

CREATE TABLE trading.soft_block_config (
    account_id integer NOT NULL,
    enabled boolean NOT NULL,
    n integer NOT NULL,
    updated_at timestamp without time zone
);


--
-- Name: speculative_weights_proposals; Type: TABLE; Schema: trading; Owner: -
--

CREATE TABLE trading.speculative_weights_proposals (
    id integer NOT NULL,
    user_id integer NOT NULL,
    account_id integer,
    status character varying(20) DEFAULT 'pending'::character varying NOT NULL,
    algorithm character varying(40) NOT NULL,
    sample_size integer NOT NULL,
    overall_win_rate_pct double precision NOT NULL,
    baseline_weights jsonb NOT NULL,
    proposed_weights jsonb NOT NULL,
    divergence_pp double precision,
    reason text,
    created_at timestamp without time zone DEFAULT CURRENT_TIMESTAMP NOT NULL,
    decided_at timestamp without time zone,
    decided_by integer,
    reverted_by_proposal_id integer
);


--
-- Name: speculative_weights_proposals_id_seq; Type: SEQUENCE; Schema: trading; Owner: -
--

CREATE SEQUENCE trading.speculative_weights_proposals_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: speculative_weights_proposals_id_seq; Type: SEQUENCE OWNED BY; Schema: trading; Owner: -
--

ALTER SEQUENCE trading.speculative_weights_proposals_id_seq OWNED BY trading.speculative_weights_proposals.id;


--
-- Name: stream_candle_history; Type: TABLE; Schema: trading; Owner: -
--

CREATE TABLE trading.stream_candle_history (
    exchange character varying DEFAULT 'coinbase'::character varying NOT NULL,
    product_id character varying NOT NULL,
    timeframe character varying NOT NULL,
    start bigint NOT NULL,
    open numeric NOT NULL,
    high numeric NOT NULL,
    low numeric NOT NULL,
    close numeric NOT NULL,
    volume numeric NOT NULL,
    trade_count integer NOT NULL,
    is_synthetic boolean NOT NULL,
    synthetic_count integer NOT NULL,
    synthetic_total integer NOT NULL,
    updated_at timestamp without time zone
);


--
-- Name: trades; Type: TABLE; Schema: trading; Owner: -
--

CREATE TABLE trading.trades (
    id integer NOT NULL,
    position_id integer,
    "timestamp" timestamp without time zone,
    side character varying,
    quote_amount double precision,
    base_amount double precision,
    price double precision,
    trade_type character varying,
    order_id character varying,
    macd_value double precision,
    macd_signal double precision,
    macd_histogram double precision,
    dca_levels integer DEFAULT 1 NOT NULL,
    fee_quote double precision DEFAULT 0.0 NOT NULL,
    trigger_reason text
);


--
-- Name: trades_id_seq; Type: SEQUENCE; Schema: trading; Owner: -
--

CREATE SEQUENCE trading.trades_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: trades_id_seq; Type: SEQUENCE OWNED BY; Schema: trading; Owner: -
--

ALTER SEQUENCE trading.trades_id_seq OWNED BY trading.trades.id;


--
-- Name: account_invitations id; Type: DEFAULT; Schema: auth; Owner: -
--

ALTER TABLE ONLY auth.account_invitations ALTER COLUMN id SET DEFAULT nextval('auth.account_invitations_id_seq'::regclass);


--
-- Name: account_membership_events id; Type: DEFAULT; Schema: auth; Owner: -
--

ALTER TABLE ONLY auth.account_membership_events ALTER COLUMN id SET DEFAULT nextval('auth.account_membership_events_id_seq'::regclass);


--
-- Name: account_memberships id; Type: DEFAULT; Schema: auth; Owner: -
--

ALTER TABLE ONLY auth.account_memberships ALTER COLUMN id SET DEFAULT nextval('auth.account_memberships_id_seq'::regclass);


--
-- Name: active_sessions id; Type: DEFAULT; Schema: auth; Owner: -
--

ALTER TABLE ONLY auth.active_sessions ALTER COLUMN id SET DEFAULT nextval('auth.active_sessions_id_seq'::regclass);


--
-- Name: email_verification_tokens id; Type: DEFAULT; Schema: auth; Owner: -
--

ALTER TABLE ONLY auth.email_verification_tokens ALTER COLUMN id SET DEFAULT nextval('auth.email_verification_tokens_id_seq'::regclass);


--
-- Name: groups id; Type: DEFAULT; Schema: auth; Owner: -
--

ALTER TABLE ONLY auth.groups ALTER COLUMN id SET DEFAULT nextval('auth.groups_id_seq'::regclass);


--
-- Name: permissions id; Type: DEFAULT; Schema: auth; Owner: -
--

ALTER TABLE ONLY auth.permissions ALTER COLUMN id SET DEFAULT nextval('auth.permissions_id_seq'::regclass);


--
-- Name: rate_limit_attempts id; Type: DEFAULT; Schema: auth; Owner: -
--

ALTER TABLE ONLY auth.rate_limit_attempts ALTER COLUMN id SET DEFAULT nextval('auth.rate_limit_attempts_id_seq'::regclass);


--
-- Name: revoked_tokens id; Type: DEFAULT; Schema: auth; Owner: -
--

ALTER TABLE ONLY auth.revoked_tokens ALTER COLUMN id SET DEFAULT nextval('auth.revoked_tokens_id_seq'::regclass);


--
-- Name: roles id; Type: DEFAULT; Schema: auth; Owner: -
--

ALTER TABLE ONLY auth.roles ALTER COLUMN id SET DEFAULT nextval('auth.roles_id_seq'::regclass);


--
-- Name: trusted_devices id; Type: DEFAULT; Schema: auth; Owner: -
--

ALTER TABLE ONLY auth.trusted_devices ALTER COLUMN id SET DEFAULT nextval('auth.trusted_devices_id_seq'::regclass);


--
-- Name: users id; Type: DEFAULT; Schema: auth; Owner: -
--

ALTER TABLE ONLY auth.users ALTER COLUMN id SET DEFAULT nextval('auth.users_id_seq'::regclass);


--
-- Name: ai_provider_credentials id; Type: DEFAULT; Schema: content; Owner: -
--

ALTER TABLE ONLY content.ai_provider_credentials ALTER COLUMN id SET DEFAULT nextval('content.ai_provider_credentials_id_seq'::regclass);


--
-- Name: article_tts id; Type: DEFAULT; Schema: content; Owner: -
--

ALTER TABLE ONLY content.article_tts ALTER COLUMN id SET DEFAULT nextval('content.article_tts_id_seq'::regclass);


--
-- Name: content_sources id; Type: DEFAULT; Schema: content; Owner: -
--

ALTER TABLE ONLY content.content_sources ALTER COLUMN id SET DEFAULT nextval('content.content_sources_id_seq'::regclass);


--
-- Name: news_articles id; Type: DEFAULT; Schema: content; Owner: -
--

ALTER TABLE ONLY content.news_articles ALTER COLUMN id SET DEFAULT nextval('content.news_articles_id_seq'::regclass);


--
-- Name: user_article_tts_history id; Type: DEFAULT; Schema: content; Owner: -
--

ALTER TABLE ONLY content.user_article_tts_history ALTER COLUMN id SET DEFAULT nextval('content.user_article_tts_history_id_seq'::regclass);


--
-- Name: user_content_seen_status id; Type: DEFAULT; Schema: content; Owner: -
--

ALTER TABLE ONLY content.user_content_seen_status ALTER COLUMN id SET DEFAULT nextval('content.user_content_seen_status_id_seq'::regclass);


--
-- Name: user_source_subscriptions id; Type: DEFAULT; Schema: content; Owner: -
--

ALTER TABLE ONLY content.user_source_subscriptions ALTER COLUMN id SET DEFAULT nextval('content.user_source_subscriptions_id_seq'::regclass);


--
-- Name: user_voice_subscriptions id; Type: DEFAULT; Schema: content; Owner: -
--

ALTER TABLE ONLY content.user_voice_subscriptions ALTER COLUMN id SET DEFAULT nextval('content.user_voice_subscriptions_id_seq'::regclass);


--
-- Name: video_articles id; Type: DEFAULT; Schema: content; Owner: -
--

ALTER TABLE ONLY content.video_articles ALTER COLUMN id SET DEFAULT nextval('content.video_articles_id_seq'::regclass);


--
-- Name: account_transfers id; Type: DEFAULT; Schema: reporting; Owner: -
--

ALTER TABLE ONLY reporting.account_transfers ALTER COLUMN id SET DEFAULT nextval('reporting.account_transfers_id_seq'::regclass);


--
-- Name: account_value_snapshots id; Type: DEFAULT; Schema: reporting; Owner: -
--

ALTER TABLE ONLY reporting.account_value_snapshots ALTER COLUMN id SET DEFAULT nextval('reporting.account_value_snapshots_id_seq'::regclass);


--
-- Name: donations id; Type: DEFAULT; Schema: reporting; Owner: -
--

ALTER TABLE ONLY reporting.donations ALTER COLUMN id SET DEFAULT nextval('reporting.donations_id_seq'::regclass);


--
-- Name: expense_items id; Type: DEFAULT; Schema: reporting; Owner: -
--

ALTER TABLE ONLY reporting.expense_items ALTER COLUMN id SET DEFAULT nextval('reporting.expense_items_id_seq'::regclass);


--
-- Name: goal_progress_snapshots id; Type: DEFAULT; Schema: reporting; Owner: -
--

ALTER TABLE ONLY reporting.goal_progress_snapshots ALTER COLUMN id SET DEFAULT nextval('reporting.goal_progress_snapshots_id_seq'::regclass);


--
-- Name: metric_snapshots id; Type: DEFAULT; Schema: reporting; Owner: -
--

ALTER TABLE ONLY reporting.metric_snapshots ALTER COLUMN id SET DEFAULT nextval('reporting.metric_snapshots_id_seq'::regclass);


--
-- Name: prop_firm_equity_snapshots id; Type: DEFAULT; Schema: reporting; Owner: -
--

ALTER TABLE ONLY reporting.prop_firm_equity_snapshots ALTER COLUMN id SET DEFAULT nextval('reporting.prop_firm_equity_snapshots_id_seq'::regclass);


--
-- Name: prop_firm_state id; Type: DEFAULT; Schema: reporting; Owner: -
--

ALTER TABLE ONLY reporting.prop_firm_state ALTER COLUMN id SET DEFAULT nextval('reporting.prop_firm_state_id_seq'::regclass);


--
-- Name: report_goals id; Type: DEFAULT; Schema: reporting; Owner: -
--

ALTER TABLE ONLY reporting.report_goals ALTER COLUMN id SET DEFAULT nextval('reporting.report_goals_id_seq'::regclass);


--
-- Name: report_schedule_goals id; Type: DEFAULT; Schema: reporting; Owner: -
--

ALTER TABLE ONLY reporting.report_schedule_goals ALTER COLUMN id SET DEFAULT nextval('reporting.report_schedule_goals_id_seq'::regclass);


--
-- Name: report_schedules id; Type: DEFAULT; Schema: reporting; Owner: -
--

ALTER TABLE ONLY reporting.report_schedules ALTER COLUMN id SET DEFAULT nextval('reporting.report_schedules_id_seq'::regclass);


--
-- Name: reports id; Type: DEFAULT; Schema: reporting; Owner: -
--

ALTER TABLE ONLY reporting.reports ALTER COLUMN id SET DEFAULT nextval('reporting.reports_id_seq'::regclass);


--
-- Name: blocked_users id; Type: DEFAULT; Schema: social; Owner: -
--

ALTER TABLE ONLY social.blocked_users ALTER COLUMN id SET DEFAULT nextval('social.blocked_users_id_seq'::regclass);


--
-- Name: chat_channel_members id; Type: DEFAULT; Schema: social; Owner: -
--

ALTER TABLE ONLY social.chat_channel_members ALTER COLUMN id SET DEFAULT nextval('social.chat_channel_members_id_seq'::regclass);


--
-- Name: chat_channels id; Type: DEFAULT; Schema: social; Owner: -
--

ALTER TABLE ONLY social.chat_channels ALTER COLUMN id SET DEFAULT nextval('social.chat_channels_id_seq'::regclass);


--
-- Name: chat_message_reactions id; Type: DEFAULT; Schema: social; Owner: -
--

ALTER TABLE ONLY social.chat_message_reactions ALTER COLUMN id SET DEFAULT nextval('social.chat_message_reactions_id_seq'::regclass);


--
-- Name: chat_messages id; Type: DEFAULT; Schema: social; Owner: -
--

ALTER TABLE ONLY social.chat_messages ALTER COLUMN id SET DEFAULT nextval('social.chat_messages_id_seq'::regclass);


--
-- Name: friend_requests id; Type: DEFAULT; Schema: social; Owner: -
--

ALTER TABLE ONLY social.friend_requests ALTER COLUMN id SET DEFAULT nextval('social.friend_requests_id_seq'::regclass);


--
-- Name: friendships id; Type: DEFAULT; Schema: social; Owner: -
--

ALTER TABLE ONLY social.friendships ALTER COLUMN id SET DEFAULT nextval('social.friendships_id_seq'::regclass);


--
-- Name: game_high_scores id; Type: DEFAULT; Schema: social; Owner: -
--

ALTER TABLE ONLY social.game_high_scores ALTER COLUMN id SET DEFAULT nextval('social.game_high_scores_id_seq'::regclass);


--
-- Name: game_history_visibility id; Type: DEFAULT; Schema: social; Owner: -
--

ALTER TABLE ONLY social.game_history_visibility ALTER COLUMN id SET DEFAULT nextval('social.game_history_visibility_id_seq'::regclass);


--
-- Name: game_result_players id; Type: DEFAULT; Schema: social; Owner: -
--

ALTER TABLE ONLY social.game_result_players ALTER COLUMN id SET DEFAULT nextval('social.game_result_players_id_seq'::regclass);


--
-- Name: game_results id; Type: DEFAULT; Schema: social; Owner: -
--

ALTER TABLE ONLY social.game_results ALTER COLUMN id SET DEFAULT nextval('social.game_results_id_seq'::regclass);


--
-- Name: tournament_delete_votes id; Type: DEFAULT; Schema: social; Owner: -
--

ALTER TABLE ONLY social.tournament_delete_votes ALTER COLUMN id SET DEFAULT nextval('social.tournament_delete_votes_id_seq'::regclass);


--
-- Name: tournament_players id; Type: DEFAULT; Schema: social; Owner: -
--

ALTER TABLE ONLY social.tournament_players ALTER COLUMN id SET DEFAULT nextval('social.tournament_players_id_seq'::regclass);


--
-- Name: tournaments id; Type: DEFAULT; Schema: social; Owner: -
--

ALTER TABLE ONLY social.tournaments ALTER COLUMN id SET DEFAULT nextval('social.tournaments_id_seq'::regclass);


--
-- Name: ai_bot_logs id; Type: DEFAULT; Schema: system; Owner: -
--

ALTER TABLE ONLY system.ai_bot_logs ALTER COLUMN id SET DEFAULT nextval('system.ai_bot_logs_id_seq'::regclass);


--
-- Name: alert_rules id; Type: DEFAULT; Schema: system; Owner: -
--

ALTER TABLE ONLY system.alert_rules ALTER COLUMN id SET DEFAULT nextval('system.alert_rules_id_seq'::regclass);


--
-- Name: indicator_logs id; Type: DEFAULT; Schema: system; Owner: -
--

ALTER TABLE ONLY system.indicator_logs ALTER COLUMN id SET DEFAULT nextval('system.indicator_logs_id_seq'::regclass);


--
-- Name: market_data id; Type: DEFAULT; Schema: system; Owner: -
--

ALTER TABLE ONLY system.market_data ALTER COLUMN id SET DEFAULT nextval('system.market_data_id_seq'::regclass);


--
-- Name: scanner_logs id; Type: DEFAULT; Schema: system; Owner: -
--

ALTER TABLE ONLY system.scanner_logs ALTER COLUMN id SET DEFAULT nextval('system.scanner_logs_id_seq'::regclass);


--
-- Name: settings id; Type: DEFAULT; Schema: system; Owner: -
--

ALTER TABLE ONLY system.settings ALTER COLUMN id SET DEFAULT nextval('system.settings_id_seq'::regclass);


--
-- Name: telegram_settings id; Type: DEFAULT; Schema: system; Owner: -
--

ALTER TABLE ONLY system.telegram_settings ALTER COLUMN id SET DEFAULT nextval('system.telegram_settings_id_seq'::regclass);


--
-- Name: accounts id; Type: DEFAULT; Schema: trading; Owner: -
--

ALTER TABLE ONLY trading.accounts ALTER COLUMN id SET DEFAULT nextval('trading.accounts_id_seq'::regclass);


--
-- Name: ai_opinion_log id; Type: DEFAULT; Schema: trading; Owner: -
--

ALTER TABLE ONLY trading.ai_opinion_log ALTER COLUMN id SET DEFAULT nextval('trading.ai_opinion_log_id_seq'::regclass);


--
-- Name: ai_team_runs id; Type: DEFAULT; Schema: trading; Owner: -
--

ALTER TABLE ONLY trading.ai_team_runs ALTER COLUMN id SET DEFAULT nextval('trading.ai_team_runs_id_seq'::regclass);


--
-- Name: automation_rules id; Type: DEFAULT; Schema: trading; Owner: -
--

ALTER TABLE ONLY trading.automation_rules ALTER COLUMN id SET DEFAULT nextval('trading.automation_rules_id_seq'::regclass);


--
-- Name: blacklisted_coins id; Type: DEFAULT; Schema: trading; Owner: -
--

ALTER TABLE ONLY trading.blacklisted_coins ALTER COLUMN id SET DEFAULT nextval('trading.blacklisted_coins_id_seq'::regclass);


--
-- Name: bot_products id; Type: DEFAULT; Schema: trading; Owner: -
--

ALTER TABLE ONLY trading.bot_products ALTER COLUMN id SET DEFAULT nextval('trading.bot_products_id_seq'::regclass);


--
-- Name: bot_rebalancer_groups id; Type: DEFAULT; Schema: trading; Owner: -
--

ALTER TABLE ONLY trading.bot_rebalancer_groups ALTER COLUMN id SET DEFAULT nextval('trading.bot_rebalancer_groups_id_seq'::regclass);


--
-- Name: bot_template_products id; Type: DEFAULT; Schema: trading; Owner: -
--

ALTER TABLE ONLY trading.bot_template_products ALTER COLUMN id SET DEFAULT nextval('trading.bot_template_products_id_seq'::regclass);


--
-- Name: bot_templates id; Type: DEFAULT; Schema: trading; Owner: -
--

ALTER TABLE ONLY trading.bot_templates ALTER COLUMN id SET DEFAULT nextval('trading.bot_templates_id_seq'::regclass);


--
-- Name: bots id; Type: DEFAULT; Schema: trading; Owner: -
--

ALTER TABLE ONLY trading.bots ALTER COLUMN id SET DEFAULT nextval('trading.bots_id_seq'::regclass);


--
-- Name: deal_exchange_events id; Type: DEFAULT; Schema: trading; Owner: -
--

ALTER TABLE ONLY trading.deal_exchange_events ALTER COLUMN id SET DEFAULT nextval('trading.deal_exchange_events_id_seq'::regclass);


--
-- Name: deal_exchange_legs id; Type: DEFAULT; Schema: trading; Owner: -
--

ALTER TABLE ONLY trading.deal_exchange_legs ALTER COLUMN id SET DEFAULT nextval('trading.deal_exchange_legs_id_seq'::regclass);


--
-- Name: order_history id; Type: DEFAULT; Schema: trading; Owner: -
--

ALTER TABLE ONLY trading.order_history ALTER COLUMN id SET DEFAULT nextval('trading.order_history_id_seq'::regclass);


--
-- Name: pending_orders id; Type: DEFAULT; Schema: trading; Owner: -
--

ALTER TABLE ONLY trading.pending_orders ALTER COLUMN id SET DEFAULT nextval('trading.pending_orders_id_seq'::regclass);


--
-- Name: positions id; Type: DEFAULT; Schema: trading; Owner: -
--

ALTER TABLE ONLY trading.positions ALTER COLUMN id SET DEFAULT nextval('trading.positions_id_seq'::regclass);


--
-- Name: signals id; Type: DEFAULT; Schema: trading; Owner: -
--

ALTER TABLE ONLY trading.signals ALTER COLUMN id SET DEFAULT nextval('trading.signals_id_seq'::regclass);


--
-- Name: speculative_weights_proposals id; Type: DEFAULT; Schema: trading; Owner: -
--

ALTER TABLE ONLY trading.speculative_weights_proposals ALTER COLUMN id SET DEFAULT nextval('trading.speculative_weights_proposals_id_seq'::regclass);


--
-- Name: trades id; Type: DEFAULT; Schema: trading; Owner: -
--

ALTER TABLE ONLY trading.trades ALTER COLUMN id SET DEFAULT nextval('trading.trades_id_seq'::regclass);


--
-- Name: account_invitations account_invitations_pkey; Type: CONSTRAINT; Schema: auth; Owner: -
--

ALTER TABLE ONLY auth.account_invitations
    ADD CONSTRAINT account_invitations_pkey PRIMARY KEY (id);


--
-- Name: account_membership_events account_membership_events_pkey; Type: CONSTRAINT; Schema: auth; Owner: -
--

ALTER TABLE ONLY auth.account_membership_events
    ADD CONSTRAINT account_membership_events_pkey PRIMARY KEY (id);


--
-- Name: account_memberships account_memberships_pkey; Type: CONSTRAINT; Schema: auth; Owner: -
--

ALTER TABLE ONLY auth.account_memberships
    ADD CONSTRAINT account_memberships_pkey PRIMARY KEY (id);


--
-- Name: active_sessions active_sessions_pkey; Type: CONSTRAINT; Schema: auth; Owner: -
--

ALTER TABLE ONLY auth.active_sessions
    ADD CONSTRAINT active_sessions_pkey PRIMARY KEY (id);


--
-- Name: email_verification_tokens email_verification_tokens_pkey; Type: CONSTRAINT; Schema: auth; Owner: -
--

ALTER TABLE ONLY auth.email_verification_tokens
    ADD CONSTRAINT email_verification_tokens_pkey PRIMARY KEY (id);


--
-- Name: group_roles group_roles_pkey; Type: CONSTRAINT; Schema: auth; Owner: -
--

ALTER TABLE ONLY auth.group_roles
    ADD CONSTRAINT group_roles_pkey PRIMARY KEY (group_id, role_id);


--
-- Name: groups groups_name_key; Type: CONSTRAINT; Schema: auth; Owner: -
--

ALTER TABLE ONLY auth.groups
    ADD CONSTRAINT groups_name_key UNIQUE (name);


--
-- Name: groups groups_pkey; Type: CONSTRAINT; Schema: auth; Owner: -
--

ALTER TABLE ONLY auth.groups
    ADD CONSTRAINT groups_pkey PRIMARY KEY (id);


--
-- Name: permissions permissions_name_key; Type: CONSTRAINT; Schema: auth; Owner: -
--

ALTER TABLE ONLY auth.permissions
    ADD CONSTRAINT permissions_name_key UNIQUE (name);


--
-- Name: permissions permissions_pkey; Type: CONSTRAINT; Schema: auth; Owner: -
--

ALTER TABLE ONLY auth.permissions
    ADD CONSTRAINT permissions_pkey PRIMARY KEY (id);


--
-- Name: rate_limit_attempts rate_limit_attempts_pkey; Type: CONSTRAINT; Schema: auth; Owner: -
--

ALTER TABLE ONLY auth.rate_limit_attempts
    ADD CONSTRAINT rate_limit_attempts_pkey PRIMARY KEY (id);


--
-- Name: revoked_tokens revoked_tokens_pkey; Type: CONSTRAINT; Schema: auth; Owner: -
--

ALTER TABLE ONLY auth.revoked_tokens
    ADD CONSTRAINT revoked_tokens_pkey PRIMARY KEY (id);


--
-- Name: role_permissions role_permissions_pkey; Type: CONSTRAINT; Schema: auth; Owner: -
--

ALTER TABLE ONLY auth.role_permissions
    ADD CONSTRAINT role_permissions_pkey PRIMARY KEY (role_id, permission_id);


--
-- Name: roles roles_name_key; Type: CONSTRAINT; Schema: auth; Owner: -
--

ALTER TABLE ONLY auth.roles
    ADD CONSTRAINT roles_name_key UNIQUE (name);


--
-- Name: roles roles_pkey; Type: CONSTRAINT; Schema: auth; Owner: -
--

ALTER TABLE ONLY auth.roles
    ADD CONSTRAINT roles_pkey PRIMARY KEY (id);


--
-- Name: trusted_devices trusted_devices_pkey; Type: CONSTRAINT; Schema: auth; Owner: -
--

ALTER TABLE ONLY auth.trusted_devices
    ADD CONSTRAINT trusted_devices_pkey PRIMARY KEY (id);


--
-- Name: user_groups user_groups_pkey; Type: CONSTRAINT; Schema: auth; Owner: -
--

ALTER TABLE ONLY auth.user_groups
    ADD CONSTRAINT user_groups_pkey PRIMARY KEY (user_id, group_id);


--
-- Name: users users_pkey; Type: CONSTRAINT; Schema: auth; Owner: -
--

ALTER TABLE ONLY auth.users
    ADD CONSTRAINT users_pkey PRIMARY KEY (id);


--
-- Name: ai_provider_credentials ai_provider_credentials_pkey; Type: CONSTRAINT; Schema: content; Owner: -
--

ALTER TABLE ONLY content.ai_provider_credentials
    ADD CONSTRAINT ai_provider_credentials_pkey PRIMARY KEY (id);


--
-- Name: article_tts article_tts_pkey; Type: CONSTRAINT; Schema: content; Owner: -
--

ALTER TABLE ONLY content.article_tts
    ADD CONSTRAINT article_tts_pkey PRIMARY KEY (id);


--
-- Name: content_sources content_sources_pkey; Type: CONSTRAINT; Schema: content; Owner: -
--

ALTER TABLE ONLY content.content_sources
    ADD CONSTRAINT content_sources_pkey PRIMARY KEY (id);


--
-- Name: content_sources content_sources_source_key_key; Type: CONSTRAINT; Schema: content; Owner: -
--

ALTER TABLE ONLY content.content_sources
    ADD CONSTRAINT content_sources_source_key_key UNIQUE (source_key);


--
-- Name: news_articles news_articles_pkey; Type: CONSTRAINT; Schema: content; Owner: -
--

ALTER TABLE ONLY content.news_articles
    ADD CONSTRAINT news_articles_pkey PRIMARY KEY (id);


--
-- Name: article_tts uq_article_voice; Type: CONSTRAINT; Schema: content; Owner: -
--

ALTER TABLE ONLY content.article_tts
    ADD CONSTRAINT uq_article_voice UNIQUE (article_id, voice_id);


--
-- Name: user_article_tts_history uq_user_article_tts; Type: CONSTRAINT; Schema: content; Owner: -
--

ALTER TABLE ONLY content.user_article_tts_history
    ADD CONSTRAINT uq_user_article_tts UNIQUE (user_id, article_id);


--
-- Name: user_content_seen_status uq_user_content_seen; Type: CONSTRAINT; Schema: content; Owner: -
--

ALTER TABLE ONLY content.user_content_seen_status
    ADD CONSTRAINT uq_user_content_seen UNIQUE (user_id, content_type, content_id);


--
-- Name: user_source_subscriptions uq_user_source; Type: CONSTRAINT; Schema: content; Owner: -
--

ALTER TABLE ONLY content.user_source_subscriptions
    ADD CONSTRAINT uq_user_source UNIQUE (user_id, source_id);


--
-- Name: user_voice_subscriptions uq_user_voice; Type: CONSTRAINT; Schema: content; Owner: -
--

ALTER TABLE ONLY content.user_voice_subscriptions
    ADD CONSTRAINT uq_user_voice UNIQUE (user_id, voice_id);


--
-- Name: user_article_tts_history user_article_tts_history_pkey; Type: CONSTRAINT; Schema: content; Owner: -
--

ALTER TABLE ONLY content.user_article_tts_history
    ADD CONSTRAINT user_article_tts_history_pkey PRIMARY KEY (id);


--
-- Name: user_content_seen_status user_content_seen_status_pkey; Type: CONSTRAINT; Schema: content; Owner: -
--

ALTER TABLE ONLY content.user_content_seen_status
    ADD CONSTRAINT user_content_seen_status_pkey PRIMARY KEY (id);


--
-- Name: user_source_subscriptions user_source_subscriptions_pkey; Type: CONSTRAINT; Schema: content; Owner: -
--

ALTER TABLE ONLY content.user_source_subscriptions
    ADD CONSTRAINT user_source_subscriptions_pkey PRIMARY KEY (id);


--
-- Name: user_voice_subscriptions user_voice_subscriptions_pkey; Type: CONSTRAINT; Schema: content; Owner: -
--

ALTER TABLE ONLY content.user_voice_subscriptions
    ADD CONSTRAINT user_voice_subscriptions_pkey PRIMARY KEY (id);


--
-- Name: video_articles video_articles_pkey; Type: CONSTRAINT; Schema: content; Owner: -
--

ALTER TABLE ONLY content.video_articles
    ADD CONSTRAINT video_articles_pkey PRIMARY KEY (id);


--
-- Name: account_transfers account_transfers_external_id_key; Type: CONSTRAINT; Schema: reporting; Owner: -
--

ALTER TABLE ONLY reporting.account_transfers
    ADD CONSTRAINT account_transfers_external_id_key UNIQUE (external_id);


--
-- Name: account_transfers account_transfers_pkey; Type: CONSTRAINT; Schema: reporting; Owner: -
--

ALTER TABLE ONLY reporting.account_transfers
    ADD CONSTRAINT account_transfers_pkey PRIMARY KEY (id);


--
-- Name: account_value_snapshots account_value_snapshots_pkey; Type: CONSTRAINT; Schema: reporting; Owner: -
--

ALTER TABLE ONLY reporting.account_value_snapshots
    ADD CONSTRAINT account_value_snapshots_pkey PRIMARY KEY (id);


--
-- Name: donations donations_pkey; Type: CONSTRAINT; Schema: reporting; Owner: -
--

ALTER TABLE ONLY reporting.donations
    ADD CONSTRAINT donations_pkey PRIMARY KEY (id);


--
-- Name: expense_items expense_items_pkey; Type: CONSTRAINT; Schema: reporting; Owner: -
--

ALTER TABLE ONLY reporting.expense_items
    ADD CONSTRAINT expense_items_pkey PRIMARY KEY (id);


--
-- Name: goal_progress_snapshots goal_progress_snapshots_pkey; Type: CONSTRAINT; Schema: reporting; Owner: -
--

ALTER TABLE ONLY reporting.goal_progress_snapshots
    ADD CONSTRAINT goal_progress_snapshots_pkey PRIMARY KEY (id);


--
-- Name: metric_snapshots metric_snapshots_pkey; Type: CONSTRAINT; Schema: reporting; Owner: -
--

ALTER TABLE ONLY reporting.metric_snapshots
    ADD CONSTRAINT metric_snapshots_pkey PRIMARY KEY (id);


--
-- Name: prop_firm_equity_snapshots prop_firm_equity_snapshots_pkey; Type: CONSTRAINT; Schema: reporting; Owner: -
--

ALTER TABLE ONLY reporting.prop_firm_equity_snapshots
    ADD CONSTRAINT prop_firm_equity_snapshots_pkey PRIMARY KEY (id);


--
-- Name: prop_firm_state prop_firm_state_pkey; Type: CONSTRAINT; Schema: reporting; Owner: -
--

ALTER TABLE ONLY reporting.prop_firm_state
    ADD CONSTRAINT prop_firm_state_pkey PRIMARY KEY (id);


--
-- Name: report_goals report_goals_pkey; Type: CONSTRAINT; Schema: reporting; Owner: -
--

ALTER TABLE ONLY reporting.report_goals
    ADD CONSTRAINT report_goals_pkey PRIMARY KEY (id);


--
-- Name: report_schedule_goals report_schedule_goals_pkey; Type: CONSTRAINT; Schema: reporting; Owner: -
--

ALTER TABLE ONLY reporting.report_schedule_goals
    ADD CONSTRAINT report_schedule_goals_pkey PRIMARY KEY (id);


--
-- Name: report_schedules report_schedules_pkey; Type: CONSTRAINT; Schema: reporting; Owner: -
--

ALTER TABLE ONLY reporting.report_schedules
    ADD CONSTRAINT report_schedules_pkey PRIMARY KEY (id);


--
-- Name: reports reports_pkey; Type: CONSTRAINT; Schema: reporting; Owner: -
--

ALTER TABLE ONLY reporting.reports
    ADD CONSTRAINT reports_pkey PRIMARY KEY (id);


--
-- Name: account_value_snapshots uq_account_snapshot_date; Type: CONSTRAINT; Schema: reporting; Owner: -
--

ALTER TABLE ONLY reporting.account_value_snapshots
    ADD CONSTRAINT uq_account_snapshot_date UNIQUE (account_id, snapshot_date);


--
-- Name: goal_progress_snapshots uq_goal_snapshot_date; Type: CONSTRAINT; Schema: reporting; Owner: -
--

ALTER TABLE ONLY reporting.goal_progress_snapshots
    ADD CONSTRAINT uq_goal_snapshot_date UNIQUE (goal_id, snapshot_date);


--
-- Name: report_schedule_goals uq_schedule_goal; Type: CONSTRAINT; Schema: reporting; Owner: -
--

ALTER TABLE ONLY reporting.report_schedule_goals
    ADD CONSTRAINT uq_schedule_goal UNIQUE (schedule_id, goal_id);


--
-- Name: blocked_users blocked_users_pkey; Type: CONSTRAINT; Schema: social; Owner: -
--

ALTER TABLE ONLY social.blocked_users
    ADD CONSTRAINT blocked_users_pkey PRIMARY KEY (id);


--
-- Name: chat_channel_members chat_channel_members_pkey; Type: CONSTRAINT; Schema: social; Owner: -
--

ALTER TABLE ONLY social.chat_channel_members
    ADD CONSTRAINT chat_channel_members_pkey PRIMARY KEY (id);


--
-- Name: chat_channels chat_channels_pkey; Type: CONSTRAINT; Schema: social; Owner: -
--

ALTER TABLE ONLY social.chat_channels
    ADD CONSTRAINT chat_channels_pkey PRIMARY KEY (id);


--
-- Name: chat_message_reactions chat_message_reactions_pkey; Type: CONSTRAINT; Schema: social; Owner: -
--

ALTER TABLE ONLY social.chat_message_reactions
    ADD CONSTRAINT chat_message_reactions_pkey PRIMARY KEY (id);


--
-- Name: chat_messages chat_messages_pkey; Type: CONSTRAINT; Schema: social; Owner: -
--

ALTER TABLE ONLY social.chat_messages
    ADD CONSTRAINT chat_messages_pkey PRIMARY KEY (id);


--
-- Name: friend_requests friend_requests_pkey; Type: CONSTRAINT; Schema: social; Owner: -
--

ALTER TABLE ONLY social.friend_requests
    ADD CONSTRAINT friend_requests_pkey PRIMARY KEY (id);


--
-- Name: friendships friendships_pkey; Type: CONSTRAINT; Schema: social; Owner: -
--

ALTER TABLE ONLY social.friendships
    ADD CONSTRAINT friendships_pkey PRIMARY KEY (id);


--
-- Name: game_high_scores game_high_scores_pkey; Type: CONSTRAINT; Schema: social; Owner: -
--

ALTER TABLE ONLY social.game_high_scores
    ADD CONSTRAINT game_high_scores_pkey PRIMARY KEY (id);


--
-- Name: game_history_visibility game_history_visibility_pkey; Type: CONSTRAINT; Schema: social; Owner: -
--

ALTER TABLE ONLY social.game_history_visibility
    ADD CONSTRAINT game_history_visibility_pkey PRIMARY KEY (id);


--
-- Name: game_history_visibility game_history_visibility_user_id_key; Type: CONSTRAINT; Schema: social; Owner: -
--

ALTER TABLE ONLY social.game_history_visibility
    ADD CONSTRAINT game_history_visibility_user_id_key UNIQUE (user_id);


--
-- Name: game_result_players game_result_players_pkey; Type: CONSTRAINT; Schema: social; Owner: -
--

ALTER TABLE ONLY social.game_result_players
    ADD CONSTRAINT game_result_players_pkey PRIMARY KEY (id);


--
-- Name: game_results game_results_pkey; Type: CONSTRAINT; Schema: social; Owner: -
--

ALTER TABLE ONLY social.game_results
    ADD CONSTRAINT game_results_pkey PRIMARY KEY (id);


--
-- Name: tournament_delete_votes tournament_delete_votes_pkey; Type: CONSTRAINT; Schema: social; Owner: -
--

ALTER TABLE ONLY social.tournament_delete_votes
    ADD CONSTRAINT tournament_delete_votes_pkey PRIMARY KEY (id);


--
-- Name: tournament_players tournament_players_pkey; Type: CONSTRAINT; Schema: social; Owner: -
--

ALTER TABLE ONLY social.tournament_players
    ADD CONSTRAINT tournament_players_pkey PRIMARY KEY (id);


--
-- Name: tournaments tournaments_pkey; Type: CONSTRAINT; Schema: social; Owner: -
--

ALTER TABLE ONLY social.tournaments
    ADD CONSTRAINT tournaments_pkey PRIMARY KEY (id);


--
-- Name: blocked_users uq_blocked_user; Type: CONSTRAINT; Schema: social; Owner: -
--

ALTER TABLE ONLY social.blocked_users
    ADD CONSTRAINT uq_blocked_user UNIQUE (blocker_id, blocked_id);


--
-- Name: chat_channel_members uq_chat_channel_member; Type: CONSTRAINT; Schema: social; Owner: -
--

ALTER TABLE ONLY social.chat_channel_members
    ADD CONSTRAINT uq_chat_channel_member UNIQUE (channel_id, user_id);


--
-- Name: chat_message_reactions uq_chat_reaction; Type: CONSTRAINT; Schema: social; Owner: -
--

ALTER TABLE ONLY social.chat_message_reactions
    ADD CONSTRAINT uq_chat_reaction UNIQUE (message_id, user_id, emoji);


--
-- Name: friend_requests uq_friend_request; Type: CONSTRAINT; Schema: social; Owner: -
--

ALTER TABLE ONLY social.friend_requests
    ADD CONSTRAINT uq_friend_request UNIQUE (from_user_id, to_user_id);


--
-- Name: friendships uq_friendship; Type: CONSTRAINT; Schema: social; Owner: -
--

ALTER TABLE ONLY social.friendships
    ADD CONSTRAINT uq_friendship UNIQUE (user_id, friend_id);


--
-- Name: tournament_delete_votes uq_tournament_delete_vote; Type: CONSTRAINT; Schema: social; Owner: -
--

ALTER TABLE ONLY social.tournament_delete_votes
    ADD CONSTRAINT uq_tournament_delete_vote UNIQUE (tournament_id, user_id);


--
-- Name: tournament_players uq_tournament_player; Type: CONSTRAINT; Schema: social; Owner: -
--

ALTER TABLE ONLY social.tournament_players
    ADD CONSTRAINT uq_tournament_player UNIQUE (tournament_id, user_id);


--
-- Name: ai_bot_logs ai_bot_logs_pkey; Type: CONSTRAINT; Schema: system; Owner: -
--

ALTER TABLE ONLY system.ai_bot_logs
    ADD CONSTRAINT ai_bot_logs_pkey PRIMARY KEY (id);


--
-- Name: alert_rules alert_rules_pkey; Type: CONSTRAINT; Schema: system; Owner: -
--

ALTER TABLE ONLY system.alert_rules
    ADD CONSTRAINT alert_rules_pkey PRIMARY KEY (id);


--
-- Name: indicator_logs indicator_logs_pkey; Type: CONSTRAINT; Schema: system; Owner: -
--

ALTER TABLE ONLY system.indicator_logs
    ADD CONSTRAINT indicator_logs_pkey PRIMARY KEY (id);


--
-- Name: market_data market_data_pkey; Type: CONSTRAINT; Schema: system; Owner: -
--

ALTER TABLE ONLY system.market_data
    ADD CONSTRAINT market_data_pkey PRIMARY KEY (id);


--
-- Name: scanner_logs scanner_logs_pkey; Type: CONSTRAINT; Schema: system; Owner: -
--

ALTER TABLE ONLY system.scanner_logs
    ADD CONSTRAINT scanner_logs_pkey PRIMARY KEY (id);


--
-- Name: schema_migrations schema_migrations_pkey; Type: CONSTRAINT; Schema: system; Owner: -
--

ALTER TABLE ONLY system.schema_migrations
    ADD CONSTRAINT schema_migrations_pkey PRIMARY KEY (name);


--
-- Name: settings settings_pkey; Type: CONSTRAINT; Schema: system; Owner: -
--

ALTER TABLE ONLY system.settings
    ADD CONSTRAINT settings_pkey PRIMARY KEY (id);


--
-- Name: telegram_settings telegram_settings_pkey; Type: CONSTRAINT; Schema: system; Owner: -
--

ALTER TABLE ONLY system.telegram_settings
    ADD CONSTRAINT telegram_settings_pkey PRIMARY KEY (id);


--
-- Name: telegram_settings uq_telegram_settings_user; Type: CONSTRAINT; Schema: system; Owner: -
--

ALTER TABLE ONLY system.telegram_settings
    ADD CONSTRAINT uq_telegram_settings_user UNIQUE (user_id);


--
-- Name: accounts accounts_pkey; Type: CONSTRAINT; Schema: trading; Owner: -
--

ALTER TABLE ONLY trading.accounts
    ADD CONSTRAINT accounts_pkey PRIMARY KEY (id);


--
-- Name: ai_opinion_log ai_opinion_log_pkey; Type: CONSTRAINT; Schema: trading; Owner: -
--

ALTER TABLE ONLY trading.ai_opinion_log
    ADD CONSTRAINT ai_opinion_log_pkey PRIMARY KEY (id);


--
-- Name: ai_team_runs ai_team_runs_pkey; Type: CONSTRAINT; Schema: trading; Owner: -
--

ALTER TABLE ONLY trading.ai_team_runs
    ADD CONSTRAINT ai_team_runs_pkey PRIMARY KEY (id);


--
-- Name: automation_rules automation_rules_pkey; Type: CONSTRAINT; Schema: trading; Owner: -
--

ALTER TABLE ONLY trading.automation_rules
    ADD CONSTRAINT automation_rules_pkey PRIMARY KEY (id);


--
-- Name: blacklisted_coins blacklisted_coins_pkey; Type: CONSTRAINT; Schema: trading; Owner: -
--

ALTER TABLE ONLY trading.blacklisted_coins
    ADD CONSTRAINT blacklisted_coins_pkey PRIMARY KEY (id);


--
-- Name: bot_products bot_products_pkey; Type: CONSTRAINT; Schema: trading; Owner: -
--

ALTER TABLE ONLY trading.bot_products
    ADD CONSTRAINT bot_products_pkey PRIMARY KEY (id);


--
-- Name: bot_rebalancer_groups bot_rebalancer_groups_pkey; Type: CONSTRAINT; Schema: trading; Owner: -
--

ALTER TABLE ONLY trading.bot_rebalancer_groups
    ADD CONSTRAINT bot_rebalancer_groups_pkey PRIMARY KEY (id);


--
-- Name: bot_template_products bot_template_products_pkey; Type: CONSTRAINT; Schema: trading; Owner: -
--

ALTER TABLE ONLY trading.bot_template_products
    ADD CONSTRAINT bot_template_products_pkey PRIMARY KEY (id);


--
-- Name: bot_templates bot_templates_pkey; Type: CONSTRAINT; Schema: trading; Owner: -
--

ALTER TABLE ONLY trading.bot_templates
    ADD CONSTRAINT bot_templates_pkey PRIMARY KEY (id);


--
-- Name: bots bots_pkey; Type: CONSTRAINT; Schema: trading; Owner: -
--

ALTER TABLE ONLY trading.bots
    ADD CONSTRAINT bots_pkey PRIMARY KEY (id);


--
-- Name: bots bots_user_id_name_key; Type: CONSTRAINT; Schema: trading; Owner: -
--

ALTER TABLE ONLY trading.bots
    ADD CONSTRAINT bots_user_id_name_key UNIQUE (user_id, name);


--
-- Name: deal_exchange_events deal_exchange_events_pkey; Type: CONSTRAINT; Schema: trading; Owner: -
--

ALTER TABLE ONLY trading.deal_exchange_events
    ADD CONSTRAINT deal_exchange_events_pkey PRIMARY KEY (id);


--
-- Name: deal_exchange_legs deal_exchange_legs_pkey; Type: CONSTRAINT; Schema: trading; Owner: -
--

ALTER TABLE ONLY trading.deal_exchange_legs
    ADD CONSTRAINT deal_exchange_legs_pkey PRIMARY KEY (id);


--
-- Name: order_history order_history_pkey; Type: CONSTRAINT; Schema: trading; Owner: -
--

ALTER TABLE ONLY trading.order_history
    ADD CONSTRAINT order_history_pkey PRIMARY KEY (id);


--
-- Name: pending_orders pending_orders_pkey; Type: CONSTRAINT; Schema: trading; Owner: -
--

ALTER TABLE ONLY trading.pending_orders
    ADD CONSTRAINT pending_orders_pkey PRIMARY KEY (id);


--
-- Name: positions positions_pkey; Type: CONSTRAINT; Schema: trading; Owner: -
--

ALTER TABLE ONLY trading.positions
    ADD CONSTRAINT positions_pkey PRIMARY KEY (id);


--
-- Name: signals signals_pkey; Type: CONSTRAINT; Schema: trading; Owner: -
--

ALTER TABLE ONLY trading.signals
    ADD CONSTRAINT signals_pkey PRIMARY KEY (id);


--
-- Name: soft_block_config soft_block_config_pkey; Type: CONSTRAINT; Schema: trading; Owner: -
--

ALTER TABLE ONLY trading.soft_block_config
    ADD CONSTRAINT soft_block_config_pkey PRIMARY KEY (account_id);


--
-- Name: speculative_weights_proposals speculative_weights_proposals_pkey; Type: CONSTRAINT; Schema: trading; Owner: -
--

ALTER TABLE ONLY trading.speculative_weights_proposals
    ADD CONSTRAINT speculative_weights_proposals_pkey PRIMARY KEY (id);


--
-- Name: stream_candle_history stream_candle_history_pkey; Type: CONSTRAINT; Schema: trading; Owner: -
--

ALTER TABLE ONLY trading.stream_candle_history
    ADD CONSTRAINT stream_candle_history_pkey PRIMARY KEY (exchange, product_id, timeframe, start);


--
-- Name: trades trades_pkey; Type: CONSTRAINT; Schema: trading; Owner: -
--

ALTER TABLE ONLY trading.trades
    ADD CONSTRAINT trades_pkey PRIMARY KEY (id);


--
-- Name: bot_products uq_bot_product; Type: CONSTRAINT; Schema: trading; Owner: -
--

ALTER TABLE ONLY trading.bot_products
    ADD CONSTRAINT uq_bot_product UNIQUE (bot_id, product_id);


--
-- Name: bot_rebalancer_groups uq_rebalancer_group; Type: CONSTRAINT; Schema: trading; Owner: -
--

ALTER TABLE ONLY trading.bot_rebalancer_groups
    ADD CONSTRAINT uq_rebalancer_group UNIQUE (account_id, base_currency);


--
-- Name: bot_template_products uq_template_product; Type: CONSTRAINT; Schema: trading; Owner: -
--

ALTER TABLE ONLY trading.bot_template_products
    ADD CONSTRAINT uq_template_product UNIQUE (template_id, product_id);


--
-- Name: deal_exchange_events uq_deal_exchange_events_cycle_key; Type: CONSTRAINT; Schema: trading; Owner: -
--

ALTER TABLE ONLY trading.deal_exchange_events
    ADD CONSTRAINT uq_deal_exchange_events_cycle_key UNIQUE (account_id, group_id, cycle_key);


--
-- Name: ix_active_sessions_id; Type: INDEX; Schema: auth; Owner: -
--

CREATE INDEX ix_active_sessions_id ON auth.active_sessions USING btree (id);


--
-- Name: ix_active_sessions_is_active; Type: INDEX; Schema: auth; Owner: -
--

CREATE INDEX ix_active_sessions_is_active ON auth.active_sessions USING btree (is_active);


--
-- Name: ix_active_sessions_session_id; Type: INDEX; Schema: auth; Owner: -
--

CREATE UNIQUE INDEX ix_active_sessions_session_id ON auth.active_sessions USING btree (session_id);


--
-- Name: ix_active_sessions_user_id; Type: INDEX; Schema: auth; Owner: -
--

CREATE INDEX ix_active_sessions_user_id ON auth.active_sessions USING btree (user_id);


--
-- Name: ix_auth_account_invitations_account_id; Type: INDEX; Schema: auth; Owner: -
--

CREATE INDEX ix_auth_account_invitations_account_id ON auth.account_invitations USING btree (account_id);


--
-- Name: ix_auth_account_invitations_invited_email; Type: INDEX; Schema: auth; Owner: -
--

CREATE INDEX ix_auth_account_invitations_invited_email ON auth.account_invitations USING btree (invited_email);


--
-- Name: ix_auth_account_invitations_token; Type: INDEX; Schema: auth; Owner: -
--

CREATE UNIQUE INDEX ix_auth_account_invitations_token ON auth.account_invitations USING btree (token);


--
-- Name: ix_auth_account_membership_events_account_id; Type: INDEX; Schema: auth; Owner: -
--

CREATE INDEX ix_auth_account_membership_events_account_id ON auth.account_membership_events USING btree (account_id);


--
-- Name: ix_auth_account_memberships_account_id; Type: INDEX; Schema: auth; Owner: -
--

CREATE INDEX ix_auth_account_memberships_account_id ON auth.account_memberships USING btree (account_id);


--
-- Name: ix_auth_account_memberships_user_id; Type: INDEX; Schema: auth; Owner: -
--

CREATE INDEX ix_auth_account_memberships_user_id ON auth.account_memberships USING btree (user_id);


--
-- Name: ix_email_verification_tokens_id; Type: INDEX; Schema: auth; Owner: -
--

CREATE INDEX ix_email_verification_tokens_id ON auth.email_verification_tokens USING btree (id);


--
-- Name: ix_email_verification_tokens_token; Type: INDEX; Schema: auth; Owner: -
--

CREATE UNIQUE INDEX ix_email_verification_tokens_token ON auth.email_verification_tokens USING btree (token);


--
-- Name: ix_email_verification_tokens_user_id; Type: INDEX; Schema: auth; Owner: -
--

CREATE INDEX ix_email_verification_tokens_user_id ON auth.email_verification_tokens USING btree (user_id);


--
-- Name: ix_groups_id; Type: INDEX; Schema: auth; Owner: -
--

CREATE INDEX ix_groups_id ON auth.groups USING btree (id);


--
-- Name: ix_permissions_id; Type: INDEX; Schema: auth; Owner: -
--

CREATE INDEX ix_permissions_id ON auth.permissions USING btree (id);


--
-- Name: ix_rate_limit_attempts_cat_key_at; Type: INDEX; Schema: auth; Owner: -
--

CREATE INDEX ix_rate_limit_attempts_cat_key_at ON auth.rate_limit_attempts USING btree (category, key, attempted_at);


--
-- Name: ix_rate_limit_attempts_category; Type: INDEX; Schema: auth; Owner: -
--

CREATE INDEX ix_rate_limit_attempts_category ON auth.rate_limit_attempts USING btree (category);


--
-- Name: ix_rate_limit_attempts_id; Type: INDEX; Schema: auth; Owner: -
--

CREATE INDEX ix_rate_limit_attempts_id ON auth.rate_limit_attempts USING btree (id);


--
-- Name: ix_rate_limit_attempts_key; Type: INDEX; Schema: auth; Owner: -
--

CREATE INDEX ix_rate_limit_attempts_key ON auth.rate_limit_attempts USING btree (key);


--
-- Name: ix_revoked_tokens_id; Type: INDEX; Schema: auth; Owner: -
--

CREATE INDEX ix_revoked_tokens_id ON auth.revoked_tokens USING btree (id);


--
-- Name: ix_revoked_tokens_jti; Type: INDEX; Schema: auth; Owner: -
--

CREATE UNIQUE INDEX ix_revoked_tokens_jti ON auth.revoked_tokens USING btree (jti);


--
-- Name: ix_revoked_tokens_user_id; Type: INDEX; Schema: auth; Owner: -
--

CREATE INDEX ix_revoked_tokens_user_id ON auth.revoked_tokens USING btree (user_id);


--
-- Name: ix_roles_id; Type: INDEX; Schema: auth; Owner: -
--

CREATE INDEX ix_roles_id ON auth.roles USING btree (id);


--
-- Name: ix_trusted_devices_device_id; Type: INDEX; Schema: auth; Owner: -
--

CREATE UNIQUE INDEX ix_trusted_devices_device_id ON auth.trusted_devices USING btree (device_id);


--
-- Name: ix_trusted_devices_id; Type: INDEX; Schema: auth; Owner: -
--

CREATE INDEX ix_trusted_devices_id ON auth.trusted_devices USING btree (id);


--
-- Name: ix_trusted_devices_user_id; Type: INDEX; Schema: auth; Owner: -
--

CREATE INDEX ix_trusted_devices_user_id ON auth.trusted_devices USING btree (user_id);


--
-- Name: ix_users_email; Type: INDEX; Schema: auth; Owner: -
--

CREATE UNIQUE INDEX ix_users_email ON auth.users USING btree (email);


--
-- Name: ix_users_id; Type: INDEX; Schema: auth; Owner: -
--

CREATE INDEX ix_users_id ON auth.users USING btree (id);


--
-- Name: uq_users_display_name_lower; Type: INDEX; Schema: auth; Owner: -
--

CREATE UNIQUE INDEX uq_users_display_name_lower ON auth.users USING btree (lower((display_name)::text));


--
-- Name: ix_ai_provider_credentials_id; Type: INDEX; Schema: content; Owner: -
--

CREATE INDEX ix_ai_provider_credentials_id ON content.ai_provider_credentials USING btree (id);


--
-- Name: ix_ai_provider_credentials_provider; Type: INDEX; Schema: content; Owner: -
--

CREATE INDEX ix_ai_provider_credentials_provider ON content.ai_provider_credentials USING btree (provider);


--
-- Name: ix_ai_provider_credentials_user_id; Type: INDEX; Schema: content; Owner: -
--

CREATE INDEX ix_ai_provider_credentials_user_id ON content.ai_provider_credentials USING btree (user_id);


--
-- Name: ix_article_tts_article_id; Type: INDEX; Schema: content; Owner: -
--

CREATE INDEX ix_article_tts_article_id ON content.article_tts USING btree (article_id);


--
-- Name: ix_article_tts_id; Type: INDEX; Schema: content; Owner: -
--

CREATE INDEX ix_article_tts_id ON content.article_tts USING btree (id);


--
-- Name: ix_content_sources_category; Type: INDEX; Schema: content; Owner: -
--

CREATE INDEX ix_content_sources_category ON content.content_sources USING btree (category);


--
-- Name: ix_content_sources_id; Type: INDEX; Schema: content; Owner: -
--

CREATE INDEX ix_content_sources_id ON content.content_sources USING btree (id);


--
-- Name: ix_content_sources_is_enabled; Type: INDEX; Schema: content; Owner: -
--

CREATE INDEX ix_content_sources_is_enabled ON content.content_sources USING btree (is_enabled);


--
-- Name: ix_content_sources_type; Type: INDEX; Schema: content; Owner: -
--

CREATE INDEX ix_content_sources_type ON content.content_sources USING btree (type);


--
-- Name: ix_content_sources_user_id; Type: INDEX; Schema: content; Owner: -
--

CREATE INDEX ix_content_sources_user_id ON content.content_sources USING btree (user_id);


--
-- Name: ix_news_articles_category; Type: INDEX; Schema: content; Owner: -
--

CREATE INDEX ix_news_articles_category ON content.news_articles USING btree (category);


--
-- Name: ix_news_articles_fetched_at; Type: INDEX; Schema: content; Owner: -
--

CREATE INDEX ix_news_articles_fetched_at ON content.news_articles USING btree (fetched_at);


--
-- Name: ix_news_articles_id; Type: INDEX; Schema: content; Owner: -
--

CREATE INDEX ix_news_articles_id ON content.news_articles USING btree (id);


--
-- Name: ix_news_articles_published_at; Type: INDEX; Schema: content; Owner: -
--

CREATE INDEX ix_news_articles_published_at ON content.news_articles USING btree (published_at);


--
-- Name: ix_news_articles_source_id; Type: INDEX; Schema: content; Owner: -
--

CREATE INDEX ix_news_articles_source_id ON content.news_articles USING btree (source_id);


--
-- Name: ix_news_articles_url; Type: INDEX; Schema: content; Owner: -
--

CREATE UNIQUE INDEX ix_news_articles_url ON content.news_articles USING btree (url);


--
-- Name: ix_user_article_tts_history_article_id; Type: INDEX; Schema: content; Owner: -
--

CREATE INDEX ix_user_article_tts_history_article_id ON content.user_article_tts_history USING btree (article_id);


--
-- Name: ix_user_article_tts_history_id; Type: INDEX; Schema: content; Owner: -
--

CREATE INDEX ix_user_article_tts_history_id ON content.user_article_tts_history USING btree (id);


--
-- Name: ix_user_article_tts_history_user_id; Type: INDEX; Schema: content; Owner: -
--

CREATE INDEX ix_user_article_tts_history_user_id ON content.user_article_tts_history USING btree (user_id);


--
-- Name: ix_user_content_seen_lookup; Type: INDEX; Schema: content; Owner: -
--

CREATE INDEX ix_user_content_seen_lookup ON content.user_content_seen_status USING btree (user_id, content_type);


--
-- Name: ix_user_content_seen_status_id; Type: INDEX; Schema: content; Owner: -
--

CREATE INDEX ix_user_content_seen_status_id ON content.user_content_seen_status USING btree (id);


--
-- Name: ix_user_source_subscriptions_id; Type: INDEX; Schema: content; Owner: -
--

CREATE INDEX ix_user_source_subscriptions_id ON content.user_source_subscriptions USING btree (id);


--
-- Name: ix_user_source_subscriptions_user_id; Type: INDEX; Schema: content; Owner: -
--

CREATE INDEX ix_user_source_subscriptions_user_id ON content.user_source_subscriptions USING btree (user_id);


--
-- Name: ix_user_voice_subscriptions_id; Type: INDEX; Schema: content; Owner: -
--

CREATE INDEX ix_user_voice_subscriptions_id ON content.user_voice_subscriptions USING btree (id);


--
-- Name: ix_user_voice_subscriptions_user_id; Type: INDEX; Schema: content; Owner: -
--

CREATE INDEX ix_user_voice_subscriptions_user_id ON content.user_voice_subscriptions USING btree (user_id);


--
-- Name: ix_video_articles_category; Type: INDEX; Schema: content; Owner: -
--

CREATE INDEX ix_video_articles_category ON content.video_articles USING btree (category);


--
-- Name: ix_video_articles_fetched_at; Type: INDEX; Schema: content; Owner: -
--

CREATE INDEX ix_video_articles_fetched_at ON content.video_articles USING btree (fetched_at);


--
-- Name: ix_video_articles_id; Type: INDEX; Schema: content; Owner: -
--

CREATE INDEX ix_video_articles_id ON content.video_articles USING btree (id);


--
-- Name: ix_video_articles_published_at; Type: INDEX; Schema: content; Owner: -
--

CREATE INDEX ix_video_articles_published_at ON content.video_articles USING btree (published_at);


--
-- Name: ix_video_articles_source; Type: INDEX; Schema: content; Owner: -
--

CREATE INDEX ix_video_articles_source ON content.video_articles USING btree (source);


--
-- Name: ix_video_articles_source_id; Type: INDEX; Schema: content; Owner: -
--

CREATE INDEX ix_video_articles_source_id ON content.video_articles USING btree (source_id);


--
-- Name: ix_video_articles_url; Type: INDEX; Schema: content; Owner: -
--

CREATE UNIQUE INDEX ix_video_articles_url ON content.video_articles USING btree (url);


--
-- Name: ix_video_articles_video_id; Type: INDEX; Schema: content; Owner: -
--

CREATE INDEX ix_video_articles_video_id ON content.video_articles USING btree (video_id);


--
-- Name: ix_account_transfers_account_id; Type: INDEX; Schema: reporting; Owner: -
--

CREATE INDEX ix_account_transfers_account_id ON reporting.account_transfers USING btree (account_id);


--
-- Name: ix_account_transfers_id; Type: INDEX; Schema: reporting; Owner: -
--

CREATE INDEX ix_account_transfers_id ON reporting.account_transfers USING btree (id);


--
-- Name: ix_account_transfers_occurred_at; Type: INDEX; Schema: reporting; Owner: -
--

CREATE INDEX ix_account_transfers_occurred_at ON reporting.account_transfers USING btree (occurred_at);


--
-- Name: ix_account_transfers_user_id; Type: INDEX; Schema: reporting; Owner: -
--

CREATE INDEX ix_account_transfers_user_id ON reporting.account_transfers USING btree (user_id);


--
-- Name: ix_account_value_snapshots_account_id; Type: INDEX; Schema: reporting; Owner: -
--

CREATE INDEX ix_account_value_snapshots_account_id ON reporting.account_value_snapshots USING btree (account_id);


--
-- Name: ix_account_value_snapshots_id; Type: INDEX; Schema: reporting; Owner: -
--

CREATE INDEX ix_account_value_snapshots_id ON reporting.account_value_snapshots USING btree (id);


--
-- Name: ix_account_value_snapshots_snapshot_date; Type: INDEX; Schema: reporting; Owner: -
--

CREATE INDEX ix_account_value_snapshots_snapshot_date ON reporting.account_value_snapshots USING btree (snapshot_date);


--
-- Name: ix_account_value_snapshots_user_id; Type: INDEX; Schema: reporting; Owner: -
--

CREATE INDEX ix_account_value_snapshots_user_id ON reporting.account_value_snapshots USING btree (user_id);


--
-- Name: ix_donations_donation_date; Type: INDEX; Schema: reporting; Owner: -
--

CREATE INDEX ix_donations_donation_date ON reporting.donations USING btree (donation_date);


--
-- Name: ix_donations_status; Type: INDEX; Schema: reporting; Owner: -
--

CREATE INDEX ix_donations_status ON reporting.donations USING btree (status);


--
-- Name: ix_donations_user_id; Type: INDEX; Schema: reporting; Owner: -
--

CREATE INDEX ix_donations_user_id ON reporting.donations USING btree (user_id);


--
-- Name: ix_expense_items_goal_id; Type: INDEX; Schema: reporting; Owner: -
--

CREATE INDEX ix_expense_items_goal_id ON reporting.expense_items USING btree (goal_id);


--
-- Name: ix_expense_items_id; Type: INDEX; Schema: reporting; Owner: -
--

CREATE INDEX ix_expense_items_id ON reporting.expense_items USING btree (id);


--
-- Name: ix_expense_items_user_id; Type: INDEX; Schema: reporting; Owner: -
--

CREATE INDEX ix_expense_items_user_id ON reporting.expense_items USING btree (user_id);


--
-- Name: ix_goal_progress_snapshots_goal_id; Type: INDEX; Schema: reporting; Owner: -
--

CREATE INDEX ix_goal_progress_snapshots_goal_id ON reporting.goal_progress_snapshots USING btree (goal_id);


--
-- Name: ix_goal_progress_snapshots_id; Type: INDEX; Schema: reporting; Owner: -
--

CREATE INDEX ix_goal_progress_snapshots_id ON reporting.goal_progress_snapshots USING btree (id);


--
-- Name: ix_goal_progress_snapshots_snapshot_date; Type: INDEX; Schema: reporting; Owner: -
--

CREATE INDEX ix_goal_progress_snapshots_snapshot_date ON reporting.goal_progress_snapshots USING btree (snapshot_date);


--
-- Name: ix_goal_progress_snapshots_user_id; Type: INDEX; Schema: reporting; Owner: -
--

CREATE INDEX ix_goal_progress_snapshots_user_id ON reporting.goal_progress_snapshots USING btree (user_id);


--
-- Name: ix_metric_snapshots_id; Type: INDEX; Schema: reporting; Owner: -
--

CREATE INDEX ix_metric_snapshots_id ON reporting.metric_snapshots USING btree (id);


--
-- Name: ix_metric_snapshots_metric_name; Type: INDEX; Schema: reporting; Owner: -
--

CREATE INDEX ix_metric_snapshots_metric_name ON reporting.metric_snapshots USING btree (metric_name);


--
-- Name: ix_metric_snapshots_recorded_at; Type: INDEX; Schema: reporting; Owner: -
--

CREATE INDEX ix_metric_snapshots_recorded_at ON reporting.metric_snapshots USING btree (recorded_at);


--
-- Name: ix_prop_firm_equity_snapshots_account_id; Type: INDEX; Schema: reporting; Owner: -
--

CREATE INDEX ix_prop_firm_equity_snapshots_account_id ON reporting.prop_firm_equity_snapshots USING btree (account_id);


--
-- Name: ix_prop_firm_equity_snapshots_id; Type: INDEX; Schema: reporting; Owner: -
--

CREATE INDEX ix_prop_firm_equity_snapshots_id ON reporting.prop_firm_equity_snapshots USING btree (id);


--
-- Name: ix_prop_firm_equity_snapshots_timestamp; Type: INDEX; Schema: reporting; Owner: -
--

CREATE INDEX ix_prop_firm_equity_snapshots_timestamp ON reporting.prop_firm_equity_snapshots USING btree ("timestamp");


--
-- Name: ix_prop_firm_state_account_id; Type: INDEX; Schema: reporting; Owner: -
--

CREATE UNIQUE INDEX ix_prop_firm_state_account_id ON reporting.prop_firm_state USING btree (account_id);


--
-- Name: ix_prop_firm_state_id; Type: INDEX; Schema: reporting; Owner: -
--

CREATE INDEX ix_prop_firm_state_id ON reporting.prop_firm_state USING btree (id);


--
-- Name: ix_report_goals_account_id; Type: INDEX; Schema: reporting; Owner: -
--

CREATE INDEX ix_report_goals_account_id ON reporting.report_goals USING btree (account_id);


--
-- Name: ix_report_goals_id; Type: INDEX; Schema: reporting; Owner: -
--

CREATE INDEX ix_report_goals_id ON reporting.report_goals USING btree (id);


--
-- Name: ix_report_goals_user_id; Type: INDEX; Schema: reporting; Owner: -
--

CREATE INDEX ix_report_goals_user_id ON reporting.report_goals USING btree (user_id);


--
-- Name: ix_report_schedule_goals_goal_id; Type: INDEX; Schema: reporting; Owner: -
--

CREATE INDEX ix_report_schedule_goals_goal_id ON reporting.report_schedule_goals USING btree (goal_id);


--
-- Name: ix_report_schedule_goals_id; Type: INDEX; Schema: reporting; Owner: -
--

CREATE INDEX ix_report_schedule_goals_id ON reporting.report_schedule_goals USING btree (id);


--
-- Name: ix_report_schedule_goals_schedule_id; Type: INDEX; Schema: reporting; Owner: -
--

CREATE INDEX ix_report_schedule_goals_schedule_id ON reporting.report_schedule_goals USING btree (schedule_id);


--
-- Name: ix_report_schedules_id; Type: INDEX; Schema: reporting; Owner: -
--

CREATE INDEX ix_report_schedules_id ON reporting.report_schedules USING btree (id);


--
-- Name: ix_report_schedules_user_id; Type: INDEX; Schema: reporting; Owner: -
--

CREATE INDEX ix_report_schedules_user_id ON reporting.report_schedules USING btree (user_id);


--
-- Name: ix_reports_account_id; Type: INDEX; Schema: reporting; Owner: -
--

CREATE INDEX ix_reports_account_id ON reporting.reports USING btree (account_id);


--
-- Name: ix_reports_id; Type: INDEX; Schema: reporting; Owner: -
--

CREATE INDEX ix_reports_id ON reporting.reports USING btree (id);


--
-- Name: ix_reports_user_id; Type: INDEX; Schema: reporting; Owner: -
--

CREATE INDEX ix_reports_user_id ON reporting.reports USING btree (user_id);


--
-- Name: ix_snapshot_user_date; Type: INDEX; Schema: reporting; Owner: -
--

CREATE INDEX ix_snapshot_user_date ON reporting.account_value_snapshots USING btree (user_id, snapshot_date);


--
-- Name: ix_blocked_users_blocked; Type: INDEX; Schema: social; Owner: -
--

CREATE INDEX ix_blocked_users_blocked ON social.blocked_users USING btree (blocked_id);


--
-- Name: ix_blocked_users_blocker; Type: INDEX; Schema: social; Owner: -
--

CREATE INDEX ix_blocked_users_blocker ON social.blocked_users USING btree (blocker_id);


--
-- Name: ix_chat_channel_members_channel; Type: INDEX; Schema: social; Owner: -
--

CREATE INDEX ix_chat_channel_members_channel ON social.chat_channel_members USING btree (channel_id);


--
-- Name: ix_chat_channel_members_user; Type: INDEX; Schema: social; Owner: -
--

CREATE INDEX ix_chat_channel_members_user ON social.chat_channel_members USING btree (user_id);


--
-- Name: ix_chat_message_reactions_message_id; Type: INDEX; Schema: social; Owner: -
--

CREATE INDEX ix_chat_message_reactions_message_id ON social.chat_message_reactions USING btree (message_id);


--
-- Name: ix_chat_messages_channel_created; Type: INDEX; Schema: social; Owner: -
--

CREATE INDEX ix_chat_messages_channel_created ON social.chat_messages USING btree (channel_id, created_at);


--
-- Name: ix_chat_messages_content_search; Type: INDEX; Schema: social; Owner: -
--

CREATE INDEX ix_chat_messages_content_search ON social.chat_messages USING gin (to_tsvector('english'::regconfig, (content)::text));


--
-- Name: ix_chat_messages_sender; Type: INDEX; Schema: social; Owner: -
--

CREATE INDEX ix_chat_messages_sender ON social.chat_messages USING btree (sender_id);


--
-- Name: ix_friend_requests_from; Type: INDEX; Schema: social; Owner: -
--

CREATE INDEX ix_friend_requests_from ON social.friend_requests USING btree (from_user_id);


--
-- Name: ix_friend_requests_to; Type: INDEX; Schema: social; Owner: -
--

CREATE INDEX ix_friend_requests_to ON social.friend_requests USING btree (to_user_id);


--
-- Name: ix_friendships_friend_id; Type: INDEX; Schema: social; Owner: -
--

CREATE INDEX ix_friendships_friend_id ON social.friendships USING btree (friend_id);


--
-- Name: ix_friendships_user_id; Type: INDEX; Schema: social; Owner: -
--

CREATE INDEX ix_friendships_user_id ON social.friendships USING btree (user_id);


--
-- Name: ix_game_high_scores_user_id; Type: INDEX; Schema: social; Owner: -
--

CREATE INDEX ix_game_high_scores_user_id ON social.game_high_scores USING btree (user_id);


--
-- Name: ix_game_result_players_result; Type: INDEX; Schema: social; Owner: -
--

CREATE INDEX ix_game_result_players_result ON social.game_result_players USING btree (game_result_id);


--
-- Name: ix_game_result_players_user; Type: INDEX; Schema: social; Owner: -
--

CREATE INDEX ix_game_result_players_user ON social.game_result_players USING btree (user_id);


--
-- Name: ix_game_results_game; Type: INDEX; Schema: social; Owner: -
--

CREATE INDEX ix_game_results_game ON social.game_results USING btree (game_id);


--
-- Name: ix_game_results_room; Type: INDEX; Schema: social; Owner: -
--

CREATE INDEX ix_game_results_room ON social.game_results USING btree (room_id);


--
-- Name: ix_tournament_delete_votes_tournament; Type: INDEX; Schema: social; Owner: -
--

CREATE INDEX ix_tournament_delete_votes_tournament ON social.tournament_delete_votes USING btree (tournament_id);


--
-- Name: ix_tournament_players_tournament; Type: INDEX; Schema: social; Owner: -
--

CREATE INDEX ix_tournament_players_tournament ON social.tournament_players USING btree (tournament_id);


--
-- Name: ix_tournament_players_user; Type: INDEX; Schema: social; Owner: -
--

CREATE INDEX ix_tournament_players_user ON social.tournament_players USING btree (user_id);


--
-- Name: ix_tournaments_creator; Type: INDEX; Schema: social; Owner: -
--

CREATE INDEX ix_tournaments_creator ON social.tournaments USING btree (creator_id);


--
-- Name: uq_user_game_score_type; Type: INDEX; Schema: social; Owner: -
--

CREATE UNIQUE INDEX uq_user_game_score_type ON social.game_high_scores USING btree (user_id, game_id, score_type);


--
-- Name: ix_ai_bot_logs_bot_id; Type: INDEX; Schema: system; Owner: -
--

CREATE INDEX ix_ai_bot_logs_bot_id ON system.ai_bot_logs USING btree (bot_id);


--
-- Name: ix_ai_bot_logs_bot_product_ts; Type: INDEX; Schema: system; Owner: -
--

CREATE INDEX ix_ai_bot_logs_bot_product_ts ON system.ai_bot_logs USING btree (bot_id, product_id, "timestamp");


--
-- Name: ix_ai_bot_logs_id; Type: INDEX; Schema: system; Owner: -
--

CREATE INDEX ix_ai_bot_logs_id ON system.ai_bot_logs USING btree (id);


--
-- Name: ix_ai_bot_logs_position_id; Type: INDEX; Schema: system; Owner: -
--

CREATE INDEX ix_ai_bot_logs_position_id ON system.ai_bot_logs USING btree (position_id);


--
-- Name: ix_ai_bot_logs_timestamp; Type: INDEX; Schema: system; Owner: -
--

CREATE INDEX ix_ai_bot_logs_timestamp ON system.ai_bot_logs USING btree ("timestamp");


--
-- Name: ix_alert_rules_user_id; Type: INDEX; Schema: system; Owner: -
--

CREATE INDEX ix_alert_rules_user_id ON system.alert_rules USING btree (user_id);


--
-- Name: ix_indicator_logs_bot_id; Type: INDEX; Schema: system; Owner: -
--

CREATE INDEX ix_indicator_logs_bot_id ON system.indicator_logs USING btree (bot_id);


--
-- Name: ix_indicator_logs_bot_product_ts; Type: INDEX; Schema: system; Owner: -
--

CREATE INDEX ix_indicator_logs_bot_product_ts ON system.indicator_logs USING btree (bot_id, product_id, "timestamp");


--
-- Name: ix_indicator_logs_id; Type: INDEX; Schema: system; Owner: -
--

CREATE INDEX ix_indicator_logs_id ON system.indicator_logs USING btree (id);


--
-- Name: ix_indicator_logs_timestamp; Type: INDEX; Schema: system; Owner: -
--

CREATE INDEX ix_indicator_logs_timestamp ON system.indicator_logs USING btree ("timestamp");


--
-- Name: ix_market_data_id; Type: INDEX; Schema: system; Owner: -
--

CREATE INDEX ix_market_data_id ON system.market_data USING btree (id);


--
-- Name: ix_market_data_timestamp; Type: INDEX; Schema: system; Owner: -
--

CREATE INDEX ix_market_data_timestamp ON system.market_data USING btree ("timestamp");


--
-- Name: ix_scanner_logs_bot_id; Type: INDEX; Schema: system; Owner: -
--

CREATE INDEX ix_scanner_logs_bot_id ON system.scanner_logs USING btree (bot_id);


--
-- Name: ix_scanner_logs_id; Type: INDEX; Schema: system; Owner: -
--

CREATE INDEX ix_scanner_logs_id ON system.scanner_logs USING btree (id);


--
-- Name: ix_scanner_logs_timestamp; Type: INDEX; Schema: system; Owner: -
--

CREATE INDEX ix_scanner_logs_timestamp ON system.scanner_logs USING btree ("timestamp");


--
-- Name: ix_settings_id; Type: INDEX; Schema: system; Owner: -
--

CREATE INDEX ix_settings_id ON system.settings USING btree (id);


--
-- Name: ix_settings_key; Type: INDEX; Schema: system; Owner: -
--

CREATE UNIQUE INDEX ix_settings_key ON system.settings USING btree (key);


--
-- Name: ix_telegram_settings_user_id; Type: INDEX; Schema: system; Owner: -
--

CREATE INDEX ix_telegram_settings_user_id ON system.telegram_settings USING btree (user_id);


--
-- Name: bots_account_id_idx; Type: INDEX; Schema: trading; Owner: -
--

CREATE INDEX bots_account_id_idx ON trading.bots USING btree (account_id);


--
-- Name: bots_id_idx; Type: INDEX; Schema: trading; Owner: -
--

CREATE INDEX bots_id_idx ON trading.bots USING btree (id);


--
-- Name: bots_name_idx; Type: INDEX; Schema: trading; Owner: -
--

CREATE INDEX bots_name_idx ON trading.bots USING btree (name);


--
-- Name: bots_strategy_type_idx; Type: INDEX; Schema: trading; Owner: -
--

CREATE INDEX bots_strategy_type_idx ON trading.bots USING btree (strategy_type);


--
-- Name: bots_user_id_idx; Type: INDEX; Schema: trading; Owner: -
--

CREATE INDEX bots_user_id_idx ON trading.bots USING btree (user_id);


--
-- Name: idx_ai_opinion_log_position; Type: INDEX; Schema: trading; Owner: -
--

CREATE INDEX idx_ai_opinion_log_position ON trading.ai_opinion_log USING btree (position_id);


--
-- Name: idx_ai_opinion_log_user_product_created; Type: INDEX; Schema: trading; Owner: -
--

CREATE INDEX idx_ai_opinion_log_user_product_created ON trading.ai_opinion_log USING btree (user_id, product_id, created_at DESC);


--
-- Name: idx_rebalancer_groups_account; Type: INDEX; Schema: trading; Owner: -
--

CREATE INDEX idx_rebalancer_groups_account ON trading.bot_rebalancer_groups USING btree (account_id);


--
-- Name: idx_spec_prop_user_applied_decided; Type: INDEX; Schema: trading; Owner: -
--

CREATE INDEX idx_spec_prop_user_applied_decided ON trading.speculative_weights_proposals USING btree (user_id, decided_at DESC) WHERE ((status)::text = 'applied'::text);


--
-- Name: idx_spec_prop_user_status; Type: INDEX; Schema: trading; Owner: -
--

CREATE INDEX idx_spec_prop_user_status ON trading.speculative_weights_proposals USING btree (user_id, status);


--
-- Name: ix_accounts_id; Type: INDEX; Schema: trading; Owner: -
--

CREATE INDEX ix_accounts_id ON trading.accounts USING btree (id);


--
-- Name: ix_accounts_user_id; Type: INDEX; Schema: trading; Owner: -
--

CREATE INDEX ix_accounts_user_id ON trading.accounts USING btree (user_id);


--
-- Name: ix_ai_opinion_log_account_id; Type: INDEX; Schema: trading; Owner: -
--

CREATE INDEX ix_ai_opinion_log_account_id ON trading.ai_opinion_log USING btree (account_id);


--
-- Name: ix_ai_team_runs_account_id; Type: INDEX; Schema: trading; Owner: -
--

CREATE INDEX ix_ai_team_runs_account_id ON trading.ai_team_runs USING btree (account_id);


--
-- Name: ix_ai_team_runs_bot_id; Type: INDEX; Schema: trading; Owner: -
--

CREATE INDEX ix_ai_team_runs_bot_id ON trading.ai_team_runs USING btree (bot_id);


--
-- Name: ix_ai_team_runs_created_at; Type: INDEX; Schema: trading; Owner: -
--

CREATE INDEX ix_ai_team_runs_created_at ON trading.ai_team_runs USING btree (created_at);


--
-- Name: ix_ai_team_runs_product_id; Type: INDEX; Schema: trading; Owner: -
--

CREATE INDEX ix_ai_team_runs_product_id ON trading.ai_team_runs USING btree (product_id);


--
-- Name: ix_automation_rules_account_id; Type: INDEX; Schema: trading; Owner: -
--

CREATE INDEX ix_automation_rules_account_id ON trading.automation_rules USING btree (account_id);


--
-- Name: ix_automation_rules_user_id; Type: INDEX; Schema: trading; Owner: -
--

CREATE INDEX ix_automation_rules_user_id ON trading.automation_rules USING btree (user_id);


--
-- Name: ix_blacklisted_coins_id; Type: INDEX; Schema: trading; Owner: -
--

CREATE INDEX ix_blacklisted_coins_id ON trading.blacklisted_coins USING btree (id);


--
-- Name: ix_blacklisted_coins_symbol; Type: INDEX; Schema: trading; Owner: -
--

CREATE INDEX ix_blacklisted_coins_symbol ON trading.blacklisted_coins USING btree (symbol);


--
-- Name: ix_blacklisted_coins_user_id; Type: INDEX; Schema: trading; Owner: -
--

CREATE INDEX ix_blacklisted_coins_user_id ON trading.blacklisted_coins USING btree (user_id);


--
-- Name: ix_bot_products_bot_id; Type: INDEX; Schema: trading; Owner: -
--

CREATE INDEX ix_bot_products_bot_id ON trading.bot_products USING btree (bot_id);


--
-- Name: ix_bot_products_id; Type: INDEX; Schema: trading; Owner: -
--

CREATE INDEX ix_bot_products_id ON trading.bot_products USING btree (id);


--
-- Name: ix_bot_products_product_id; Type: INDEX; Schema: trading; Owner: -
--

CREATE INDEX ix_bot_products_product_id ON trading.bot_products USING btree (product_id);


--
-- Name: ix_bot_template_products_id; Type: INDEX; Schema: trading; Owner: -
--

CREATE INDEX ix_bot_template_products_id ON trading.bot_template_products USING btree (id);


--
-- Name: ix_bot_template_products_product_id; Type: INDEX; Schema: trading; Owner: -
--

CREATE INDEX ix_bot_template_products_product_id ON trading.bot_template_products USING btree (product_id);


--
-- Name: ix_bot_template_products_template_id; Type: INDEX; Schema: trading; Owner: -
--

CREATE INDEX ix_bot_template_products_template_id ON trading.bot_template_products USING btree (template_id);


--
-- Name: ix_bot_templates_id; Type: INDEX; Schema: trading; Owner: -
--

CREATE INDEX ix_bot_templates_id ON trading.bot_templates USING btree (id);


--
-- Name: ix_bot_templates_name; Type: INDEX; Schema: trading; Owner: -
--

CREATE UNIQUE INDEX ix_bot_templates_name ON trading.bot_templates USING btree (name);


--
-- Name: ix_bot_templates_strategy_type; Type: INDEX; Schema: trading; Owner: -
--

CREATE INDEX ix_bot_templates_strategy_type ON trading.bot_templates USING btree (strategy_type);


--
-- Name: ix_bot_templates_user_id; Type: INDEX; Schema: trading; Owner: -
--

CREATE INDEX ix_bot_templates_user_id ON trading.bot_templates USING btree (user_id);


--
-- Name: ix_bots_account_id; Type: INDEX; Schema: trading; Owner: -
--

CREATE INDEX ix_bots_account_id ON trading.bots USING btree (account_id);


--
-- Name: ix_bots_webhook_token; Type: INDEX; Schema: trading; Owner: -
--

CREATE INDEX ix_bots_webhook_token ON trading.bots USING btree (webhook_token);


--
-- Name: ix_deal_exchange_events_account_group_created; Type: INDEX; Schema: trading; Owner: -
--

CREATE INDEX ix_deal_exchange_events_account_group_created ON trading.deal_exchange_events USING btree (account_id, group_id, created_at);


--
-- Name: ix_deal_exchange_events_account_id; Type: INDEX; Schema: trading; Owner: -
--

CREATE INDEX ix_deal_exchange_events_account_id ON trading.deal_exchange_events USING btree (account_id);


--
-- Name: ix_deal_exchange_events_borrower_bot_id; Type: INDEX; Schema: trading; Owner: -
--

CREATE INDEX ix_deal_exchange_events_borrower_bot_id ON trading.deal_exchange_events USING btree (borrower_bot_id);


--
-- Name: ix_deal_exchange_events_created_at; Type: INDEX; Schema: trading; Owner: -
--

CREATE INDEX ix_deal_exchange_events_created_at ON trading.deal_exchange_events USING btree (created_at);


--
-- Name: ix_deal_exchange_events_group_id; Type: INDEX; Schema: trading; Owner: -
--

CREATE INDEX ix_deal_exchange_events_group_id ON trading.deal_exchange_events USING btree (group_id);


--
-- Name: ix_deal_exchange_events_id; Type: INDEX; Schema: trading; Owner: -
--

CREATE INDEX ix_deal_exchange_events_id ON trading.deal_exchange_events USING btree (id);


--
-- Name: ix_deal_exchange_events_reverses; Type: INDEX; Schema: trading; Owner: -
--

CREATE INDEX ix_deal_exchange_events_reverses ON trading.deal_exchange_events USING btree (reverses_event_id);


--
-- Name: ix_deal_exchange_legs_event; Type: INDEX; Schema: trading; Owner: -
--

CREATE INDEX ix_deal_exchange_legs_event ON trading.deal_exchange_legs USING btree (event_id);


--
-- Name: ix_deal_exchange_legs_event_id; Type: INDEX; Schema: trading; Owner: -
--

CREATE INDEX ix_deal_exchange_legs_event_id ON trading.deal_exchange_legs USING btree (event_id);


--
-- Name: ix_deal_exchange_legs_id; Type: INDEX; Schema: trading; Owner: -
--

CREATE INDEX ix_deal_exchange_legs_id ON trading.deal_exchange_legs USING btree (id);


--
-- Name: ix_deal_exchange_legs_lender_bot_id; Type: INDEX; Schema: trading; Owner: -
--

CREATE INDEX ix_deal_exchange_legs_lender_bot_id ON trading.deal_exchange_legs USING btree (lender_bot_id);


--
-- Name: ix_order_history_bot_id_timestamp; Type: INDEX; Schema: trading; Owner: -
--

CREATE INDEX ix_order_history_bot_id_timestamp ON trading.order_history USING btree (bot_id, "timestamp");


--
-- Name: ix_order_history_id; Type: INDEX; Schema: trading; Owner: -
--

CREATE INDEX ix_order_history_id ON trading.order_history USING btree (id);


--
-- Name: ix_order_history_status; Type: INDEX; Schema: trading; Owner: -
--

CREATE INDEX ix_order_history_status ON trading.order_history USING btree (status);


--
-- Name: ix_order_history_timestamp; Type: INDEX; Schema: trading; Owner: -
--

CREATE INDEX ix_order_history_timestamp ON trading.order_history USING btree ("timestamp");


--
-- Name: ix_pending_orders_bot_id; Type: INDEX; Schema: trading; Owner: -
--

CREATE INDEX ix_pending_orders_bot_id ON trading.pending_orders USING btree (bot_id);


--
-- Name: ix_pending_orders_id; Type: INDEX; Schema: trading; Owner: -
--

CREATE INDEX ix_pending_orders_id ON trading.pending_orders USING btree (id);


--
-- Name: ix_pending_orders_order_id; Type: INDEX; Schema: trading; Owner: -
--

CREATE UNIQUE INDEX ix_pending_orders_order_id ON trading.pending_orders USING btree (order_id);


--
-- Name: ix_pending_orders_position_status; Type: INDEX; Schema: trading; Owner: -
--

CREATE INDEX ix_pending_orders_position_status ON trading.pending_orders USING btree (position_id, status);


--
-- Name: ix_positions_account_id_status; Type: INDEX; Schema: trading; Owner: -
--

CREATE INDEX ix_positions_account_id_status ON trading.positions USING btree (account_id, status);


--
-- Name: ix_positions_account_status_closed; Type: INDEX; Schema: trading; Owner: -
--

CREATE INDEX ix_positions_account_status_closed ON trading.positions USING btree (account_id, status, closed_at);


--
-- Name: ix_positions_bot_id_status; Type: INDEX; Schema: trading; Owner: -
--

CREATE INDEX ix_positions_bot_id_status ON trading.positions USING btree (bot_id, status);


--
-- Name: ix_positions_user_status_closed_at; Type: INDEX; Schema: trading; Owner: -
--

CREATE INDEX ix_positions_user_status_closed_at ON trading.positions USING btree (user_id, status, closed_at);


--
-- Name: ix_signals_id; Type: INDEX; Schema: trading; Owner: -
--

CREATE INDEX ix_signals_id ON trading.signals USING btree (id);


--
-- Name: ix_signals_position_id; Type: INDEX; Schema: trading; Owner: -
--

CREATE INDEX ix_signals_position_id ON trading.signals USING btree (position_id);


--
-- Name: ix_spec_prop_account_id; Type: INDEX; Schema: trading; Owner: -
--

CREATE INDEX ix_spec_prop_account_id ON trading.speculative_weights_proposals USING btree (account_id);


--
-- Name: ix_trades_id; Type: INDEX; Schema: trading; Owner: -
--

CREATE INDEX ix_trades_id ON trading.trades USING btree (id);


--
-- Name: ix_trades_order_id_position_id; Type: INDEX; Schema: trading; Owner: -
--

CREATE INDEX ix_trades_order_id_position_id ON trading.trades USING btree (order_id, position_id);


--
-- Name: ix_trades_position_id; Type: INDEX; Schema: trading; Owner: -
--

CREATE INDEX ix_trades_position_id ON trading.trades USING btree (position_id);


--
-- Name: ix_trades_position_timestamp; Type: INDEX; Schema: trading; Owner: -
--

CREATE INDEX ix_trades_position_timestamp ON trading.trades USING btree (position_id, "timestamp");


--
-- Name: ix_trading_ai_opinion_log_created_at; Type: INDEX; Schema: trading; Owner: -
--

CREATE INDEX ix_trading_ai_opinion_log_created_at ON trading.ai_opinion_log USING btree (created_at);


--
-- Name: ix_trading_ai_opinion_log_id; Type: INDEX; Schema: trading; Owner: -
--

CREATE INDEX ix_trading_ai_opinion_log_id ON trading.ai_opinion_log USING btree (id);


--
-- Name: ix_trading_ai_opinion_log_position_id; Type: INDEX; Schema: trading; Owner: -
--

CREATE INDEX ix_trading_ai_opinion_log_position_id ON trading.ai_opinion_log USING btree (position_id);


--
-- Name: ix_trading_ai_opinion_log_product_id; Type: INDEX; Schema: trading; Owner: -
--

CREATE INDEX ix_trading_ai_opinion_log_product_id ON trading.ai_opinion_log USING btree (product_id);


--
-- Name: ix_trading_ai_opinion_log_user_id; Type: INDEX; Schema: trading; Owner: -
--

CREATE INDEX ix_trading_ai_opinion_log_user_id ON trading.ai_opinion_log USING btree (user_id);


--
-- Name: ix_trading_positions_account_id; Type: INDEX; Schema: trading; Owner: -
--

CREATE INDEX ix_trading_positions_account_id ON trading.positions USING btree (account_id);


--
-- Name: ix_trading_positions_bot_id; Type: INDEX; Schema: trading; Owner: -
--

CREATE INDEX ix_trading_positions_bot_id ON trading.positions USING btree (bot_id);


--
-- Name: ix_trading_positions_id; Type: INDEX; Schema: trading; Owner: -
--

CREATE INDEX ix_trading_positions_id ON trading.positions USING btree (id);


--
-- Name: ix_trading_positions_user_attempt_number; Type: INDEX; Schema: trading; Owner: -
--

CREATE INDEX ix_trading_positions_user_attempt_number ON trading.positions USING btree (user_attempt_number);


--
-- Name: ix_trading_positions_user_deal_number; Type: INDEX; Schema: trading; Owner: -
--

CREATE INDEX ix_trading_positions_user_deal_number ON trading.positions USING btree (user_deal_number);


--
-- Name: ix_trading_positions_user_id; Type: INDEX; Schema: trading; Owner: -
--

CREATE INDEX ix_trading_positions_user_id ON trading.positions USING btree (user_id);


--
-- Name: account_invitations account_invitations_account_id_fkey; Type: FK CONSTRAINT; Schema: auth; Owner: -
--

ALTER TABLE ONLY auth.account_invitations
    ADD CONSTRAINT account_invitations_account_id_fkey FOREIGN KEY (account_id) REFERENCES trading.accounts(id) ON DELETE CASCADE;


--
-- Name: account_invitations account_invitations_invited_by_user_id_fkey; Type: FK CONSTRAINT; Schema: auth; Owner: -
--

ALTER TABLE ONLY auth.account_invitations
    ADD CONSTRAINT account_invitations_invited_by_user_id_fkey FOREIGN KEY (invited_by_user_id) REFERENCES auth.users(id) ON DELETE CASCADE;


--
-- Name: account_membership_events account_membership_events_account_id_fkey; Type: FK CONSTRAINT; Schema: auth; Owner: -
--

ALTER TABLE ONLY auth.account_membership_events
    ADD CONSTRAINT account_membership_events_account_id_fkey FOREIGN KEY (account_id) REFERENCES trading.accounts(id) ON DELETE CASCADE;


--
-- Name: account_membership_events account_membership_events_actor_user_id_fkey; Type: FK CONSTRAINT; Schema: auth; Owner: -
--

ALTER TABLE ONLY auth.account_membership_events
    ADD CONSTRAINT account_membership_events_actor_user_id_fkey FOREIGN KEY (actor_user_id) REFERENCES auth.users(id) ON DELETE SET NULL;


--
-- Name: account_membership_events account_membership_events_target_user_id_fkey; Type: FK CONSTRAINT; Schema: auth; Owner: -
--

ALTER TABLE ONLY auth.account_membership_events
    ADD CONSTRAINT account_membership_events_target_user_id_fkey FOREIGN KEY (target_user_id) REFERENCES auth.users(id) ON DELETE SET NULL;


--
-- Name: account_memberships account_memberships_account_id_fkey; Type: FK CONSTRAINT; Schema: auth; Owner: -
--

ALTER TABLE ONLY auth.account_memberships
    ADD CONSTRAINT account_memberships_account_id_fkey FOREIGN KEY (account_id) REFERENCES trading.accounts(id) ON DELETE CASCADE;


--
-- Name: account_memberships account_memberships_invited_by_user_id_fkey; Type: FK CONSTRAINT; Schema: auth; Owner: -
--

ALTER TABLE ONLY auth.account_memberships
    ADD CONSTRAINT account_memberships_invited_by_user_id_fkey FOREIGN KEY (invited_by_user_id) REFERENCES auth.users(id) ON DELETE SET NULL;


--
-- Name: account_memberships account_memberships_user_id_fkey; Type: FK CONSTRAINT; Schema: auth; Owner: -
--

ALTER TABLE ONLY auth.account_memberships
    ADD CONSTRAINT account_memberships_user_id_fkey FOREIGN KEY (user_id) REFERENCES auth.users(id) ON DELETE CASCADE;


--
-- Name: active_sessions active_sessions_user_id_fkey; Type: FK CONSTRAINT; Schema: auth; Owner: -
--

ALTER TABLE ONLY auth.active_sessions
    ADD CONSTRAINT active_sessions_user_id_fkey FOREIGN KEY (user_id) REFERENCES auth.users(id) ON DELETE CASCADE;


--
-- Name: group_roles group_roles_group_id_fkey; Type: FK CONSTRAINT; Schema: auth; Owner: -
--

ALTER TABLE ONLY auth.group_roles
    ADD CONSTRAINT group_roles_group_id_fkey FOREIGN KEY (group_id) REFERENCES auth.groups(id) ON DELETE CASCADE;


--
-- Name: group_roles group_roles_role_id_fkey; Type: FK CONSTRAINT; Schema: auth; Owner: -
--

ALTER TABLE ONLY auth.group_roles
    ADD CONSTRAINT group_roles_role_id_fkey FOREIGN KEY (role_id) REFERENCES auth.roles(id) ON DELETE CASCADE;


--
-- Name: revoked_tokens revoked_tokens_user_id_fkey; Type: FK CONSTRAINT; Schema: auth; Owner: -
--

ALTER TABLE ONLY auth.revoked_tokens
    ADD CONSTRAINT revoked_tokens_user_id_fkey FOREIGN KEY (user_id) REFERENCES auth.users(id) ON DELETE CASCADE;


--
-- Name: role_permissions role_permissions_permission_id_fkey; Type: FK CONSTRAINT; Schema: auth; Owner: -
--

ALTER TABLE ONLY auth.role_permissions
    ADD CONSTRAINT role_permissions_permission_id_fkey FOREIGN KEY (permission_id) REFERENCES auth.permissions(id) ON DELETE CASCADE;


--
-- Name: role_permissions role_permissions_role_id_fkey; Type: FK CONSTRAINT; Schema: auth; Owner: -
--

ALTER TABLE ONLY auth.role_permissions
    ADD CONSTRAINT role_permissions_role_id_fkey FOREIGN KEY (role_id) REFERENCES auth.roles(id) ON DELETE CASCADE;


--
-- Name: trusted_devices trusted_devices_user_id_fkey; Type: FK CONSTRAINT; Schema: auth; Owner: -
--

ALTER TABLE ONLY auth.trusted_devices
    ADD CONSTRAINT trusted_devices_user_id_fkey FOREIGN KEY (user_id) REFERENCES auth.users(id);


--
-- Name: user_groups user_groups_group_id_fkey; Type: FK CONSTRAINT; Schema: auth; Owner: -
--

ALTER TABLE ONLY auth.user_groups
    ADD CONSTRAINT user_groups_group_id_fkey FOREIGN KEY (group_id) REFERENCES auth.groups(id) ON DELETE CASCADE;


--
-- Name: user_groups user_groups_user_id_fkey; Type: FK CONSTRAINT; Schema: auth; Owner: -
--

ALTER TABLE ONLY auth.user_groups
    ADD CONSTRAINT user_groups_user_id_fkey FOREIGN KEY (user_id) REFERENCES auth.users(id) ON DELETE CASCADE;


--
-- Name: ai_provider_credentials ai_provider_credentials_user_id_fkey; Type: FK CONSTRAINT; Schema: content; Owner: -
--

ALTER TABLE ONLY content.ai_provider_credentials
    ADD CONSTRAINT ai_provider_credentials_user_id_fkey FOREIGN KEY (user_id) REFERENCES auth.users(id);


--
-- Name: article_tts article_tts_article_id_fkey; Type: FK CONSTRAINT; Schema: content; Owner: -
--

ALTER TABLE ONLY content.article_tts
    ADD CONSTRAINT article_tts_article_id_fkey FOREIGN KEY (article_id) REFERENCES content.news_articles(id) ON DELETE CASCADE;


--
-- Name: article_tts article_tts_created_by_user_id_fkey; Type: FK CONSTRAINT; Schema: content; Owner: -
--

ALTER TABLE ONLY content.article_tts
    ADD CONSTRAINT article_tts_created_by_user_id_fkey FOREIGN KEY (created_by_user_id) REFERENCES auth.users(id);


--
-- Name: content_sources content_sources_user_id_fkey; Type: FK CONSTRAINT; Schema: content; Owner: -
--

ALTER TABLE ONLY content.content_sources
    ADD CONSTRAINT content_sources_user_id_fkey FOREIGN KEY (user_id) REFERENCES auth.users(id);


--
-- Name: user_article_tts_history user_article_tts_history_article_id_fkey; Type: FK CONSTRAINT; Schema: content; Owner: -
--

ALTER TABLE ONLY content.user_article_tts_history
    ADD CONSTRAINT user_article_tts_history_article_id_fkey FOREIGN KEY (article_id) REFERENCES content.news_articles(id) ON DELETE CASCADE;


--
-- Name: user_article_tts_history user_article_tts_history_user_id_fkey; Type: FK CONSTRAINT; Schema: content; Owner: -
--

ALTER TABLE ONLY content.user_article_tts_history
    ADD CONSTRAINT user_article_tts_history_user_id_fkey FOREIGN KEY (user_id) REFERENCES auth.users(id) ON DELETE CASCADE;


--
-- Name: user_content_seen_status user_content_seen_status_user_id_fkey; Type: FK CONSTRAINT; Schema: content; Owner: -
--

ALTER TABLE ONLY content.user_content_seen_status
    ADD CONSTRAINT user_content_seen_status_user_id_fkey FOREIGN KEY (user_id) REFERENCES auth.users(id) ON DELETE CASCADE;


--
-- Name: user_source_subscriptions user_source_subscriptions_source_id_fkey; Type: FK CONSTRAINT; Schema: content; Owner: -
--

ALTER TABLE ONLY content.user_source_subscriptions
    ADD CONSTRAINT user_source_subscriptions_source_id_fkey FOREIGN KEY (source_id) REFERENCES content.content_sources(id) ON DELETE CASCADE;


--
-- Name: user_source_subscriptions user_source_subscriptions_user_id_fkey; Type: FK CONSTRAINT; Schema: content; Owner: -
--

ALTER TABLE ONLY content.user_source_subscriptions
    ADD CONSTRAINT user_source_subscriptions_user_id_fkey FOREIGN KEY (user_id) REFERENCES auth.users(id) ON DELETE CASCADE;


--
-- Name: user_voice_subscriptions user_voice_subscriptions_user_id_fkey; Type: FK CONSTRAINT; Schema: content; Owner: -
--

ALTER TABLE ONLY content.user_voice_subscriptions
    ADD CONSTRAINT user_voice_subscriptions_user_id_fkey FOREIGN KEY (user_id) REFERENCES auth.users(id) ON DELETE CASCADE;


--
-- Name: video_articles video_articles_source_id_fkey; Type: FK CONSTRAINT; Schema: content; Owner: -
--

ALTER TABLE ONLY content.video_articles
    ADD CONSTRAINT video_articles_source_id_fkey FOREIGN KEY (source_id) REFERENCES content.content_sources(id);


--
-- Name: account_transfers account_transfers_account_id_fkey; Type: FK CONSTRAINT; Schema: reporting; Owner: -
--

ALTER TABLE ONLY reporting.account_transfers
    ADD CONSTRAINT account_transfers_account_id_fkey FOREIGN KEY (account_id) REFERENCES trading.accounts(id) ON DELETE CASCADE;


--
-- Name: account_transfers account_transfers_user_id_fkey; Type: FK CONSTRAINT; Schema: reporting; Owner: -
--

ALTER TABLE ONLY reporting.account_transfers
    ADD CONSTRAINT account_transfers_user_id_fkey FOREIGN KEY (user_id) REFERENCES auth.users(id) ON DELETE CASCADE;


--
-- Name: account_value_snapshots account_value_snapshots_account_id_fkey; Type: FK CONSTRAINT; Schema: reporting; Owner: -
--

ALTER TABLE ONLY reporting.account_value_snapshots
    ADD CONSTRAINT account_value_snapshots_account_id_fkey FOREIGN KEY (account_id) REFERENCES trading.accounts(id) ON DELETE CASCADE;


--
-- Name: account_value_snapshots account_value_snapshots_user_id_fkey; Type: FK CONSTRAINT; Schema: reporting; Owner: -
--

ALTER TABLE ONLY reporting.account_value_snapshots
    ADD CONSTRAINT account_value_snapshots_user_id_fkey FOREIGN KEY (user_id) REFERENCES auth.users(id) ON DELETE CASCADE;


--
-- Name: donations donations_confirmed_by_fkey; Type: FK CONSTRAINT; Schema: reporting; Owner: -
--

ALTER TABLE ONLY reporting.donations
    ADD CONSTRAINT donations_confirmed_by_fkey FOREIGN KEY (confirmed_by) REFERENCES auth.users(id) ON DELETE SET NULL;


--
-- Name: donations donations_user_id_fkey; Type: FK CONSTRAINT; Schema: reporting; Owner: -
--

ALTER TABLE ONLY reporting.donations
    ADD CONSTRAINT donations_user_id_fkey FOREIGN KEY (user_id) REFERENCES auth.users(id) ON DELETE SET NULL;


--
-- Name: expense_items expense_items_goal_id_fkey; Type: FK CONSTRAINT; Schema: reporting; Owner: -
--

ALTER TABLE ONLY reporting.expense_items
    ADD CONSTRAINT expense_items_goal_id_fkey FOREIGN KEY (goal_id) REFERENCES reporting.report_goals(id) ON DELETE CASCADE;


--
-- Name: expense_items expense_items_user_id_fkey; Type: FK CONSTRAINT; Schema: reporting; Owner: -
--

ALTER TABLE ONLY reporting.expense_items
    ADD CONSTRAINT expense_items_user_id_fkey FOREIGN KEY (user_id) REFERENCES auth.users(id) ON DELETE CASCADE;


--
-- Name: goal_progress_snapshots goal_progress_snapshots_goal_id_fkey; Type: FK CONSTRAINT; Schema: reporting; Owner: -
--

ALTER TABLE ONLY reporting.goal_progress_snapshots
    ADD CONSTRAINT goal_progress_snapshots_goal_id_fkey FOREIGN KEY (goal_id) REFERENCES reporting.report_goals(id) ON DELETE CASCADE;


--
-- Name: goal_progress_snapshots goal_progress_snapshots_user_id_fkey; Type: FK CONSTRAINT; Schema: reporting; Owner: -
--

ALTER TABLE ONLY reporting.goal_progress_snapshots
    ADD CONSTRAINT goal_progress_snapshots_user_id_fkey FOREIGN KEY (user_id) REFERENCES auth.users(id) ON DELETE CASCADE;


--
-- Name: prop_firm_equity_snapshots prop_firm_equity_snapshots_account_id_fkey; Type: FK CONSTRAINT; Schema: reporting; Owner: -
--

ALTER TABLE ONLY reporting.prop_firm_equity_snapshots
    ADD CONSTRAINT prop_firm_equity_snapshots_account_id_fkey FOREIGN KEY (account_id) REFERENCES trading.accounts(id) ON DELETE CASCADE;


--
-- Name: prop_firm_state prop_firm_state_account_id_fkey; Type: FK CONSTRAINT; Schema: reporting; Owner: -
--

ALTER TABLE ONLY reporting.prop_firm_state
    ADD CONSTRAINT prop_firm_state_account_id_fkey FOREIGN KEY (account_id) REFERENCES trading.accounts(id) ON DELETE CASCADE;


--
-- Name: report_goals report_goals_account_id_fkey; Type: FK CONSTRAINT; Schema: reporting; Owner: -
--

ALTER TABLE ONLY reporting.report_goals
    ADD CONSTRAINT report_goals_account_id_fkey FOREIGN KEY (account_id) REFERENCES trading.accounts(id);


--
-- Name: report_goals report_goals_user_id_fkey; Type: FK CONSTRAINT; Schema: reporting; Owner: -
--

ALTER TABLE ONLY reporting.report_goals
    ADD CONSTRAINT report_goals_user_id_fkey FOREIGN KEY (user_id) REFERENCES auth.users(id) ON DELETE CASCADE;


--
-- Name: report_schedule_goals report_schedule_goals_goal_id_fkey; Type: FK CONSTRAINT; Schema: reporting; Owner: -
--

ALTER TABLE ONLY reporting.report_schedule_goals
    ADD CONSTRAINT report_schedule_goals_goal_id_fkey FOREIGN KEY (goal_id) REFERENCES reporting.report_goals(id) ON DELETE CASCADE;


--
-- Name: report_schedule_goals report_schedule_goals_schedule_id_fkey; Type: FK CONSTRAINT; Schema: reporting; Owner: -
--

ALTER TABLE ONLY reporting.report_schedule_goals
    ADD CONSTRAINT report_schedule_goals_schedule_id_fkey FOREIGN KEY (schedule_id) REFERENCES reporting.report_schedules(id) ON DELETE CASCADE;


--
-- Name: report_schedules report_schedules_account_id_fkey; Type: FK CONSTRAINT; Schema: reporting; Owner: -
--

ALTER TABLE ONLY reporting.report_schedules
    ADD CONSTRAINT report_schedules_account_id_fkey FOREIGN KEY (account_id) REFERENCES trading.accounts(id);


--
-- Name: report_schedules report_schedules_user_id_fkey; Type: FK CONSTRAINT; Schema: reporting; Owner: -
--

ALTER TABLE ONLY reporting.report_schedules
    ADD CONSTRAINT report_schedules_user_id_fkey FOREIGN KEY (user_id) REFERENCES auth.users(id) ON DELETE CASCADE;


--
-- Name: reports reports_account_id_fkey; Type: FK CONSTRAINT; Schema: reporting; Owner: -
--

ALTER TABLE ONLY reporting.reports
    ADD CONSTRAINT reports_account_id_fkey FOREIGN KEY (account_id) REFERENCES trading.accounts(id);


--
-- Name: reports reports_schedule_id_fkey; Type: FK CONSTRAINT; Schema: reporting; Owner: -
--

ALTER TABLE ONLY reporting.reports
    ADD CONSTRAINT reports_schedule_id_fkey FOREIGN KEY (schedule_id) REFERENCES reporting.report_schedules(id) ON DELETE SET NULL;


--
-- Name: reports reports_user_id_fkey; Type: FK CONSTRAINT; Schema: reporting; Owner: -
--

ALTER TABLE ONLY reporting.reports
    ADD CONSTRAINT reports_user_id_fkey FOREIGN KEY (user_id) REFERENCES auth.users(id) ON DELETE CASCADE;


--
-- Name: blocked_users blocked_users_blocked_id_fkey; Type: FK CONSTRAINT; Schema: social; Owner: -
--

ALTER TABLE ONLY social.blocked_users
    ADD CONSTRAINT blocked_users_blocked_id_fkey FOREIGN KEY (blocked_id) REFERENCES auth.users(id) ON DELETE CASCADE;


--
-- Name: blocked_users blocked_users_blocker_id_fkey; Type: FK CONSTRAINT; Schema: social; Owner: -
--

ALTER TABLE ONLY social.blocked_users
    ADD CONSTRAINT blocked_users_blocker_id_fkey FOREIGN KEY (blocker_id) REFERENCES auth.users(id) ON DELETE CASCADE;


--
-- Name: chat_channel_members chat_channel_members_channel_id_fkey; Type: FK CONSTRAINT; Schema: social; Owner: -
--

ALTER TABLE ONLY social.chat_channel_members
    ADD CONSTRAINT chat_channel_members_channel_id_fkey FOREIGN KEY (channel_id) REFERENCES social.chat_channels(id) ON DELETE CASCADE;


--
-- Name: chat_channel_members chat_channel_members_user_id_fkey; Type: FK CONSTRAINT; Schema: social; Owner: -
--

ALTER TABLE ONLY social.chat_channel_members
    ADD CONSTRAINT chat_channel_members_user_id_fkey FOREIGN KEY (user_id) REFERENCES auth.users(id) ON DELETE CASCADE;


--
-- Name: chat_channels chat_channels_created_by_fkey; Type: FK CONSTRAINT; Schema: social; Owner: -
--

ALTER TABLE ONLY social.chat_channels
    ADD CONSTRAINT chat_channels_created_by_fkey FOREIGN KEY (created_by) REFERENCES auth.users(id);


--
-- Name: chat_message_reactions chat_message_reactions_message_id_fkey; Type: FK CONSTRAINT; Schema: social; Owner: -
--

ALTER TABLE ONLY social.chat_message_reactions
    ADD CONSTRAINT chat_message_reactions_message_id_fkey FOREIGN KEY (message_id) REFERENCES social.chat_messages(id) ON DELETE CASCADE;


--
-- Name: chat_message_reactions chat_message_reactions_user_id_fkey; Type: FK CONSTRAINT; Schema: social; Owner: -
--

ALTER TABLE ONLY social.chat_message_reactions
    ADD CONSTRAINT chat_message_reactions_user_id_fkey FOREIGN KEY (user_id) REFERENCES auth.users(id) ON DELETE CASCADE;


--
-- Name: chat_messages chat_messages_channel_id_fkey; Type: FK CONSTRAINT; Schema: social; Owner: -
--

ALTER TABLE ONLY social.chat_messages
    ADD CONSTRAINT chat_messages_channel_id_fkey FOREIGN KEY (channel_id) REFERENCES social.chat_channels(id) ON DELETE CASCADE;


--
-- Name: chat_messages chat_messages_sender_id_fkey; Type: FK CONSTRAINT; Schema: social; Owner: -
--

ALTER TABLE ONLY social.chat_messages
    ADD CONSTRAINT chat_messages_sender_id_fkey FOREIGN KEY (sender_id) REFERENCES auth.users(id);


--
-- Name: friend_requests friend_requests_from_user_id_fkey; Type: FK CONSTRAINT; Schema: social; Owner: -
--

ALTER TABLE ONLY social.friend_requests
    ADD CONSTRAINT friend_requests_from_user_id_fkey FOREIGN KEY (from_user_id) REFERENCES auth.users(id) ON DELETE CASCADE;


--
-- Name: friend_requests friend_requests_to_user_id_fkey; Type: FK CONSTRAINT; Schema: social; Owner: -
--

ALTER TABLE ONLY social.friend_requests
    ADD CONSTRAINT friend_requests_to_user_id_fkey FOREIGN KEY (to_user_id) REFERENCES auth.users(id) ON DELETE CASCADE;


--
-- Name: friendships friendships_friend_id_fkey; Type: FK CONSTRAINT; Schema: social; Owner: -
--

ALTER TABLE ONLY social.friendships
    ADD CONSTRAINT friendships_friend_id_fkey FOREIGN KEY (friend_id) REFERENCES auth.users(id) ON DELETE CASCADE;


--
-- Name: friendships friendships_user_id_fkey; Type: FK CONSTRAINT; Schema: social; Owner: -
--

ALTER TABLE ONLY social.friendships
    ADD CONSTRAINT friendships_user_id_fkey FOREIGN KEY (user_id) REFERENCES auth.users(id) ON DELETE CASCADE;


--
-- Name: game_high_scores game_high_scores_user_id_fkey; Type: FK CONSTRAINT; Schema: social; Owner: -
--

ALTER TABLE ONLY social.game_high_scores
    ADD CONSTRAINT game_high_scores_user_id_fkey FOREIGN KEY (user_id) REFERENCES auth.users(id) ON DELETE CASCADE;


--
-- Name: game_history_visibility game_history_visibility_user_id_fkey; Type: FK CONSTRAINT; Schema: social; Owner: -
--

ALTER TABLE ONLY social.game_history_visibility
    ADD CONSTRAINT game_history_visibility_user_id_fkey FOREIGN KEY (user_id) REFERENCES auth.users(id) ON DELETE CASCADE;


--
-- Name: game_result_players game_result_players_game_result_id_fkey; Type: FK CONSTRAINT; Schema: social; Owner: -
--

ALTER TABLE ONLY social.game_result_players
    ADD CONSTRAINT game_result_players_game_result_id_fkey FOREIGN KEY (game_result_id) REFERENCES social.game_results(id) ON DELETE CASCADE;


--
-- Name: game_result_players game_result_players_user_id_fkey; Type: FK CONSTRAINT; Schema: social; Owner: -
--

ALTER TABLE ONLY social.game_result_players
    ADD CONSTRAINT game_result_players_user_id_fkey FOREIGN KEY (user_id) REFERENCES auth.users(id);


--
-- Name: game_results game_results_tournament_id_fkey; Type: FK CONSTRAINT; Schema: social; Owner: -
--

ALTER TABLE ONLY social.game_results
    ADD CONSTRAINT game_results_tournament_id_fkey FOREIGN KEY (tournament_id) REFERENCES social.tournaments(id);


--
-- Name: tournament_delete_votes tournament_delete_votes_tournament_id_fkey; Type: FK CONSTRAINT; Schema: social; Owner: -
--

ALTER TABLE ONLY social.tournament_delete_votes
    ADD CONSTRAINT tournament_delete_votes_tournament_id_fkey FOREIGN KEY (tournament_id) REFERENCES social.tournaments(id) ON DELETE CASCADE;


--
-- Name: tournament_delete_votes tournament_delete_votes_user_id_fkey; Type: FK CONSTRAINT; Schema: social; Owner: -
--

ALTER TABLE ONLY social.tournament_delete_votes
    ADD CONSTRAINT tournament_delete_votes_user_id_fkey FOREIGN KEY (user_id) REFERENCES auth.users(id);


--
-- Name: tournament_players tournament_players_tournament_id_fkey; Type: FK CONSTRAINT; Schema: social; Owner: -
--

ALTER TABLE ONLY social.tournament_players
    ADD CONSTRAINT tournament_players_tournament_id_fkey FOREIGN KEY (tournament_id) REFERENCES social.tournaments(id) ON DELETE CASCADE;


--
-- Name: tournament_players tournament_players_user_id_fkey; Type: FK CONSTRAINT; Schema: social; Owner: -
--

ALTER TABLE ONLY social.tournament_players
    ADD CONSTRAINT tournament_players_user_id_fkey FOREIGN KEY (user_id) REFERENCES auth.users(id);


--
-- Name: tournaments tournaments_creator_id_fkey; Type: FK CONSTRAINT; Schema: social; Owner: -
--

ALTER TABLE ONLY social.tournaments
    ADD CONSTRAINT tournaments_creator_id_fkey FOREIGN KEY (creator_id) REFERENCES auth.users(id);


--
-- Name: alert_rules alert_rules_account_id_fkey; Type: FK CONSTRAINT; Schema: system; Owner: -
--

ALTER TABLE ONLY system.alert_rules
    ADD CONSTRAINT alert_rules_account_id_fkey FOREIGN KEY (account_id) REFERENCES trading.accounts(id) ON DELETE CASCADE;


--
-- Name: alert_rules alert_rules_user_id_fkey; Type: FK CONSTRAINT; Schema: system; Owner: -
--

ALTER TABLE ONLY system.alert_rules
    ADD CONSTRAINT alert_rules_user_id_fkey FOREIGN KEY (user_id) REFERENCES auth.users(id) ON DELETE CASCADE;


--
-- Name: telegram_settings telegram_settings_user_id_fkey; Type: FK CONSTRAINT; Schema: system; Owner: -
--

ALTER TABLE ONLY system.telegram_settings
    ADD CONSTRAINT telegram_settings_user_id_fkey FOREIGN KEY (user_id) REFERENCES auth.users(id) ON DELETE CASCADE;


--
-- Name: ai_opinion_log ai_opinion_log_account_id_fkey; Type: FK CONSTRAINT; Schema: trading; Owner: -
--

ALTER TABLE ONLY trading.ai_opinion_log
    ADD CONSTRAINT ai_opinion_log_account_id_fkey FOREIGN KEY (account_id) REFERENCES trading.accounts(id) ON DELETE SET NULL;


--
-- Name: ai_opinion_log ai_opinion_log_bot_id_fkey; Type: FK CONSTRAINT; Schema: trading; Owner: -
--

ALTER TABLE ONLY trading.ai_opinion_log
    ADD CONSTRAINT ai_opinion_log_bot_id_fkey FOREIGN KEY (bot_id) REFERENCES trading.bots(id) ON DELETE SET NULL;


--
-- Name: ai_opinion_log ai_opinion_log_position_id_fkey; Type: FK CONSTRAINT; Schema: trading; Owner: -
--

ALTER TABLE ONLY trading.ai_opinion_log
    ADD CONSTRAINT ai_opinion_log_position_id_fkey FOREIGN KEY (position_id) REFERENCES trading.positions(id) ON DELETE SET NULL;


--
-- Name: ai_opinion_log ai_opinion_log_user_id_fkey; Type: FK CONSTRAINT; Schema: trading; Owner: -
--

ALTER TABLE ONLY trading.ai_opinion_log
    ADD CONSTRAINT ai_opinion_log_user_id_fkey FOREIGN KEY (user_id) REFERENCES auth.users(id);


--
-- Name: ai_team_runs ai_team_runs_account_id_fkey; Type: FK CONSTRAINT; Schema: trading; Owner: -
--

ALTER TABLE ONLY trading.ai_team_runs
    ADD CONSTRAINT ai_team_runs_account_id_fkey FOREIGN KEY (account_id) REFERENCES trading.accounts(id) ON DELETE CASCADE;


--
-- Name: ai_team_runs ai_team_runs_bot_id_fkey; Type: FK CONSTRAINT; Schema: trading; Owner: -
--

ALTER TABLE ONLY trading.ai_team_runs
    ADD CONSTRAINT ai_team_runs_bot_id_fkey FOREIGN KEY (bot_id) REFERENCES trading.bots(id) ON DELETE SET NULL;


--
-- Name: automation_rules automation_rules_account_id_fkey; Type: FK CONSTRAINT; Schema: trading; Owner: -
--

ALTER TABLE ONLY trading.automation_rules
    ADD CONSTRAINT automation_rules_account_id_fkey FOREIGN KEY (account_id) REFERENCES trading.accounts(id);


--
-- Name: automation_rules automation_rules_user_id_fkey; Type: FK CONSTRAINT; Schema: trading; Owner: -
--

ALTER TABLE ONLY trading.automation_rules
    ADD CONSTRAINT automation_rules_user_id_fkey FOREIGN KEY (user_id) REFERENCES auth.users(id);


--
-- Name: blacklisted_coins blacklisted_coins_user_id_fkey; Type: FK CONSTRAINT; Schema: trading; Owner: -
--

ALTER TABLE ONLY trading.blacklisted_coins
    ADD CONSTRAINT blacklisted_coins_user_id_fkey FOREIGN KEY (user_id) REFERENCES auth.users(id);


--
-- Name: bot_rebalancer_groups bot_rebalancer_groups_account_id_fkey; Type: FK CONSTRAINT; Schema: trading; Owner: -
--

ALTER TABLE ONLY trading.bot_rebalancer_groups
    ADD CONSTRAINT bot_rebalancer_groups_account_id_fkey FOREIGN KEY (account_id) REFERENCES trading.accounts(id) ON DELETE CASCADE;


--
-- Name: bot_template_products bot_template_products_template_id_fkey; Type: FK CONSTRAINT; Schema: trading; Owner: -
--

ALTER TABLE ONLY trading.bot_template_products
    ADD CONSTRAINT bot_template_products_template_id_fkey FOREIGN KEY (template_id) REFERENCES trading.bot_templates(id) ON DELETE CASCADE;


--
-- Name: bot_templates bot_templates_user_id_fkey; Type: FK CONSTRAINT; Schema: trading; Owner: -
--

ALTER TABLE ONLY trading.bot_templates
    ADD CONSTRAINT bot_templates_user_id_fkey FOREIGN KEY (user_id) REFERENCES auth.users(id);


--
-- Name: deal_exchange_events deal_exchange_events_account_id_fkey; Type: FK CONSTRAINT; Schema: trading; Owner: -
--

ALTER TABLE ONLY trading.deal_exchange_events
    ADD CONSTRAINT deal_exchange_events_account_id_fkey FOREIGN KEY (account_id) REFERENCES trading.accounts(id) ON DELETE CASCADE;


--
-- Name: deal_exchange_events deal_exchange_events_borrower_bot_id_fkey; Type: FK CONSTRAINT; Schema: trading; Owner: -
--

ALTER TABLE ONLY trading.deal_exchange_events
    ADD CONSTRAINT deal_exchange_events_borrower_bot_id_fkey FOREIGN KEY (borrower_bot_id) REFERENCES trading.bots(id) ON DELETE RESTRICT;


--
-- Name: deal_exchange_events deal_exchange_events_group_id_fkey; Type: FK CONSTRAINT; Schema: trading; Owner: -
--

ALTER TABLE ONLY trading.deal_exchange_events
    ADD CONSTRAINT deal_exchange_events_group_id_fkey FOREIGN KEY (group_id) REFERENCES trading.bot_rebalancer_groups(id) ON DELETE RESTRICT;


--
-- Name: deal_exchange_events deal_exchange_events_reverses_event_id_fkey; Type: FK CONSTRAINT; Schema: trading; Owner: -
--

ALTER TABLE ONLY trading.deal_exchange_events
    ADD CONSTRAINT deal_exchange_events_reverses_event_id_fkey FOREIGN KEY (reverses_event_id) REFERENCES trading.deal_exchange_events(id) ON DELETE RESTRICT;


--
-- Name: deal_exchange_legs deal_exchange_legs_event_id_fkey; Type: FK CONSTRAINT; Schema: trading; Owner: -
--

ALTER TABLE ONLY trading.deal_exchange_legs
    ADD CONSTRAINT deal_exchange_legs_event_id_fkey FOREIGN KEY (event_id) REFERENCES trading.deal_exchange_events(id) ON DELETE CASCADE;


--
-- Name: deal_exchange_legs deal_exchange_legs_lender_bot_id_fkey; Type: FK CONSTRAINT; Schema: trading; Owner: -
--

ALTER TABLE ONLY trading.deal_exchange_legs
    ADD CONSTRAINT deal_exchange_legs_lender_bot_id_fkey FOREIGN KEY (lender_bot_id) REFERENCES trading.bots(id) ON DELETE RESTRICT;


--
-- Name: order_history order_history_bot_id_fkey; Type: FK CONSTRAINT; Schema: trading; Owner: -
--

ALTER TABLE ONLY trading.order_history
    ADD CONSTRAINT order_history_bot_id_fkey FOREIGN KEY (bot_id) REFERENCES trading.bots(id) ON DELETE SET NULL;


--
-- Name: order_history order_history_position_id_fkey; Type: FK CONSTRAINT; Schema: trading; Owner: -
--

ALTER TABLE ONLY trading.order_history
    ADD CONSTRAINT order_history_position_id_fkey FOREIGN KEY (position_id) REFERENCES trading.positions(id) ON DELETE SET NULL;


--
-- Name: pending_orders pending_orders_bot_id_fkey; Type: FK CONSTRAINT; Schema: trading; Owner: -
--

ALTER TABLE ONLY trading.pending_orders
    ADD CONSTRAINT pending_orders_bot_id_fkey FOREIGN KEY (bot_id) REFERENCES trading.bots(id) ON DELETE RESTRICT;


--
-- Name: pending_orders pending_orders_position_id_fkey; Type: FK CONSTRAINT; Schema: trading; Owner: -
--

ALTER TABLE ONLY trading.pending_orders
    ADD CONSTRAINT pending_orders_position_id_fkey FOREIGN KEY (position_id) REFERENCES trading.positions(id) ON DELETE RESTRICT;


--
-- Name: positions positions_account_id_fkey; Type: FK CONSTRAINT; Schema: trading; Owner: -
--

ALTER TABLE ONLY trading.positions
    ADD CONSTRAINT positions_account_id_fkey FOREIGN KEY (account_id) REFERENCES trading.accounts(id) ON DELETE RESTRICT;


--
-- Name: positions positions_bot_id_fkey; Type: FK CONSTRAINT; Schema: trading; Owner: -
--

ALTER TABLE ONLY trading.positions
    ADD CONSTRAINT positions_bot_id_fkey FOREIGN KEY (bot_id) REFERENCES trading.bots(id) ON DELETE RESTRICT;


--
-- Name: positions positions_user_id_fkey; Type: FK CONSTRAINT; Schema: trading; Owner: -
--

ALTER TABLE ONLY trading.positions
    ADD CONSTRAINT positions_user_id_fkey FOREIGN KEY (user_id) REFERENCES auth.users(id);


--
-- Name: signals signals_position_id_fkey; Type: FK CONSTRAINT; Schema: trading; Owner: -
--

ALTER TABLE ONLY trading.signals
    ADD CONSTRAINT signals_position_id_fkey FOREIGN KEY (position_id) REFERENCES trading.positions(id) ON DELETE SET NULL;


--
-- Name: speculative_weights_proposals speculative_weights_proposals_account_id_fkey; Type: FK CONSTRAINT; Schema: trading; Owner: -
--

ALTER TABLE ONLY trading.speculative_weights_proposals
    ADD CONSTRAINT speculative_weights_proposals_account_id_fkey FOREIGN KEY (account_id) REFERENCES trading.accounts(id);


--
-- Name: speculative_weights_proposals speculative_weights_proposals_decided_by_fkey; Type: FK CONSTRAINT; Schema: trading; Owner: -
--

ALTER TABLE ONLY trading.speculative_weights_proposals
    ADD CONSTRAINT speculative_weights_proposals_decided_by_fkey FOREIGN KEY (decided_by) REFERENCES auth.users(id);


--
-- Name: speculative_weights_proposals speculative_weights_proposals_reverted_by_proposal_id_fkey; Type: FK CONSTRAINT; Schema: trading; Owner: -
--

ALTER TABLE ONLY trading.speculative_weights_proposals
    ADD CONSTRAINT speculative_weights_proposals_reverted_by_proposal_id_fkey FOREIGN KEY (reverted_by_proposal_id) REFERENCES trading.speculative_weights_proposals(id);


--
-- Name: speculative_weights_proposals speculative_weights_proposals_user_id_fkey; Type: FK CONSTRAINT; Schema: trading; Owner: -
--

ALTER TABLE ONLY trading.speculative_weights_proposals
    ADD CONSTRAINT speculative_weights_proposals_user_id_fkey FOREIGN KEY (user_id) REFERENCES auth.users(id);


--
-- Name: trades trades_position_id_fkey; Type: FK CONSTRAINT; Schema: trading; Owner: -
--

ALTER TABLE ONLY trading.trades
    ADD CONSTRAINT trades_position_id_fkey FOREIGN KEY (position_id) REFERENCES trading.positions(id) ON DELETE RESTRICT;


--
-- Migration 109 (v3.62.0): dynamic max allocation throttle per rebalancer
-- group. Appended at refresh time; mirrors
-- backend/migrations/109_rebalancer_dynamic_max.py (Postgres DDL).
-- Refresh note: re-run the schema-only pg_dump of prod instead of hand-editing
-- when more than one migration is missing (see parity/README.md).
--

-- NOTE: the migration-109 columns above already exist in this dump's CREATE
-- TABLE (refreshed prod dump); the ADD COLUMN statements were removed —
-- duplicates abort the load under ON_ERROR_STOP and broke build_template.


--
-- PostgreSQL database dump complete
--

\unrestrict BQWlKPbKb52iTHJCv5tLVJveHEtn0tPDVXFKT5wpiJBSq7dGKovMcTQsryCWq6v

