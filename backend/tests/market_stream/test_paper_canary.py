import pytest

from app.market_stream.config import StreamMarketDataConfig
from app.market_stream.paper_canary import (
    PaperCanaryRoute,
    parse_paper_canary_route,
    validate_paper_canary_admission,
    validate_paper_canary_activation,
    validate_paper_canary_route,
    validate_paper_canary_subscription,
)
from app.market_stream.route_ownership import (
    OwnershipEngine,
    RouteOwnershipRecord,
    RouteOwnershipScope,
)
from app.market_stream.subscriptions import BotStreamSubscription
from app.models import Account, Bot, Position, User
from app.utils.timeutil import utcnow


def _stream_shadow_config() -> StreamMarketDataConfig:
    return StreamMarketDataConfig(
        enabled=True,
        shadow_mode=True,
        shadow_evaluation_enabled=True,
        execution_enabled=False,
    )


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("9:57:7", (9, 57, 7)),
        (" 9 : 57 : 7 ", (9, 57, 7)),
    ],
)
def test_parse_paper_canary_route(raw, expected):
    assert parse_paper_canary_route(raw) == expected


@pytest.mark.parametrize("raw", ["", "9:57", "9:57:7:1", "0:57:7", "9:-1:7", "x:57:7"])
def test_parse_paper_canary_route_rejects_invalid_scope(raw):
    with pytest.raises(ValueError, match="account_id:bot_id:category_user_id"):
        parse_paper_canary_route(raw)


def test_paper_canary_admission_requires_complete_gate_and_clean_shadow_state():
    acceptance = {"ready_for_phase_4": True, "failed_checks": []}

    validate_paper_canary_admission(
        _stream_shadow_config(), acceptance, resource_budget_reviewed=True, stream_owned=0,
    )

    with pytest.raises(ValueError, match="resource budget"):
        validate_paper_canary_admission(
            _stream_shadow_config(), acceptance, resource_budget_reviewed=False, stream_owned=0,
        )
    with pytest.raises(ValueError, match="history_ready_100"):
        validate_paper_canary_admission(
            _stream_shadow_config(),
            {"ready_for_phase_4": False, "failed_checks": ["history_ready_100"]},
            resource_budget_reviewed=True,
            stream_owned=0,
        )
    with pytest.raises(ValueError, match="stream-owned"):
        validate_paper_canary_admission(
            _stream_shadow_config(), acceptance, resource_budget_reviewed=True, stream_owned=1,
        )


def test_paper_canary_admission_can_waive_incomplete_quantitative_evidence():
    incomplete = {
        "ready_for_phase_4": False,
        "failed_checks": [
            "evidence_window",
            "sample_volume",
            "product_sample_coverage_95",
            "canonical_sample_volume",
        ],
        "blocking_failed_checks": [
            "evidence_window",
            "sample_volume",
            "product_sample_coverage_95",
            "canonical_sample_volume",
        ],
    }

    validate_paper_canary_admission(
        _stream_shadow_config(),
        incomplete,
        resource_budget_reviewed=True,
        stream_owned=0,
        accept_incomplete_quantitative_evidence=True,
    )
    with pytest.raises(ValueError, match="complete Phase 3 gate"):
        validate_paper_canary_admission(
            _stream_shadow_config(),
            incomplete,
            resource_budget_reviewed=True,
            stream_owned=0,
        )
    validate_paper_canary_admission(
        _stream_shadow_config(),
        {
            **incomplete,
            "failed_checks": incomplete["failed_checks"] + ["restart_recovery_observed"],
            "blocking_failed_checks": incomplete["blocking_failed_checks"] + ["restart_recovery_observed"],
        },
        resource_budget_reviewed=True,
        stream_owned=0,
        accept_incomplete_quantitative_evidence=True,
    )
    with pytest.raises(ValueError, match="history_ready_100"):
        validate_paper_canary_admission(
            _stream_shadow_config(),
            {
                **incomplete,
                "failed_checks": ["history_ready_100"],
                "blocking_failed_checks": ["history_ready_100"],
            },
            resource_budget_reviewed=True,
            stream_owned=0,
            accept_incomplete_quantitative_evidence=True,
        )


@pytest.mark.parametrize(
    "config",
    [
        StreamMarketDataConfig(),
        StreamMarketDataConfig(enabled=True, shadow_mode=True, shadow_evaluation_enabled=False),
        StreamMarketDataConfig(
            enabled=True,
            shadow_mode=False,
            execution_enabled=True,
            canary_routes=((9, 57, 7),),
        ),
    ],
)
def test_paper_canary_admission_requires_current_shadow_only_configuration(config):
    with pytest.raises(ValueError, match="shadow-only"):
        validate_paper_canary_admission(
            config,
            {"ready_for_phase_4": True, "failed_checks": []},
            resource_budget_reviewed=True,
            stream_owned=0,
        )


