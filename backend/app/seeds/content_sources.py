"""Default content sources, dead-source list, and scraping policies.

Split out of database_seeds.py as part of code-quality Phase 5.1.
"""

import logging

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

logger = logging.getLogger(__name__)


def _apply_source_updates(existing, category, url, scrape_allowed, crawl_delay) -> bool:
    """Apply drift updates to an existing source row. Returns True if changed."""
    changed = False
    if existing.category != category:
        existing.category = category
        changed = True
    if existing.url != url:
        existing.url = url
        changed = True
    if existing.content_scrape_allowed != scrape_allowed:
        existing.content_scrape_allowed = scrape_allowed
        changed = True
    if existing.crawl_delay_seconds != crawl_delay:
        existing.crawl_delay_seconds = crawl_delay
        changed = True
    # Backfill NULL is_enabled/is_system on rows seeded by
    # setup.py's raw SQL INSERT, which never wrote these columns
    # (no DB-level default exists, only the ORM's Python-side
    # default — so raw INSERTs left them NULL). A NULL is_enabled
    # is excluded by news_fetch_service's `.is_(True)` filter,
    # silently dropping the source from every fetch cycle.
    if existing.is_enabled is None:
        existing.is_enabled = True
        changed = True
    if existing.is_system is None:
        existing.is_system = True
        changed = True
    return changed


