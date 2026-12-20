"""
Database Models — domain-organized package.

All model classes are re-exported here so existing imports continue to work:
    from app.models import User, Bot, Position, ...
"""

from app.database import Base  # noqa: F401 — re-exported for tests/conftest.py
from app.models.auth import (
    user_groups, group_roles, role_permissions,
    User, Group, Role, Permission,
    TrustedDevice, EmailVerificationToken, RevokedToken, ActiveSession,
    RateLimitAttempt,
)
from app.models.trading import (
    Account, Bot, BotProduct, BotTemplate, BotTemplateProduct,
    BotRebalancerGroup,
)
from app.models.trading_activity import (
    Position, Trade, Signal, PendingOrder, OrderHistory, BlacklistedCoin, StreamCandleHistory,
    AIOpinionLog, SpeculativeWeightsProposal, ProposalStatus, AutomationRule,
    AITeamRun,
    DealExchangeEvent, DealExchangeLeg,
)
from app.models.soft_block import SoftBlockConfig
from app.models.content import (
    AIProviderCredential, NewsArticle, VideoArticle, ContentSource,
    UserSourceSubscription, ArticleTTS, UserVoiceSubscription,
    UserArticleTTSHistory, UserContentSeenStatus,
)
from app.models.reporting import (
    AccountValueSnapshot, MetricSnapshot, PropFirmState, PropFirmEquitySnapshot,
    ReportGoal, ExpenseItem, GoalProgressSnapshot,
    ReportSchedule, ReportScheduleGoal, Report, AccountTransfer,
)
from app.models.social import (
    Friendship, FriendRequest, BlockedUser,
    GameResult, GameResultPlayer, GameHistoryVisibility,
    Tournament, TournamentPlayer, TournamentDeleteVote,
    ChatChannel, ChatChannelMember, ChatMessage, ChatMessageReaction,
)
from app.models.system import (
    Settings, MarketData, AIBotLog, ScannerLog, IndicatorLog, TelegramSettings,
    AlertRule,
)
from app.models.donations import Donation
from app.models.sharing import (
    AccountMembership, AccountInvitation, AccountMembershipEvent,
)

__all__ = [
    "Base",
    # Auth
    "user_groups", "group_roles", "role_permissions",
    "User", "Group", "Role", "Permission",
    "TrustedDevice", "EmailVerificationToken", "RevokedToken", "ActiveSession",
    "RateLimitAttempt",
    # Trading
    "Account", "Bot", "BotProduct", "BotTemplate", "BotTemplateProduct",
    "BotRebalancerGroup",
    "Position", "Trade", "Signal", "PendingOrder", "OrderHistory", "BlacklistedCoin", "StreamCandleHistory",
    "SoftBlockConfig",
    "AIOpinionLog", "SpeculativeWeightsProposal", "ProposalStatus", "AutomationRule",
    "AITeamRun",
    "DealExchangeEvent", "DealExchangeLeg",
    # Content
    "AIProviderCredential", "NewsArticle", "VideoArticle", "ContentSource",
    "UserSourceSubscription", "ArticleTTS", "UserVoiceSubscription",
    "UserArticleTTSHistory", "UserContentSeenStatus",
    # Reporting
    "AccountValueSnapshot", "MetricSnapshot", "PropFirmState", "PropFirmEquitySnapshot",
    "ReportGoal", "ExpenseItem", "GoalProgressSnapshot",
    "ReportSchedule", "ReportScheduleGoal", "Report", "AccountTransfer",
    # Social
    "Friendship", "FriendRequest", "BlockedUser",
    "GameResult", "GameResultPlayer", "GameHistoryVisibility",
    "Tournament", "TournamentPlayer", "TournamentDeleteVote",
    "ChatChannel", "ChatChannelMember", "ChatMessage", "ChatMessageReaction",
    # System
    "Settings", "MarketData", "AIBotLog", "ScannerLog", "IndicatorLog", "TelegramSettings",
    "AlertRule",
    # Donations
    "Donation",
    # Sharing
    "AccountMembership", "AccountInvitation", "AccountMembershipEvent",
]