def _stream_record(product_id: str, *, account_id: int = 9) -> RouteOwnershipRecord:
    return RouteOwnershipRecord(
        scope=RouteOwnershipScope(
            account_id=account_id,
            bot_id=57,
            category_user_id=7,
            product_id=product_id,
            timeframe="ONE_MINUTE",
            phase="base_order",
        ),
        engine=OwnershipEngine.STREAM,
        target_engine=OwnershipEngine.STREAM,
        epoch=2,
        subscription_fingerprint="a" * 64,
        leader_generation="leader",
        transition_token="transition",
        updated_at_ms=1,
    )


def test_paper_canary_activation_requires_exact_routes_leases_and_clean_health():
    route = (9, 57, 7)
    records = (_stream_record("BTC-USD"), _stream_record("ETH-USD"))
    config = StreamMarketDataConfig(
        enabled=True,
        shadow_mode=False,
        shadow_evaluation_enabled=False,
        execution_enabled=True,
        canary_routes=(route,),
    )
    health = {
        "enabled": True,
        "target_routes": 2,
        "active_routes": 2,
        "renewal_running": True,
        "activation_failures": 0,
        "renewal_failures": 0,
        "renewal_losses": 0,
        "handback_failures": 0,
        "renewal_sweep_seconds": 0.0,
        "renewal_sweep_max_seconds": 0.0,
    }

    validate_paper_canary_activation(
        config,
        health,
        records,
        route=route,
        expected_products=2,
        expected_subscription_fingerprint="a" * 64,
        leased_scopes={record.scope for record in records},
    )

    with pytest.raises(ValueError, match="lease coverage"):
        validate_paper_canary_activation(
            config,
            health,
            records,
            route=route,
            expected_products=2,
            expected_subscription_fingerprint="a" * 64,
            leased_scopes={records[0].scope},
        )
    with pytest.raises(ValueError, match="outside the exact canary"):
        validate_paper_canary_activation(
            config,
            health,
            records + (_stream_record("SOL-USD", account_id=10),),
            route=route,
            expected_products=2,
            expected_subscription_fingerprint="a" * 64,
            leased_scopes={record.scope for record in records},
        )
    for failure_counter in (
        "activation_failures", "renewal_failures", "renewal_losses", "handback_failures",
    ):
        with pytest.raises(ValueError, match=failure_counter):
            validate_paper_canary_activation(
                config,
                {**health, failure_counter: 1},
                records,
                route=route,
                expected_products=2,
                expected_subscription_fingerprint="a" * 64,
                leased_scopes={record.scope for record in records},
            )
    with pytest.raises(ValueError, match="subscription fingerprint"):
        validate_paper_canary_activation(
            config,
            health,
            records,
            route=route,
            expected_products=2,
            expected_subscription_fingerprint="b" * 64,
            leased_scopes={record.scope for record in records},
        )


def test_paper_canary_subscription_uses_filtered_execution_products():
    candidate = PaperCanaryRoute(9, 57, 7, tuple(f"COIN{i}-USD" for i in range(24)), 24)
    requirements = tuple((f"COIN{i}-USD", "ONE_MINUTE", 200) for i in range(20))
    subscription = BotStreamSubscription(
        bot_id=57,
        category_user_id=7,
        account_id=9,
        strategy_type="indicator_based",
        requirements=requirements,
        open_position_product_ids=(),
        new_entry_supported=True,
    )

    assert validate_paper_canary_subscription(candidate, subscription) == tuple(
        f"COIN{i}-USD" for i in range(20)
    )
    expanded = BotStreamSubscription(
        bot_id=57,
        category_user_id=7,
        account_id=9,
        strategy_type="indicator_based",
        requirements=requirements + (("EXTRA-USD", "ONE_MINUTE", 200),),
        open_position_product_ids=(),
        new_entry_supported=True,
    )
    assert validate_paper_canary_subscription(candidate, expanded) == tuple(
        f"COIN{i}-USD" for i in range(20)
    )

    too_small = BotStreamSubscription(
        bot_id=57,
        category_user_id=7,
        account_id=9,
        strategy_type="indicator_based",
        requirements=requirements[:-1],
        open_position_product_ids=(),
        new_entry_supported=True,
    )
    with pytest.raises(ValueError, match="at least 20 filtered products"):
        validate_paper_canary_subscription(candidate, too_small)

    wrong_account = BotStreamSubscription(
        bot_id=57,
        category_user_id=7,
        account_id=10,
        strategy_type="indicator_based",
        requirements=requirements,
        open_position_product_ids=(),
        new_entry_supported=True,
    )
    with pytest.raises(ValueError, match="exact route"):
        validate_paper_canary_subscription(candidate, wrong_account)