# Default content sources for news and videos
# Format: (source_key, name, type, url, website, description, channel_id, category)
DEFAULT_CONTENT_SOURCES = [
    # ===== CryptoCurrency =====
    (
        'bitcoin_magazine', 'Bitcoin Magazine', 'news', 'https://bitcoinmagazine.com/feed',
        'https://bitcoinmagazine.com', 'Bitcoin news, analysis & culture', None, 'CryptoCurrency',
    ),
    (
        'beincrypto', 'BeInCrypto', 'news', 'https://beincrypto.com/feed/', 'https://beincrypto.com',
        'Crypto news, guides & price analysis', None, 'CryptoCurrency',
    ),
    (
        'blockworks', 'Blockworks', 'news', 'https://blockworks.co/feed', 'https://blockworks.co',
        'Crypto & DeFi institutional news', None, 'CryptoCurrency',
    ),
    (
        'coindesk', 'CoinDesk', 'news', 'https://www.coindesk.com/arc/outboundfeeds/rss/', 'https://www.coindesk.com',
        'Crypto news & analysis', None, 'CryptoCurrency',
    ),
    (
        'cointelegraph', 'CoinTelegraph', 'news', 'https://cointelegraph.com/rss', 'https://cointelegraph.com',
        'Blockchain & crypto news', None, 'CryptoCurrency',
    ),
    (
        'decrypt', 'Decrypt', 'news', 'https://decrypt.co/feed', 'https://decrypt.co', 'Web3 news & guides', None,
        'CryptoCurrency',
    ),
    (
        'cryptoslate', 'CryptoSlate', 'news', 'https://cryptoslate.com/feed/', 'https://cryptoslate.com',
        'Crypto news & data', None, 'CryptoCurrency',
    ),
    (
        'newsbtc', 'NewsBTC', 'news', 'https://www.newsbtc.com/feed/',
        'https://www.newsbtc.com', 'Bitcoin & crypto news', None, 'CryptoCurrency',
    ),
    (
        'cryptopotato', 'CryptoPotato', 'news', 'https://cryptopotato.com/feed/',
        'https://cryptopotato.com', 'Crypto news & analysis', None, 'CryptoCurrency',
    ),
    (
        'bitcoinist', 'Bitcoinist', 'news', 'https://bitcoinist.com/feed/',
        'https://bitcoinist.com', 'Bitcoin & blockchain news', None, 'CryptoCurrency',
    ),
    (
        'u_today', 'U.Today', 'news', 'https://u.today/rss',
        'https://u.today', 'Crypto market news', None, 'CryptoCurrency',
    ),
    (
        'coinjournal', 'CoinJournal', 'news', 'https://coinjournal.net/feed/',
        'https://coinjournal.net', 'Crypto news & guides', None, 'CryptoCurrency',
    ),
    (
        'the_crypto_basic', 'The Crypto Basic', 'news', 'https://thecryptobasic.com/feed/',
        'https://thecryptobasic.com', 'Crypto news & education', None, 'CryptoCurrency',
    ),
    (
        'crypto_briefing', 'Crypto Briefing', 'news', 'https://cryptobriefing.com/feed/',
        'https://cryptobriefing.com', 'Crypto research & analysis', None, 'CryptoCurrency',
    ),
    (
        'watcher_guru', 'Watcher Guru', 'news', 'https://watcher.guru/news/feed',
        'https://watcher.guru', 'Crypto & finance news', None, 'CryptoCurrency',
    ),
    (
        'blockchain_news', 'Blockchain.News', 'news', 'https://blockchain.news/rss/',
        'https://blockchain.news', 'Blockchain & crypto news', None, 'CryptoCurrency',
    ),
    # CryptoCurrency video sources
    (
        'coin_bureau', 'Coin Bureau', 'video',
        'https://www.youtube.com/feeds/videos.xml?channel_id=UCqK_GSMbpiV8spgD3ZGloSw',
        'https://www.youtube.com/@CoinBureau', 'Educational crypto content & analysis', 'UCqK_GSMbpiV8spgD3ZGloSw',
        'CryptoCurrency',
    ),
    (
        'benjamin_cowen', 'Benjamin Cowen', 'video',
        'https://www.youtube.com/feeds/videos.xml?channel_id=UCRvqjQPSeaWn-uEx-w0XOIg',
        'https://www.youtube.com/@intothecryptoverse', 'Technical analysis & market cycles', 'UCRvqjQPSeaWn-uEx-w0XOIg',
        'CryptoCurrency',
    ),
    (
        'altcoin_daily', 'Altcoin Daily', 'video',
        'https://www.youtube.com/feeds/videos.xml?channel_id=UCbLhGKVY-bJPcawebgtNfbw',
        'https://www.youtube.com/@AltcoinDaily', 'Daily crypto news & updates', 'UCbLhGKVY-bJPcawebgtNfbw',
        'CryptoCurrency',
    ),
    (
        'bankless', 'Bankless', 'video', 'https://www.youtube.com/feeds/videos.xml?channel_id=UCAl9Ld79qaZxp9JzEOwd3aA',
        'https://www.youtube.com/@Bankless', 'Ethereum & DeFi ecosystem', 'UCAl9Ld79qaZxp9JzEOwd3aA', 'CryptoCurrency',
    ),
    (
        'the_defiant', 'The Defiant', 'video',
        'https://www.youtube.com/feeds/videos.xml?channel_id=UCL0J4MLEdLP0-UyLu0hCktg',
        'https://www.youtube.com/@TheDefiant', 'DeFi news & interviews', 'UCL0J4MLEdLP0-UyLu0hCktg', 'CryptoCurrency',
    ),
    (
        'crypto_banter', 'Crypto Banter', 'video',
        'https://www.youtube.com/feeds/videos.xml?channel_id=UCN9Nj4tjXbVTLYWN0EKly_Q',
        'https://www.youtube.com/@CryptoBanter', 'Live crypto shows & trading', 'UCN9Nj4tjXbVTLYWN0EKly_Q',
        'CryptoCurrency',
    ),
    (
        'datadash', 'DataDash', 'video', 'https://www.youtube.com/feeds/videos.xml?channel_id=UCCatR7nWbYrkVXdxXb4cGXw',
        'https://www.youtube.com/@DataDash', 'Macro markets & crypto analysis', 'UCCatR7nWbYrkVXdxXb4cGXw',
        'CryptoCurrency',
    ),
    (
        'cryptosrus', 'CryptosRUs', 'video',
        'https://www.youtube.com/feeds/videos.xml?channel_id=UCI7M65p3A-D3P4v5qW8POxQ',
        'https://www.youtube.com/@CryptosRUs', 'Market analysis & project reviews', 'UCI7M65p3A-D3P4v5qW8POxQ',
        'CryptoCurrency',
    ),
    (
        'the_moon', 'The Moon', 'video', 'https://www.youtube.com/feeds/videos.xml?channel_id=UCc4Rz_T9Sb1w5rqqo9pL1Og',
        'https://www.youtube.com/@TheMoonCarl', 'Daily Bitcoin analysis & news', 'UCc4Rz_T9Sb1w5rqqo9pL1Og',
        'CryptoCurrency',
    ),
    (
        'digital_asset_news', 'Digital Asset News', 'video',
        'https://www.youtube.com/feeds/videos.xml?channel_id=UCJgHxpqfhWEEjYH9cLXqhIQ',
        'https://www.youtube.com/@DigitalAssetNews', 'Bite-sized crypto news updates', 'UCJgHxpqfhWEEjYH9cLXqhIQ',
        'CryptoCurrency',
    ),
    (
        'paul_barron', 'Paul Barron Network', 'video',
        'https://www.youtube.com/feeds/videos.xml?channel_id=UC4VPa7EOvObpyCRI4YKRQRw',
        'https://www.youtube.com/@paulbarronnetwork', 'Tech, AI & crypto intersection', 'UC4VPa7EOvObpyCRI4YKRQRw',
        'CryptoCurrency',
    ),
    (
        'lark_davis', 'Lark Davis', 'video',
        'https://www.youtube.com/feeds/videos.xml?channel_id=UCl2oCaw8hdR_kbqyqd2klIA',
        'https://www.youtube.com/@TheCryptoLark', 'Altcoin analysis & opportunities', 'UCl2oCaw8hdR_kbqyqd2klIA',
        'CryptoCurrency',
    ),
    (
        'pompliano', 'Anthony Pompliano', 'video',
        'https://www.youtube.com/feeds/videos.xml?channel_id=UCevXpeL8cNyAnww-NqJ4m2w',
        'https://www.youtube.com/@AnthonyPompliano', 'Bitcoin advocate & market commentary', 'UCevXpeL8cNyAnww-NqJ4m2w',
        'CryptoCurrency',
    ),
    (
        'whiteboard_crypto', 'Whiteboard Crypto', 'video',
        'https://www.youtube.com/feeds/videos.xml?channel_id=UCsYYksPHiGqXHPoHI-fm5sg',
        'https://www.youtube.com/@WhiteboardCrypto', 'Educational crypto explainers', 'UCsYYksPHiGqXHPoHI-fm5sg',
        'CryptoCurrency',
    ),
    # ===== AI =====
    (
        'openai_blog', 'OpenAI Blog', 'news', 'https://openai.com/blog/rss.xml', 'https://openai.com/blog',
        'OpenAI announcements & research', None, 'AI',
    ),
    (
        'mit_tech_ai', 'MIT Tech Review AI', 'news',
        'https://www.technologyreview.com/topic/artificial-intelligence/feed',
        'https://www.technologyreview.com/topic/artificial-intelligence', 'AI research & industry analysis', None, 'AI',
    ),
    (
        'the_ai_beat', 'VentureBeat AI', 'news', 'https://venturebeat.com/category/ai/feed/',
        'https://venturebeat.com/category/ai', 'Enterprise AI news & analysis', None, 'AI',
    ),
    # AI video sources
    (
        'two_minute_papers', 'Two Minute Papers', 'video',
        'https://www.youtube.com/feeds/videos.xml?channel_id=UCbfYPyITQ-7l4upoX8nvctg',
        'https://www.youtube.com/@TwoMinutePapers', 'AI research explained in short videos', 'UCbfYPyITQ-7l4upoX8nvctg',
        'AI',
    ),
    (
        'ai_explained', 'AI Explained', 'video',
        'https://www.youtube.com/feeds/videos.xml?channel_id=UCNJ1Ymd5yFuUPtn21xtRbbw',
        'https://www.youtube.com/@aiaborz', 'Clear AI news and explanations', 'UCNJ1Ymd5yFuUPtn21xtRbbw', 'AI',
    ),
    (
        'matt_wolfe', 'Matt Wolfe', 'video',
        'https://www.youtube.com/feeds/videos.xml?channel_id=UCJtUOos_MwJa_Ewii-R3cJA',
        'https://www.youtube.com/@maborz', 'AI tools, news & tutorials', 'UCJtUOos_MwJa_Ewii-R3cJA', 'AI',
    ),
    # ===== Finance =====
    (
        'yahoo_finance_news', 'Yahoo Finance', 'news', 'https://finance.yahoo.com/news/rssindex',
        'https://finance.yahoo.com', 'Financial news & market analysis', None, 'Finance',
    ),
    (
        'motley_fool', 'Motley Fool', 'news', 'https://www.fool.com/feeds/index.aspx', 'https://www.fool.com',
        'Investing analysis & stock picks', None, 'Finance',
    ),
    (
        'kiplinger', 'Kiplinger', 'news', 'https://www.kiplinger.com/feed/all', 'https://www.kiplinger.com',
        'Personal finance & investing advice', None, 'Finance',
    ),
    # Finance video sources
    (
        'financial_times', 'Financial Times', 'video',
        'https://www.youtube.com/feeds/videos.xml?channel_id=UCoUxsWakJucWg46KW5RsvPw',
        'https://www.youtube.com/@FinancialTimes', 'Financial news and analysis', 'UCoUxsWakJucWg46KW5RsvPw', 'Finance',
    ),
    (
        'graham_stephan', 'Graham Stephan', 'video',
        'https://www.youtube.com/feeds/videos.xml?channel_id=UCV6KDgJskWaEckne5aPA0aQ',
        'https://www.youtube.com/@GrahamStephan', 'Personal finance & investing', 'UCV6KDgJskWaEckne5aPA0aQ', 'Finance',
    ),
    # ===== World =====
    (
        'bbc_world', 'BBC World', 'news', 'https://feeds.bbci.co.uk/news/world/rss.xml',
        'https://www.bbc.com/news/world', 'BBC international news', None, 'World',
    ),
    (
        'npr_world', 'NPR World', 'news', 'https://feeds.npr.org/1004/rss.xml',
        'https://www.npr.org/sections/world', 'NPR international coverage', None, 'World',
    ),
    (
        'cbs_news_world', 'CBS News World', 'news', 'https://www.cbsnews.com/latest/rss/world',
        'https://www.cbsnews.com/world', 'CBS world news', None, 'World',
    ),
    (
        'nbc_news_world', 'NBC News World', 'news', 'https://feeds.nbcnews.com/nbcnews/public/world',
        'https://www.nbcnews.com/world', 'NBC world news', None, 'World',
    ),
    (
        'abc_news_world', 'ABC News World', 'news', 'https://abcnews.go.com/abcnews/internationalheadlines',
        'https://abcnews.com/international', 'ABC international headlines', None, 'World',
    ),
    (
        'pbs_world', 'PBS NewsHour World', 'news', 'https://www.pbs.org/newshour/feeds/rss/world',
        'https://www.pbs.org/newshour/world', 'PBS world coverage', None, 'World',
    ),
    (
        'voa_news', 'VOA News', 'news', 'https://www.voanews.com/api/z-pqpevi$mqe',
        'https://www.voanews.com', 'Voice of America world news', None, 'World',
    ),
    (
        'global_voices', 'Global Voices', 'news', 'https://globalvoices.org/feed/',
        'https://globalvoices.org', 'Citizen media & global news', None, 'World',
    ),
    (
        'rferl', 'RFE/RL', 'news', 'https://www.rferl.org/api/z-pqpevi$mqe',
        'https://www.rferl.org', 'Radio Free Europe / Radio Liberty', None, 'World',
    ),
    (
        'africanews', 'Africanews', 'news', 'https://www.africanews.com/feed',
        'https://www.africanews.com', 'African continent news', None, 'World',
    ),
    (
        'scmp', 'SCMP', 'news', 'https://www.scmp.com/rss/91/feed',
        'https://www.scmp.com', 'South China Morning Post', None, 'World',
    ),
    # ===== Politics =====
    (
        'npr_politics', 'NPR Politics', 'news', 'https://feeds.npr.org/1014/rss.xml',
        'https://www.npr.org/sections/politics', 'NPR political coverage', None, 'Politics',
    ),
    (
        'the_hill', 'The Hill', 'news', 'https://thehill.com/feed/',
        'https://thehill.com', 'US political news & policy', None, 'Politics',
    ),
    (
        'politico', 'Politico', 'news', 'https://rss.politico.com/politics-news.xml',
        'https://www.politico.com', 'Political news & analysis', None, 'Politics',
    ),
    (
        'cbs_news_politics', 'CBS News Politics', 'news', 'https://www.cbsnews.com/latest/rss/politics',
        'https://www.cbsnews.com/politics', 'CBS political coverage', None, 'Politics',
    ),
    (
        'nbc_news_politics', 'NBC News Politics', 'news',
        'https://feeds.nbcnews.com/nbcnews/public/politics',
        'https://www.nbcnews.com/politics', 'NBC political coverage', None, 'Politics',
    ),
    (
        'abc_news_politics', 'ABC News Politics', 'news', 'https://abcnews.go.com/abcnews/politicsheadlines',
        'https://abcnews.com/politics', 'ABC political headlines', None, 'Politics',
    ),
    (
        'pbs_politics', 'PBS NewsHour Politics', 'news', 'https://www.pbs.org/newshour/feeds/rss/politics',
        'https://www.pbs.org/newshour/politics', 'PBS political coverage', None, 'Politics',
    ),
    (
        'bbc_politics', 'BBC Politics', 'news', 'https://feeds.bbci.co.uk/news/politics/rss.xml',
        'https://www.bbc.com/news/politics', 'BBC UK & global politics', None, 'Politics',
    ),
    # Full-article sources (robots.txt verified)
    (
        'salon_politics', 'Salon Politics', 'news', 'https://www.salon.com/category/politics/feed',
        'https://www.salon.com', 'Progressive news & commentary', None, 'Politics',
    ),
    (
        'propublica', 'ProPublica', 'news', 'https://feeds.propublica.org/propublica/main',
        'https://www.propublica.org', 'Pulitzer-winning investigative journalism', None, 'Politics',
    ),
    (
        'democracy_now', 'Democracy Now!', 'news', 'https://www.democracynow.org/democracynow.rss',
        'https://www.democracynow.org', 'Independent news & analysis', None, 'Politics',
    ),
    (
        'independent_politics', 'The Independent Politics', 'news',
        'https://www.independent.co.uk/news/world/americas/us-politics/rss',
        'https://www.independent.co.uk', 'UK perspective on US politics', None, 'Politics',
    ),
    # ===== Nation (US) =====
    (
        'npr_news', 'NPR News', 'news', 'https://feeds.npr.org/1001/rss.xml', 'https://www.npr.org',
        'US national public radio news', None, 'Nation',
    ),
    (
        'pbs_newshour', 'PBS NewsHour', 'news', 'https://www.pbs.org/newshour/feeds/rss/headlines',
        'https://www.pbs.org/newshour', 'In-depth US news', None, 'Nation',
    ),
    (
        'ap_news', 'AP News', 'news', 'https://feedx.net/rss/ap.xml', 'https://apnews.com',
        'Associated Press top stories', None, 'Nation',
    ),
    (
        'cbs_news_us', 'CBS News US', 'news', 'https://www.cbsnews.com/latest/rss/us',
        'https://www.cbsnews.com/us', 'CBS US news', None, 'Nation',
    ),
    (
        'nbc_news_us', 'NBC News US', 'news', 'https://feeds.nbcnews.com/nbcnews/public/news',
        'https://www.nbcnews.com/us-news', 'NBC US news', None, 'Nation',
    ),
    (
        'abc_news_us', 'ABC News US', 'news', 'https://abcnews.go.com/abcnews/usheadlines',
        'https://abcnews.com/us', 'ABC US headlines', None, 'Nation',
    ),
    # Full-article sources (robots.txt verified)
    (
        'salon', 'Salon', 'news', 'https://www.salon.com/feed/',
        'https://www.salon.com', 'News, politics & culture', None, 'Nation',
    ),
    (
        'independent_nation', 'The Independent US', 'news', 'https://www.independent.co.uk/news/rss',
        'https://www.independent.co.uk', 'UK perspective on US & world news', None, 'Nation',
    ),
    (
        'common_dreams', 'Common Dreams', 'news', 'https://www.commondreams.org/rss.xml',
        'https://www.commondreams.org', 'Progressive US news', None, 'Nation',
    ),
    # ===== Business =====
    (
        'cnbc_business', 'CNBC', 'news',
        'https://search.cnbc.com/rs/search/combinedcms/view.xml?partnerId=wrss01&id=10001147', 'https://www.cnbc.com',
        'Business & financial news', None, 'Business',
    ),
    (
        'business_insider', 'Business Insider', 'news', 'https://www.businessinsider.com/rss',
        'https://www.businessinsider.com', 'Business & tech news', None, 'Business',
    ),
    (
        'bbc_business', 'BBC Business', 'news', 'https://feeds.bbci.co.uk/news/business/rss.xml',
        'https://www.bbc.com/news/business', 'BBC business news', None, 'Business',
    ),
    (
        'npr_business', 'NPR Business', 'news', 'https://feeds.npr.org/1006/rss.xml',
        'https://www.npr.org/sections/business', 'NPR business coverage', None, 'Business',
    ),
    (
        'cbs_news_business', 'CBS MoneyWatch', 'news', 'https://www.cbsnews.com/latest/rss/moneywatch',
        'https://www.cbsnews.com/moneywatch', 'CBS financial news', None, 'Business',
    ),
    (
        'nbc_news_business', 'NBC News Business', 'news',
        'https://feeds.nbcnews.com/nbcnews/public/business',
        'https://www.nbcnews.com/business', 'NBC business news', None, 'Business',
    ),
    (
        'abc_news_business', 'ABC News Money', 'news', 'https://abcnews.go.com/abcnews/moneyheadlines',
        'https://abcnews.com/business', 'ABC business headlines', None, 'Business',
    ),
    (
        'pbs_economy', 'PBS NewsHour Economy', 'news', 'https://www.pbs.org/newshour/feeds/rss/economy',
        'https://www.pbs.org/newshour/economy', 'PBS economic coverage', None, 'Business',
    ),
    (
        'politico_economy', 'Politico Economy', 'news', 'https://rss.politico.com/economy.xml',
        'https://www.politico.com/economy', 'Economic policy news', None, 'Business',
    ),
    (
        'entrepreneur', 'Entrepreneur', 'news', 'https://www.entrepreneur.com/rss-feed/latest',
        'https://www.entrepreneur.com', 'Small-business and entrepreneurship news', None, 'Business',
    ),
    (
        'pymnts', 'PYMNTS', 'news', 'https://www.pymnts.com/feed/',
        'https://www.pymnts.com', 'Payments, fintech, and banking industry news', None, 'Business',
    ),
    # ===== Technology =====
    (
        'engadget', 'Engadget', 'news', 'https://www.engadget.com/rss.xml', 'https://www.engadget.com',
        'Consumer tech news & reviews', None, 'Technology',
    ),
    (
        'ars_technica', 'Ars Technica', 'news', 'https://feeds.arstechnica.com/arstechnica/index',
        'https://arstechnica.com', 'Technology news & analysis', None, 'Technology',
    ),
    (
        'the_verge', 'The Verge', 'news', 'https://www.theverge.com/rss/index.xml', 'https://www.theverge.com',
        'Tech, science & culture', None, 'Technology',
    ),
    (
        'wired', 'Wired', 'news', 'https://www.wired.com/feed/rss', 'https://www.wired.com',
        'Technology & future trends', None, 'Technology',
    ),
    (
        'bbc_tech', 'BBC Tech', 'news', 'https://feeds.bbci.co.uk/news/technology/rss.xml',
        'https://www.bbc.com/news/technology', 'BBC technology news', None, 'Technology',
    ),
    (
        'npr_tech', 'NPR Tech', 'news', 'https://feeds.npr.org/1019/rss.xml',
        'https://www.npr.org/sections/technology', 'NPR technology coverage', None, 'Technology',
    ),
    (
        'cbs_news_tech', 'CBS News Tech', 'news', 'https://www.cbsnews.com/latest/rss/technology',
        'https://www.cbsnews.com/technology', 'CBS tech news', None, 'Technology',
    ),
    (
        'nbc_news_tech', 'NBC News Tech', 'news', 'https://feeds.nbcnews.com/nbcnews/public/tech',
        'https://www.nbcnews.com/tech-media', 'NBC tech news', None, 'Technology',
    ),
    (
        'abc_news_tech', 'ABC News Tech', 'news', 'https://abcnews.go.com/abcnews/technologyheadlines',
        'https://abcnews.com/technology', 'ABC technology headlines', None, 'Technology',
    ),
    (
        'politico_tech', 'Politico Tech', 'news', 'https://rss.politico.com/technology.xml',
        'https://www.politico.com/technology', 'Tech policy news', None, 'Technology',
    ),
    # ===== Entertainment =====
    (
        'variety', 'Variety', 'news', 'https://variety.com/feed/', 'https://variety.com', 'Entertainment industry news',
        None, 'Entertainment',
    ),
    (
        'hollywood_reporter', 'Hollywood Reporter', 'news', 'https://www.hollywoodreporter.com/feed/',
        'https://www.hollywoodreporter.com', 'Movies, TV & entertainment', None, 'Entertainment',
    ),
    (
        'deadline', 'Deadline', 'news', 'https://deadline.com/feed/', 'https://deadline.com',
        'Entertainment industry breaking news', None, 'Entertainment',
    ),
    (
        'bbc_entertainment', 'BBC Entertainment', 'news',
        'https://feeds.bbci.co.uk/news/entertainment_and_arts/rss.xml',
        'https://www.bbc.com/news/entertainment_and_arts', 'BBC entertainment & arts', None, 'Entertainment',
    ),
    (
        'npr_culture', 'NPR Culture', 'news', 'https://feeds.npr.org/1008/rss.xml',
        'https://www.npr.org/sections/culture', 'NPR arts & culture', None, 'Entertainment',
    ),
    (
        'cbs_news_entertainment', 'CBS News Entertainment', 'news',
        'https://www.cbsnews.com/latest/rss/entertainment',
        'https://www.cbsnews.com/entertainment', 'CBS entertainment news', None, 'Entertainment',
    ),
    (
        'abc_news_entertainment', 'ABC News Entertainment', 'news',
        'https://abcnews.go.com/abcnews/entertainmentheadlines',
        'https://abcnews.com/entertainment', 'ABC entertainment headlines', None, 'Entertainment',
    ),
    (
        'pbs_arts', 'PBS NewsHour Arts', 'news', 'https://www.pbs.org/newshour/feeds/rss/arts',
        'https://www.pbs.org/newshour/arts', 'PBS arts coverage', None, 'Entertainment',
    ),
    # Full-article sources (robots.txt verified)
    (
        'salon_entertainment', 'Salon Entertainment', 'news',
        'https://www.salon.com/category/entertainment/feed',
        'https://www.salon.com', 'Entertainment news & culture', None, 'Entertainment',
    ),
    (
        'et_online', 'ET Online', 'news', 'https://www.etonline.com/news/rss',
        'https://www.etonline.com', 'Celebrity & entertainment news', None, 'Entertainment',
    ),
    (
        'independent_entertainment', 'The Independent Entertainment', 'news',
        'https://www.independent.co.uk/arts-entertainment/rss',
        'https://www.independent.co.uk', 'Arts & entertainment coverage', None, 'Entertainment',
    ),
    # ===== Sports =====
    (
        'espn', 'ESPN', 'news', 'https://www.espn.com/espn/rss/news', 'https://www.espn.com', 'Sports news & scores',
        None, 'Sports',
    ),
    (
        'cbs_sports', 'CBS Sports', 'news', 'https://www.cbssports.com/rss/headlines/', 'https://www.cbssports.com',
        'Sports news & scores', None, 'Sports',
    ),
    (
        'yahoo_sports', 'Yahoo Sports', 'news', 'https://sports.yahoo.com/rss/', 'https://sports.yahoo.com',
        'Sports news & analysis', None, 'Sports',
    ),
    (
        'bbc_sport', 'BBC Sport', 'news', 'https://feeds.bbci.co.uk/sport/rss.xml',
        'https://www.bbc.com/sport', 'BBC sports coverage', None, 'Sports',
    ),
    (
        'npr_sports', 'NPR Sports', 'news', 'https://feeds.npr.org/1055/rss.xml',
        'https://www.npr.org/sections/sports', 'NPR sports coverage', None, 'Sports',
    ),
    (
        'abc_news_sports', 'ABC News Sports', 'news', 'https://abcnews.go.com/abcnews/sportsheadlines',
        'https://abcnews.com/sports', 'ABC sports headlines', None, 'Sports',
    ),
    # Full-article sources (robots.txt verified)
    (
        'sports_illustrated', 'Sports Illustrated', 'news', 'https://www.si.com/feed',
        'https://www.si.com', 'Iconic sports journalism', None, 'Sports',
    ),
    (
        'independent_sports', 'The Independent Sports', 'news',
        'https://www.independent.co.uk/sport/rss',
        'https://www.independent.co.uk', 'UK sports coverage', None, 'Sports',
    ),
    # ===== Science =====
    (
        'science_daily', 'Science Daily', 'news', 'https://www.sciencedaily.com/rss/all.xml',
        'https://www.sciencedaily.com', 'Breaking science news', None, 'Science',
    ),
    (
        'nasa', 'NASA', 'news', 'https://www.nasa.gov/rss/dyn/breaking_news.rss', 'https://www.nasa.gov',
        'Space & science updates', None, 'Science',
    ),
    (
        'quanta_magazine', 'Quanta Magazine', 'news', 'https://www.quantamagazine.org/feed/',
        'https://www.quantamagazine.org', 'Math, physics & CS research', None, 'Science',
    ),
    (
        'sciencealert', 'ScienceAlert', 'news', 'https://www.sciencealert.com/feed',
        'https://www.sciencealert.com', 'Science news & discoveries', None, 'Science',
    ),
    (
        'futurism', 'Futurism', 'news', 'https://futurism.com/feed',
        'https://futurism.com', 'Science & future tech', None, 'Science',
    ),
    (
        'live_science', 'Live Science', 'news', 'https://www.livescience.com/feeds/all',
        'https://www.livescience.com', 'Science news & features', None, 'Science',
    ),
    (
        'space_com', 'Space.com', 'news', 'https://www.space.com/feeds/all',
        'https://www.space.com', 'Space & astronomy news', None, 'Science',
    ),
    (
        'smithsonian', 'Smithsonian Magazine', 'news', 'https://www.smithsonianmag.com/rss/latest_articles/',
        'https://www.smithsonianmag.com', 'Science, history & culture', None, 'Science',
    ),
    (
        'bbc_science', 'BBC Science', 'news', 'https://feeds.bbci.co.uk/news/science_and_environment/rss.xml',
        'https://www.bbc.com/news/science_and_environment', 'BBC science & environment news', None, 'Science',
    ),
    (
        'npr_science', 'NPR Science', 'news', 'https://feeds.npr.org/1007/rss.xml',
        'https://www.npr.org/sections/science', 'NPR science coverage', None, 'Science',
    ),
    (
        'cbs_news_science', 'CBS News Science', 'news', 'https://www.cbsnews.com/latest/rss/science',
        'https://www.cbsnews.com/science', 'CBS News science reporting', None, 'Science',
    ),
    (
        'nbc_news_science', 'NBC News Science', 'news',
        'https://feeds.nbcnews.com/nbcnews/public/science',
        'https://www.nbcnews.com/science', 'NBC News science coverage', None, 'Science',
    ),
    (
        'pbs_science', 'PBS NewsHour Science', 'news', 'https://www.pbs.org/newshour/feeds/rss/science',
        'https://www.pbs.org/newshour/science', 'PBS science reporting', None, 'Science',
    ),
    # ===== Health =====
    (
        'stat_news', 'STAT News', 'news', 'https://www.statnews.com/feed/', 'https://www.statnews.com',
        'Health & pharma reporting', None, 'Health',
    ),
    (
        'npr_health', 'NPR Health', 'news', 'https://feeds.npr.org/103537970/rss.xml',
        'https://www.npr.org/sections/health', 'Public health news', None, 'Health',
    ),
    (
        'science_daily_health', 'Science Daily Health', 'news', 'https://www.sciencedaily.com/rss/health_medicine.xml',
        'https://www.sciencedaily.com', 'Health & medicine research', None, 'Health',
    ),
    (
        'the_lancet', 'The Lancet', 'news', 'https://www.thelancet.com/rssfeed/lancet_online.xml',
        'https://www.thelancet.com', 'Medical journal articles', None, 'Health',
    ),
    (
        'nature_medicine', 'Nature Medicine', 'news', 'https://www.nature.com/nm.rss', 'https://www.nature.com/nm',
        'Medical research journal', None, 'Health',
    ),
    (
        'genetic_engineering_news', 'Genetic Engineering News', 'news', 'https://www.genengnews.com/feed/',
        'https://www.genengnews.com', 'Genetics & biotech news', None, 'Health',
    ),
    (
        'who_news', 'WHO News', 'news', 'https://www.who.int/rss-feeds/news-english.xml', 'https://www.who.int',
        'World Health Organization', None, 'Health',
    ),
    (
        'nutrition_org', 'Nutrition.org', 'news', 'https://nutrition.org/feed/', 'https://nutrition.org',
        'Nutrition science & research', None, 'Health',
    ),
    (
        'self_wellness', 'SELF', 'news', 'https://www.self.com/feed/rss', 'https://www.self.com', 'Wellness & fitness',
        None, 'Health',
    ),
    (
        'bbc_health', 'BBC Health', 'news', 'https://feeds.bbci.co.uk/news/health/rss.xml',
        'https://www.bbc.com/news/health', 'BBC health news', None, 'Health',
    ),
    (
        'cbs_news_health', 'CBS News Health', 'news', 'https://www.cbsnews.com/latest/rss/health',
        'https://www.cbsnews.com/health', 'CBS News health reporting', None, 'Health',
    ),
    (
        'nbc_news_health', 'NBC News Health', 'news',
        'https://feeds.nbcnews.com/nbcnews/public/health',
        'https://www.nbcnews.com/health', 'NBC News health coverage', None, 'Health',
    ),
    (
        'abc_news_health', 'ABC News Health', 'news', 'https://abcnews.go.com/abcnews/healthheadlines',
        'https://abcnews.go.com/Health', 'ABC News health reporting', None, 'Health',
    ),
    (
        'pbs_health', 'PBS NewsHour Health', 'news', 'https://www.pbs.org/newshour/feeds/rss/health',
        'https://www.pbs.org/newshour/health', 'PBS health reporting', None, 'Health',
    ),
    (
        'politico_healthcare', 'Politico Healthcare', 'news', 'https://rss.politico.com/healthcare.xml',
        'https://www.politico.com/healthcare', 'Healthcare policy news', None, 'Health',
    ),
    # ===== World video sources =====
    (
        'wion', 'WION', 'video', 'https://www.youtube.com/feeds/videos.xml?channel_id=UCWEIPvoxRwn6llPOIn555rQ',
        'https://www.youtube.com/@WIONews', 'World Is One News - international coverage', 'UCWEIPvoxRwn6llPOIn555rQ',
        'World',
    ),
    (
        'dw_news', 'DW News', 'video', 'https://www.youtube.com/feeds/videos.xml?channel_id=UCknLrEdhRCp1aegoMqRaCZg',
        'https://www.youtube.com/@daborintv', 'Deutsche Welle international news', 'UCknLrEdhRCp1aegoMqRaCZg', 'World',
    ),
    (
        'channel4_news', 'Channel 4 News', 'video',
        'https://www.youtube.com/feeds/videos.xml?channel_id=UCTrQ7HXWRRxr7OsOtodr2_w',
        'https://www.youtube.com/@Channel4News', 'UK-based international news coverage', 'UCTrQ7HXWRRxr7OsOtodr2_w',
        'World',
    ),
    # ===== Nation (US) video sources =====
    (
        'pbs_newshour_yt', 'PBS NewsHour', 'video',
        'https://www.youtube.com/feeds/videos.xml?channel_id=UC6ZFN9Tx6xh-skXCuRHCDpQ',
        'https://www.youtube.com/@PBSNewsHour', 'In-depth US national news', 'UC6ZFN9Tx6xh-skXCuRHCDpQ', 'Nation',
    ),
    (
        'nbc_news', 'NBC News', 'video', 'https://www.youtube.com/feeds/videos.xml?channel_id=UCeY0bbntWzzVIaj2z3QigXg',
        'https://www.youtube.com/@NBCNews', 'Major US network news', 'UCeY0bbntWzzVIaj2z3QigXg', 'Nation',
    ),
    (
        'abc_news', 'ABC News', 'video', 'https://www.youtube.com/feeds/videos.xml?channel_id=UCBi2mrWuNuyYy4gbM6fU18Q',
        'https://www.youtube.com/@ABCNews', 'Major US network news', 'UCBi2mrWuNuyYy4gbM6fU18Q', 'Nation',
    ),
    # ===== Business video sources =====
    (
        'cnbc_yt', 'CNBC', 'video', 'https://www.youtube.com/feeds/videos.xml?channel_id=UCvJJ_dzjViJCoLf5uKUTwoA',
        'https://www.youtube.com/@CNBC', 'Business and financial news', 'UCvJJ_dzjViJCoLf5uKUTwoA', 'Business',
    ),
    (
        'bloomberg', 'Bloomberg Television', 'video',
        'https://www.youtube.com/feeds/videos.xml?channel_id=UCIALMKvObZNtJ6AmdCLP7Lg',
        'https://www.youtube.com/@bloombergtv', 'Global business and financial news', 'UCIALMKvObZNtJ6AmdCLP7Lg',
        'Business',
    ),
    (
        'yahoo_finance', 'Yahoo Finance', 'video',
        'https://www.youtube.com/feeds/videos.xml?channel_id=UCEAZeUIeJs0IjQiqTCdVSIg',
        'https://www.youtube.com/@YahooFinance', 'Financial news and market analysis', 'UCEAZeUIeJs0IjQiqTCdVSIg',
        'Business',
    ),
    # ===== Technology video sources =====
    (
        'mkbhd', 'Marques Brownlee', 'video',
        'https://www.youtube.com/feeds/videos.xml?channel_id=UCBJycsmduvYEL83R_U4JriQ',
        'https://www.youtube.com/@mkbhd', 'Tech reviews and commentary', 'UCBJycsmduvYEL83R_U4JriQ', 'Technology',
    ),
    (
        'linus_tech_tips', 'Linus Tech Tips', 'video',
        'https://www.youtube.com/feeds/videos.xml?channel_id=UCXuqSBlHAE6Xw-yeJA0Tunw',
        'https://www.youtube.com/@LinusTechTips', 'Tech reviews and builds', 'UCXuqSBlHAE6Xw-yeJA0Tunw', 'Technology',
    ),
    (
        'the_verge_yt', 'The Verge', 'video',
        'https://www.youtube.com/feeds/videos.xml?channel_id=UCddiUEpeqJcYeBxX1IVBKvQ',
        'https://www.youtube.com/@TheVerge', 'Technology news and reviews', 'UCddiUEpeqJcYeBxX1IVBKvQ', 'Technology',
    ),
    # ===== Entertainment video sources =====
    (
        'screen_junkies', 'Screen Junkies', 'video',
        'https://www.youtube.com/feeds/videos.xml?channel_id=UCOpcACMWblDls9Z6GERVi1A',
        'https://www.youtube.com/@ScreenJunkies', 'Movie commentary and Honest Trailers', 'UCOpcACMWblDls9Z6GERVi1A',
        'Entertainment',
    ),
    (
        'collider', 'Collider', 'video', 'https://www.youtube.com/feeds/videos.xml?channel_id=UC5hX0jtOEAobccb2dvSnYbw',
        'https://www.youtube.com/@Collider', 'Movies and TV discussion', 'UC5hX0jtOEAobccb2dvSnYbw', 'Entertainment',
    ),
    (
        'ign', 'IGN', 'video', 'https://www.youtube.com/feeds/videos.xml?channel_id=UCKy1dAqELo0zrOtPkf0eTMw',
        'https://www.youtube.com/@IGN', 'Gaming and entertainment news', 'UCKy1dAqELo0zrOtPkf0eTMw', 'Entertainment',
    ),
    # ===== Sports video sources =====
    (
        'espn_yt', 'ESPN', 'video', 'https://www.youtube.com/feeds/videos.xml?channel_id=UCiWLfSweyRNmLpgEHekhoAg',
        'https://www.youtube.com/@espn', 'Sports news and highlights', 'UCiWLfSweyRNmLpgEHekhoAg', 'Sports',
    ),
    (
        'cbs_sports_yt', 'CBS Sports', 'video',
        'https://www.youtube.com/feeds/videos.xml?channel_id=UCja8sZ2T4ylIqjggA1Zuukg',
        'https://www.youtube.com/@CBSSports', 'Sports coverage and analysis', 'UCja8sZ2T4ylIqjggA1Zuukg', 'Sports',
    ),
    (
        'pat_mcafee', 'The Pat McAfee Show', 'video',
        'https://www.youtube.com/feeds/videos.xml?channel_id=UCxcTeAKWJca6XyJ37_ZoKIQ',
        'https://www.youtube.com/@ThePatMcAfeeShow', 'Sports talk and commentary', 'UCxcTeAKWJca6XyJ37_ZoKIQ', 'Sports',
    ),
    # ===== Science video sources =====
    (
        'veritasium', 'Veritasium', 'video',
        'https://www.youtube.com/feeds/videos.xml?channel_id=UCHnyfMqiRRG1u-2MsSQLbXA',
        'https://www.youtube.com/@veritasium', 'Science education and experiments', 'UCHnyfMqiRRG1u-2MsSQLbXA',
        'Science',
    ),
    (
        'kurzgesagt', 'Kurzgesagt', 'video',
        'https://www.youtube.com/feeds/videos.xml?channel_id=UCsXVk37bltHxD1rDPwtNM8Q',
        'https://www.youtube.com/@kurzgesagt', 'Animated science explainers', 'UCsXVk37bltHxD1rDPwtNM8Q', 'Science',
    ),
    (
        'smarter_every_day', 'SmarterEveryDay', 'video',
        'https://www.youtube.com/feeds/videos.xml?channel_id=UC6107grRI4m0o2-emgoDnAA',
        'https://www.youtube.com/@smartereveryday', 'Science and engineering exploration', 'UC6107grRI4m0o2-emgoDnAA',
        'Science',
    ),
    # ===== Health video sources =====
    (
        'doctor_mike', 'Doctor Mike', 'video',
        'https://www.youtube.com/feeds/videos.xml?channel_id=UC0QHWhjbe5fGJEPz3sVb6nw',
        'https://www.youtube.com/@DoctorMike', 'Medical education and health advice', 'UC0QHWhjbe5fGJEPz3sVb6nw',
        'Health',
    ),
    (
        'medlife_crisis', 'Medlife Crisis', 'video',
        'https://www.youtube.com/feeds/videos.xml?channel_id=UCgRBRE1DUP2w7HTH9j_L4OQ',
        'https://www.youtube.com/@MedlifeCrisis', 'Medical topics from a cardiologist', 'UCgRBRE1DUP2w7HTH9j_L4OQ',
        'Health',
    ),
    (
        'dr_eric_berg', 'Dr. Eric Berg DC', 'video',
        'https://www.youtube.com/feeds/videos.xml?channel_id=UC3w193M5tYPJqF0Hi-7U-2g',
        'https://www.youtube.com/@drberg', 'Health and nutrition advice', 'UC3w193M5tYPJqF0Hi-7U-2g', 'Health',
    ),
]