@pytest.mark.asyncio
async def test_paper_canary_route_is_exact_account_scoped(db_session):
    owner = User(email="paper-owner@example.com", hashed_password="x", is_active=True, created_at=utcnow())
    outsider = User(email="paper-outsider@example.com", hashed_password="x", is_active=True, created_at=utcnow())
    db_session.add_all([owner, outsider])
    await db_session.flush()
    accounts = [
        Account(
            user_id=owner.id, name="Paper", type="cex", is_active=True, is_paper_trading=True,
        ),
        Account(
            user_id=owner.id, name="Same-user paper", type="cex", is_active=True, is_paper_trading=True,
        ),
        Account(
            user_id=outsider.id, name="Other-user paper", type="cex", is_active=True, is_paper_trading=True,
        ),
    ]
    db_session.add_all(accounts)
    await db_session.flush()
    products = [f"COIN{index}-USD" for index in range(20)]
    bot = Bot(
        user_id=owner.id,
        account_id=accounts[0].id,
        name="Paper canary",
        exchange_type="cex",
        market_type="spot",
        strategy_type="indicator_based",
        strategy_config={"base_order_conditions": [{"indicator": "rsi", "timeframe": "ONE_MINUTE"}]},
        product_ids=products,
        is_active=True,
    )
    db_session.add(bot)
    await db_session.flush()
    db_session.add_all([
        Position(
            account_id=accounts[1].id, bot_id=bot.id, user_id=owner.id, product_id="BTC-USD", status="open",
        ),
        Position(
            account_id=accounts[2].id, bot_id=bot.id, user_id=outsider.id, product_id="ETH-USD", status="open",
        ),
    ])
    await db_session.flush()

    result = await validate_paper_canary_route(
        db_session,
        account_id=accounts[0].id,
        bot_id=bot.id,
        category_user_id=owner.id,
    )

    assert result.account_id == accounts[0].id
    assert result.bot_id == bot.id
    assert result.category_user_id == owner.id
    assert result.product_count == 20
    assert result.product_ids == tuple(products)

    with pytest.raises(ValueError, match="not found"):
        await validate_paper_canary_route(
            db_session,
            account_id=accounts[1].id,
            bot_id=bot.id,
            category_user_id=owner.id,
        )
    with pytest.raises(ValueError, match="not found"):
        await validate_paper_canary_route(
            db_session,
            account_id=accounts[0].id,
            bot_id=bot.id,
            category_user_id=outsider.id,
        )


@pytest.mark.asyncio
async def test_paper_canary_route_rejects_exact_scope_open_position(db_session):
    user = User(email="paper-position@example.com", hashed_password="x", is_active=True, created_at=utcnow())
    db_session.add(user)
    await db_session.flush()
    account = Account(user_id=user.id, name="Paper", type="cex", is_active=True, is_paper_trading=True)
    db_session.add(account)
    await db_session.flush()
    bot = Bot(
        user_id=user.id,
        account_id=account.id,
        name="Paper position",
        exchange_type="cex",
        market_type="spot",
        strategy_type="indicator_based",
        strategy_config={},
        product_ids=[f"ASSET{index}-USD" for index in range(20)],
        is_active=True,
    )
    db_session.add(bot)
    await db_session.flush()
    db_session.add(Position(
        account_id=account.id,
        bot_id=bot.id,
        user_id=user.id,
        product_id="ASSET0-USD",
        status="open",
    ))
    await db_session.flush()

    with pytest.raises(ValueError, match="zero exact-scope open positions"):
        await validate_paper_canary_route(
            db_session, account_id=account.id, bot_id=bot.id, category_user_id=user.id,
        )
    result = await validate_paper_canary_route(
        db_session,
        account_id=account.id,
        bot_id=bot.id,
        category_user_id=user.id,
        require_flat=False,
    )
    assert result.account_id == account.id


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("account_paper", "bot_active", "strategy_type", "products", "match"),
    [
        (False, True, "indicator_based", 20, "paper-trading account"),
        (True, False, "indicator_based", 20, "active bot"),
        (True, True, "webhook", 20, "not stream-compatible"),
        (True, True, "indicator_based", 19, "at least 20 unique products"),
    ],
)
async def test_paper_canary_route_rejects_unsafe_candidate(
    db_session,
    account_paper,
    bot_active,
    strategy_type,
    products,
    match,
):
    user = User(
        email=f"candidate-{account_paper}-{bot_active}-{strategy_type}-{products}@example.com",
        hashed_password="x",
        is_active=True,
        created_at=utcnow(),
    )
    db_session.add(user)
    await db_session.flush()
    account = Account(
        user_id=user.id,
        name="Candidate",
        type="cex",
        is_active=True,
        is_paper_trading=account_paper,
    )
    db_session.add(account)
    await db_session.flush()
    bot = Bot(
        user_id=user.id,
        account_id=account.id,
        name="Candidate",
        exchange_type="cex",
        market_type="spot",
        strategy_type=strategy_type,
        strategy_config={},
        product_ids=[f"TOKEN{index}-USD" for index in range(products)],
        is_active=bot_active,
    )
    db_session.add(bot)
    await db_session.flush()

    with pytest.raises(ValueError, match=match):
        await validate_paper_canary_route(
            db_session, account_id=account.id, bot_id=bot.id, category_user_id=user.id,
        )