# Dead sources to remove on startup (replaced with working alternatives)
DEAD_SOURCES = [
    'reuters_world', 'techcrunch', 'ew', 'bleacher_report',
    'medical_news_today', 'healthline', 'webmd',
    'medical_xpress',  # IP-banned our EC2; still 400 as of 2026-02-19. Re-test after 2026-02-26.
    # Dropped in robots.txt audit — explicit legal/ToS prohibitions or broken feeds
    'reddit_artificial', 'reddit_bitcoin', 'reddit_crypto',
    'guardian_world', 'al_jazeera',
    'new_scientist', 'theblock',
    # CNN RSS feeds frozen since August 2024 — rss.cnn.com returns stale content
    'cnn_world', 'cnn_politics', 'cnn_us', 'cnn_business',
    'cnn_tech', 'cnn_entertainment', 'cnn_health',
]

# Per-source scraping policies based on robots.txt audit.
# Default (not listed) = scrape allowed, 0 delay.
# 'scrape': False  → RSS-only, never fetch article body
# 'delay': N       → minimum seconds between fetches from same domain
SOURCE_SCRAPE_POLICIES = {
    # RSS-only (robots.txt blocks AI bots/scrapers)
    'coindesk': {'scrape': False},
    'mit_tech_ai': {'scrape': False},
    'the_ai_beat': {'scrape': False},
    'yahoo_finance_news': {'scrape': False},
    'npr_news': {'scrape': False},
    'npr_health': {'scrape': False},
    'ap_news': {'scrape': False},
    'cnbc_business': {'scrape': False},
    'engadget': {'scrape': False},
    'ars_technica': {'scrape': False},
    'the_verge': {'scrape': False},
    'wired': {'scrape': False},
    'variety': {'scrape': False},
    'hollywood_reporter': {'scrape': False},
    'deadline': {'scrape': False},
    'espn': {'scrape': False},
    'yahoo_sports': {'scrape': False},
    'stat_news': {'scrape': False},
    'the_lancet': {'scrape': False, 'delay': 1},
    'nature_medicine': {'scrape': False},
    'self_wellness': {'scrape': False},
    'business_insider': {'scrape': False},
    'genetic_engineering_news': {'scrape': False, 'delay': 10},
    'who_news': {'scrape': False},
    'pbs_newshour': {'delay': 1},  # Reclassified: robots.txt allows our user-agent
    'cbs_sports': {},  # Reclassified: robots.txt only blocks GPTBot, not ZenithGrid
    # BBC — main site blocks scrapers; RSS via feeds.bbci.co.uk is fine
    'bbc_world': {'scrape': False},
    'bbc_politics': {'scrape': False},
    'bbc_business': {'scrape': False},
    'bbc_tech': {'scrape': False},
    'bbc_entertainment': {'scrape': False},
    'bbc_sport': {'scrape': False},
    'bbc_science': {'scrape': False},
    'bbc_health': {'scrape': False},
    # NPR — additional category feeds (npr_news & npr_health already above)
    'npr_world': {'scrape': False},
    'npr_politics': {'scrape': False},
    'npr_business': {'scrape': False},
    'npr_tech': {'scrape': False},
    'npr_culture': {'scrape': False},
    'npr_sports': {'scrape': False},
    'npr_science': {'scrape': False},
    # CBS News — robots.txt only blocks GPTBot/MAZBot/panscient/proximic, not ZenithGrid
    'cbs_news_world': {'scrape': False},
    'cbs_news_politics': {},  # Reclassified for full-article coverage
    'cbs_news_us': {},  # Reclassified for full-article coverage
    'cbs_news_business': {'scrape': False},
    'cbs_news_tech': {'scrape': False},
    'cbs_news_entertainment': {},  # Reclassified for full-article coverage
    'cbs_news_science': {'scrape': False},
    'cbs_news_health': {'scrape': False},
    # NBC News — blocks scrapers
    'nbc_news_world': {'scrape': False},
    'nbc_news_politics': {'scrape': False},
    'nbc_news_us': {'scrape': False},
    'nbc_news_business': {'scrape': False},
    'nbc_news_tech': {'scrape': False},
    'nbc_news_science': {'scrape': False},
    'nbc_news_health': {'scrape': False},
    # ABC News — blocks scrapers
    'abc_news_world': {'scrape': False},
    'abc_news_politics': {'scrape': False},
    'abc_news_us': {'scrape': False},
    'abc_news_business': {'scrape': False},
    'abc_news_tech': {'scrape': False},
    'abc_news_entertainment': {'scrape': False},
    'abc_news_sports': {'scrape': False},
    'abc_news_health': {'scrape': False},
    # PBS — no AI bot blocks in robots.txt, 1s crawl delay
    'pbs_world': {'scrape': False, 'delay': 1},
    'pbs_politics': {'delay': 1},  # Reclassified for full-article coverage
    'pbs_economy': {'scrape': False, 'delay': 1},
    'pbs_arts': {'delay': 1},  # Reclassified for full-article coverage
    'pbs_science': {'scrape': False, 'delay': 1},
    'pbs_health': {'scrape': False, 'delay': 1},
    # The Hill — blocks scrapers
    'the_hill': {'scrape': False},
    # Politico — blocks scrapers
    'politico': {'scrape': False},
    'politico_economy': {'scrape': False},
    'politico_tech': {'scrape': False},
    'politico_healthcare': {'scrape': False},
    # Permissive but with crawl delays
    'bitcoin_magazine': {'delay': 5},
    'global_voices': {'delay': 10},
    'scmp': {'delay': 10},
    'blockchain_news': {'delay': 1},
    # New full-article sources with crawl delays
    'democracy_now': {'delay': 10},  # CC BY-NC-ND 3.0, requires 10s crawl delay
}


async def seed_default_sources(async_session_maker):
    """Seed default content sources, adding any missing sources."""
    from app.models import ContentSource

    async with async_session_maker() as db:
        # Remove dead sources that have been replaced
        removed = 0
        for dead_key in DEAD_SOURCES:
            result = await db.execute(
                select(ContentSource).where(ContentSource.source_key == dead_key)
            )
            dead_source = result.scalars().first()
            if dead_source:
                await db.delete(dead_source)
                removed += 1
        if removed > 0:
            logger.info(f"Removed {removed} dead content sources")

        # Get existing source keys
        result = await db.execute(select(ContentSource.source_key))
        existing_keys = set(result.scalars().all())

        # Insert missing sources and update category/policies on existing ones.
        # Each insert runs in its own savepoint: web + trader boot together
        # and seed concurrently, so a new key can be inserted by the other
        # process between our check and our commit. The loser rolls back just
        # its row and adopts the winner instead of failing the whole seed
        # (and the startup) with IntegrityError.
        added = 0
        updated = 0
        for source_key, name, source_type, url, website, description, channel_id, category in DEFAULT_CONTENT_SOURCES:
            policy = SOURCE_SCRAPE_POLICIES.get(source_key, {})
            scrape_allowed = policy.get('scrape', True)
            crawl_delay = policy.get('delay', 0)

            if source_key not in existing_keys:
                try:
                    async with db.begin_nested():
                        db.add(ContentSource(
                            source_key=source_key,
                            name=name,
                            type=source_type,
                            url=url,
                            website=website,
                            description=description,
                            channel_id=channel_id,
                            is_system=True,
                            is_enabled=True,
                            category=category,
                            content_scrape_allowed=scrape_allowed,
                            crawl_delay_seconds=crawl_delay,
                        ))
                        await db.flush()
                    added += 1
                    existing_keys.add(source_key)
                except IntegrityError:
                    logger.info(f"Content source {source_key} was seeded concurrently; adopting existing row")

            # Update category, URL, and scrape policies on existing sources
            result = await db.execute(
                select(ContentSource).where(ContentSource.source_key == source_key)
            )
            existing = result.scalars().first()
            if existing:
                if _apply_source_updates(existing, category, url, scrape_allowed, crawl_delay):
                    updated += 1

        await db.commit()
        if added > 0:
            logger.info(f"Seeded {added} new content sources")
        if updated > 0:
            logger.info(f"Updated category on {updated} existing sources")
