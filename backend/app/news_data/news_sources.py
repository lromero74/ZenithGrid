"""
News and video source configurations.

Categories:
- CryptoCurrency: Crypto-specific news and videos
- AI: Artificial intelligence news and research
- Finance: Traditional finance, markets, and investing
- World: International news
- Politics: Political news and policy
- Nation: US national news
- Business: Business and finance
- Technology: Tech industry news
- Entertainment: Movies, TV, music
- Sports: Sports news
- Science: Scientific discoveries
- Health: Health and medical news
"""

# Available news categories
NEWS_CATEGORIES = [
    "CryptoCurrency",
    "AI",
    "Finance",
    "World",
    "Politics",
    "Nation",
    "Business",
    "Technology",
    "Entertainment",
    "Sports",
    "Science",
    "Health",
]

# News sources configuration
NEWS_SOURCES = {
    # ===== CryptoCurrency =====
    "bitcoin_magazine": {
        "name": "Bitcoin Magazine",
        "url": "https://bitcoinmagazine.com/feed",
        "type": "rss",
        "website": "https://bitcoinmagazine.com",
        "category": "CryptoCurrency",
    },

    "beincrypto": {
        "name": "BeInCrypto",
        "url": "https://beincrypto.com/feed/",
        "type": "rss",
        "website": "https://beincrypto.com",
        "category": "CryptoCurrency",
    },

    "blockworks": {
        "name": "Blockworks",
        "url": "https://blockworks.com/feed",
        "type": "rss",
        "website": "https://blockworks.com",
        "category": "CryptoCurrency",
    },

    "coindesk": {
        "name": "CoinDesk",
        "url": "https://www.coindesk.com/arc/outboundfeeds/rss/",
        "type": "rss",
        "website": "https://www.coindesk.com",
        "category": "CryptoCurrency",
    },

    "cointelegraph": {
        "name": "CoinTelegraph",
        "url": "https://cointelegraph.com/rss",
        "type": "rss",
        "website": "https://cointelegraph.com",
        "category": "CryptoCurrency",
    },

    "decrypt": {
        "name": "Decrypt",
        "url": "https://decrypt.co/feed",
        "type": "rss",
        "website": "https://decrypt.co",
        "category": "CryptoCurrency",
    },

    "cryptoslate": {
        "name": "CryptoSlate",
        "url": "https://cryptoslate.com/feed/",
        "type": "rss",
        "website": "https://cryptoslate.com",
        "category": "CryptoCurrency",
    },

    "newsbtc": {
        "name": "NewsBTC",
        "url": "https://www.newsbtc.com/feed/",
        "type": "rss",
        "website": "https://www.newsbtc.com",
        "category": "CryptoCurrency",
    },

    "cryptopotato": {
        "name": "CryptoPotato",
        "url": "https://cryptopotato.com/feed/",
        "type": "rss",
        "website": "https://cryptopotato.com",
        "category": "CryptoCurrency",
    },

    "bitcoinist": {
        "name": "Bitcoinist",
        "url": "https://bitcoinist.com/feed/",
        "type": "rss",
        "website": "https://bitcoinist.com",
        "category": "CryptoCurrency",
    },

    "u_today": {
        "name": "U.Today",
        "url": "https://u.today/rss.php",
        "type": "rss",
        "website": "https://u.today",
        "category": "CryptoCurrency",
    },

    "coinjournal": {
        "name": "CoinJournal",
        "url": "https://coinjournal.net/feed/",
        "type": "rss",
        "website": "https://coinjournal.net",
        "category": "CryptoCurrency",
    },

    "crypto_briefing": {
        "name": "Crypto Briefing",
        "url": "https://cryptobriefing.com/feed/",
        "type": "rss",
        "website": "https://cryptobriefing.com",
        "category": "CryptoCurrency",
    },

    "blockchain_news": {
        "name": "Blockchain.News",
        "url": "https://blockchain.news/rss/",
        "type": "rss",
        "website": "https://blockchain.news",
        "category": "CryptoCurrency",
    },

    # ===== AI =====
    "openai_blog": {
        "name": "OpenAI Blog",
        "url": "https://openai.com/news/rss.xml",
        "type": "rss",
        "website": "https://openai.com/blog",
        "category": "AI",
    },

    "mit_tech_ai": {
        "name": "MIT Tech Review AI",
        "url": "https://www.technologyreview.com/topic/artificial-intelligence/feed",
        "type": "rss",
        "website": "https://www.technologyreview.com/topic/artificial-intelligence",
        "category": "AI",
    },

    # ===== Finance =====
    "marketwatch_top_stories": {
        "name": "MarketWatch Top Stories",
        "url": "https://feeds.content.dowjones.io/public/rss/mw_topstories",
        "type": "rss",
        "website": "https://www.marketwatch.com",
        "category": "Finance",
    },

    "motley_fool": {
        "name": "Motley Fool",
        "url": "https://www.fool.com/feeds/index.aspx",
        "type": "rss",
        "website": "https://www.fool.com",
        "category": "Finance",
    },

    "kiplinger": {
        "name": "Kiplinger",
        "url": "https://www.kiplinger.com/feed/all",
        "type": "rss",
        "website": "https://www.kiplinger.com",
        "category": "Finance",
    },

    # ===== World =====
    "bbc_world": {
        "name": "BBC World",
        "url": "https://feeds.bbci.co.uk/news/world/rss.xml",
        "type": "rss",
        "website": "https://www.bbc.com/news/world",
        "category": "World",
    },

    "npr_world": {
        "name": "NPR World",
        "url": "https://feeds.npr.org/1004/rss.xml",
        "type": "rss",
        "website": "https://www.npr.org/sections/world",
        "category": "World",
    },

    "cbs_news_world": {
        "name": "CBS News World",
        "url": "https://www.cbsnews.com/latest/rss/world",
        "type": "rss",
        "website": "https://www.cbsnews.com/world",
        "category": "World",
    },

    "nbc_news_world": {
        "name": "NBC News World",
        "url": "https://feeds.nbcnews.com/nbcnews/public/world",
        "type": "rss",
        "website": "https://www.nbcnews.com/world",
        "category": "World",
    },

    "abc_news_world": {
        "name": "ABC News World",
        "url": "https://abcnews.go.com/abcnews/internationalheadlines",
        "type": "rss",
        "website": "https://abcnews.com/international",
        "category": "World",
    },

    "pbs_world": {
        "name": "PBS NewsHour World",
        "url": "https://www.pbs.org/newshour/feeds/rss/world",
        "type": "rss",
        "website": "https://www.pbs.org/newshour/world",
        "category": "World",
    },

    "global_voices": {
        "name": "Global Voices",
        "url": "https://globalvoices.org/feed/",
        "type": "rss",
        "website": "https://globalvoices.org",
        "category": "World",
    },

    "africanews": {
        "name": "Africanews",
        "url": "https://www.africanews.com/feed",
        "type": "rss",
        "website": "https://www.africanews.com",
        "category": "World",
    },

    "scmp": {
        "name": "SCMP",
        "url": "https://www.scmp.com/rss/91/feed",
        "type": "rss",
        "website": "https://www.scmp.com",
        "category": "World",
    },

    "un_news": {
        "name": "UN News",
        "url": "https://news.un.org/feed/subscribe/en/news/all/rss.xml",
        "type": "rss",
        "website": "https://news.un.org",
        "category": "World",
    },

    # ===== Politics =====
    "npr_politics": {
        "name": "NPR Politics",
        "url": "https://feeds.npr.org/1014/rss.xml",
        "type": "rss",
        "website": "https://www.npr.org/sections/politics",
        "category": "Politics",
    },

    "the_hill": {
        "name": "The Hill",
        "url": "https://thehill.com/feed/",
        "type": "rss",
        "website": "https://thehill.com",
        "category": "Politics",
    },

    "politico": {
        "name": "Politico",
        "url": "https://rss.politico.com/politics-news.xml",
        "type": "rss",
        "website": "https://www.politico.com",
        "category": "Politics",
    },

    "cbs_news_politics": {
        "name": "CBS News Politics",
        "url": "https://www.cbsnews.com/latest/rss/politics",
        "type": "rss",
        "website": "https://www.cbsnews.com/politics",
        "category": "Politics",
    },

    "nbc_news_politics": {
        "name": "NBC News Politics",
        "url": "https://feeds.nbcnews.com/nbcnews/public/politics",
        "type": "rss",
        "website": "https://www.nbcnews.com/politics",
        "category": "Politics",
    },

    "abc_news_politics": {
        "name": "ABC News Politics",
        "url": "https://abcnews.go.com/abcnews/politicsheadlines",
        "type": "rss",
        "website": "https://abcnews.com/politics",
        "category": "Politics",
    },

    "pbs_politics": {
        "name": "PBS NewsHour Politics",
        "url": "https://www.pbs.org/newshour/feeds/rss/politics",
        "type": "rss",
        "website": "https://www.pbs.org/newshour/politics",
        "category": "Politics",
    },

    "bbc_politics": {
        "name": "BBC Politics",
        "url": "https://feeds.bbci.co.uk/news/politics/rss.xml",
        "type": "rss",
        "website": "https://www.bbc.com/news/politics",
        "category": "Politics",
    },

    "propublica": {
        "name": "ProPublica",
        "url": "https://feeds.propublica.org/propublica/main",
        "type": "rss",
        "website": "https://www.propublica.org",
        "category": "Politics",
    },

    "democracy_now": {
        "name": "Democracy Now!",
        "url": "https://www.democracynow.org/democracynow.rss",
        "type": "rss",
        "website": "https://www.democracynow.org",
        "category": "Politics",
    },

    "independent_politics": {
        "name": "The Independent Politics",
        "url": "https://www.independent.co.uk/news/world/americas/us-politics/rss",
        "type": "rss",
        "website": "https://www.independent.co.uk",
        "category": "Politics",
    },

    # ===== Nation =====
    "npr_news": {
        "name": "NPR News",
        "url": "https://feeds.npr.org/1001/rss.xml",
        "type": "rss",
        "website": "https://www.npr.org",
        "category": "Nation",
    },

    "pbs_newshour": {
        "name": "PBS NewsHour",
        "url": "https://www.pbs.org/newshour/feeds/rss/headlines",
        "type": "rss",
        "website": "https://www.pbs.org/newshour",
        "category": "Nation",
    },

    "cbs_news_us": {
        "name": "CBS News US",
        "url": "https://www.cbsnews.com/latest/rss/us",
        "type": "rss",
        "website": "https://www.cbsnews.com/us",
        "category": "Nation",
    },

    "nbc_news_us": {
        "name": "NBC News US",
        "url": "https://feeds.nbcnews.com/nbcnews/public/news",
        "type": "rss",
        "website": "https://www.nbcnews.com/us-news",
        "category": "Nation",
    },

    "abc_news_us": {
        "name": "ABC News US",
        "url": "https://abcnews.go.com/abcnews/usheadlines",
        "type": "rss",
        "website": "https://abcnews.com/us",
        "category": "Nation",
    },

    "independent_nation": {
        "name": "The Independent US",
        "url": "https://www.independent.co.uk/news/rss",
        "type": "rss",
        "website": "https://www.independent.co.uk",
        "category": "Nation",
    },

    "common_dreams": {
        "name": "Common Dreams",
        "url": "https://www.commondreams.org/feeds/feed.rss",
        "type": "rss",
        "website": "https://www.commondreams.org",
        "category": "Nation",
    },

    # ===== Business =====
    "cnbc_business": {
        "name": "CNBC",
        "url": "https://search.cnbc.com/rs/search/combinedcms/view.xml?partnerId=wrss01&id=10001147",
        "type": "rss",
        "website": "https://www.cnbc.com",
        "category": "Business",
    },

    "business_insider": {
        "name": "Business Insider",
        "url": "https://feeds.businessinsider.com/custom/all",
        "type": "rss",
        "website": "https://www.businessinsider.com",
        "category": "Business",
    },

    "bbc_business": {
        "name": "BBC Business",
        "url": "https://feeds.bbci.co.uk/news/business/rss.xml",
        "type": "rss",
        "website": "https://www.bbc.com/news/business",
        "category": "Business",
    },

    "npr_business": {
        "name": "NPR Business",
        "url": "https://feeds.npr.org/1006/rss.xml",
        "type": "rss",
        "website": "https://www.npr.org/sections/business",
        "category": "Business",
    },

    "cbs_news_business": {
        "name": "CBS MoneyWatch",
        "url": "https://www.cbsnews.com/latest/rss/moneywatch",
        "type": "rss",
        "website": "https://www.cbsnews.com/moneywatch",
        "category": "Business",
    },

    "nbc_news_business": {
        "name": "NBC News Business",
        "url": "https://feeds.nbcnews.com/nbcnews/public/business",
        "type": "rss",
        "website": "https://www.nbcnews.com/business",
        "category": "Business",
    },

    "abc_news_business": {
        "name": "ABC News Money",
        "url": "https://abcnews.go.com/abcnews/moneyheadlines",
        "type": "rss",
        "website": "https://abcnews.com/business",
        "category": "Business",
    },

    "pbs_economy": {
        "name": "PBS NewsHour Economy",
        "url": "https://www.pbs.org/newshour/feeds/rss/economy",
        "type": "rss",
        "website": "https://www.pbs.org/newshour/economy",
        "category": "Business",
    },

    "entrepreneur": {
        "name": "Entrepreneur",
        "url": "https://www.entrepreneur.com/rss-feed/latest",
        "type": "rss",
        "website": "https://www.entrepreneur.com",
        "category": "Business",
    },

    "pymnts": {
        "name": "PYMNTS",
        "url": "https://www.pymnts.com/feed/",
        "type": "rss",
        "website": "https://www.pymnts.com",
        "category": "Business",
    },

    # ===== Technology =====
    "engadget": {
        "name": "Engadget",
        "url": "https://www.engadget.com/rss.xml",
        "type": "rss",
        "website": "https://www.engadget.com",
        "category": "Technology",
    },

    "ars_technica": {
        "name": "Ars Technica",
        "url": "https://feeds.arstechnica.com/arstechnica/index",
        "type": "rss",
        "website": "https://arstechnica.com",
        "category": "Technology",
    },

    "the_verge": {
        "name": "The Verge",
        "url": "https://www.theverge.com/rss/index.xml",
        "type": "rss",
        "website": "https://www.theverge.com",
        "category": "Technology",
    },

    "wired": {
        "name": "Wired",
        "url": "https://www.wired.com/feed/rss",
        "type": "rss",
        "website": "https://www.wired.com",
        "category": "Technology",
    },

    "bbc_tech": {
        "name": "BBC Tech",
        "url": "https://feeds.bbci.co.uk/news/technology/rss.xml",
        "type": "rss",
        "website": "https://www.bbc.com/news/technology",
        "category": "Technology",
    },

    "npr_tech": {
        "name": "NPR Tech",
        "url": "https://feeds.npr.org/1019/rss.xml",
        "type": "rss",
        "website": "https://www.npr.org/sections/technology",
        "category": "Technology",
    },

    "cbs_news_tech": {
        "name": "CBS News Tech",
        "url": "https://www.cbsnews.com/latest/rss/technology",
        "type": "rss",
        "website": "https://www.cbsnews.com/technology",
        "category": "Technology",
    },

    "nbc_news_tech": {
        "name": "NBC News Tech",
        "url": "https://feeds.nbcnews.com/nbcnews/public/tech",
        "type": "rss",
        "website": "https://www.nbcnews.com/tech-media",
        "category": "Technology",
    },

    "abc_news_tech": {
        "name": "ABC News Tech",
        "url": "https://abcnews.go.com/abcnews/technologyheadlines",
        "type": "rss",
        "website": "https://abcnews.com/technology",
        "category": "Technology",
    },

    "politico_tech": {
        "name": "Politico Tech",
        "url": "https://rss.politico.com/technology.xml",
        "type": "rss",
        "website": "https://www.politico.com/technology",
        "category": "Technology",
    },

    # ===== Entertainment =====
    "variety": {
        "name": "Variety",
        "url": "https://variety.com/feed/",
        "type": "rss",
        "website": "https://variety.com",
        "category": "Entertainment",
    },

    "hollywood_reporter": {
        "name": "Hollywood Reporter",
        "url": "https://www.hollywoodreporter.com/feed/",
        "type": "rss",
        "website": "https://www.hollywoodreporter.com",
        "category": "Entertainment",
    },

    "deadline": {
        "name": "Deadline",
        "url": "https://deadline.com/feed/",
        "type": "rss",
        "website": "https://deadline.com",
        "category": "Entertainment",
    },

    "bbc_entertainment": {
        "name": "BBC Entertainment",
        "url": "https://feeds.bbci.co.uk/news/entertainment_and_arts/rss.xml",
        "type": "rss",
        "website": "https://www.bbc.com/news/entertainment_and_arts",
        "category": "Entertainment",
    },

    "npr_culture": {
        "name": "NPR Culture",
        "url": "https://feeds.npr.org/1008/rss.xml",
        "type": "rss",
        "website": "https://www.npr.org/sections/culture",
        "category": "Entertainment",
    },

    "cbs_news_entertainment": {
        "name": "CBS News Entertainment",
        "url": "https://www.cbsnews.com/latest/rss/entertainment",
        "type": "rss",
        "website": "https://www.cbsnews.com/entertainment",
        "category": "Entertainment",
    },

    "abc_news_entertainment": {
        "name": "ABC News Entertainment",
        "url": "https://abcnews.go.com/abcnews/entertainmentheadlines",
        "type": "rss",
        "website": "https://abcnews.com/entertainment",
        "category": "Entertainment",
    },

    "et_online": {
        "name": "ET Online",
        "url": "https://www.etonline.com/news/rss",
        "type": "rss",
        "website": "https://www.etonline.com",
        "category": "Entertainment",
    },

    "independent_entertainment": {
        "name": "The Independent Entertainment",
        "url": "https://www.independent.co.uk/arts-entertainment/rss",
        "type": "rss",
        "website": "https://www.independent.co.uk",
        "category": "Entertainment",
    },

    # ===== Sports =====
    "espn": {
        "name": "ESPN",
        "url": "https://www.espn.com/espn/rss/news",
        "type": "rss",
        "website": "https://www.espn.com",
        "category": "Sports",
    },

    "cbs_sports": {
        "name": "CBS Sports",
        "url": "https://www.cbssports.com/rss/headlines/",
        "type": "rss",
        "website": "https://www.cbssports.com",
        "category": "Sports",
    },

    "yahoo_sports": {
        "name": "Yahoo Sports",
        "url": "https://sports.yahoo.com/rss/",
        "type": "rss",
        "website": "https://sports.yahoo.com",
        "category": "Sports",
    },

    "bbc_sport": {
        "name": "BBC Sport",
        "url": "https://feeds.bbci.co.uk/sport/rss.xml",
        "type": "rss",
        "website": "https://www.bbc.com/sport",
        "category": "Sports",
    },

    "npr_sports": {
        "name": "NPR Sports",
        "url": "https://feeds.npr.org/1055/rss.xml",
        "type": "rss",
        "website": "https://www.npr.org/sections/sports",
        "category": "Sports",
    },

    "abc_news_sports": {
        "name": "ABC News Sports",
        "url": "https://abcnews.go.com/abcnews/sportsheadlines",
        "type": "rss",
        "website": "https://abcnews.com/sports",
        "category": "Sports",
    },

    "sports_illustrated": {
        "name": "Sports Illustrated",
        "url": "https://www.si.com/feed",
        "type": "rss",
        "website": "https://www.si.com",
        "category": "Sports",
    },

    "independent_sports": {
        "name": "The Independent Sports",
        "url": "https://www.independent.co.uk/sport/rss",
        "type": "rss",
        "website": "https://www.independent.co.uk",
        "category": "Sports",
    },

    # ===== Science =====
    "science_daily": {
        "name": "Science Daily",
        "url": "https://www.sciencedaily.com/rss/all.xml",
        "type": "rss",
        "website": "https://www.sciencedaily.com",
        "category": "Science",
    },

    "nasa": {
        "name": "NASA",
        "url": "https://www.nasa.gov/rss/dyn/breaking_news.rss",
        "type": "rss",
        "website": "https://www.nasa.gov",
        "category": "Science",
    },

    "quanta_magazine": {
        "name": "Quanta Magazine",
        "url": "https://www.quantamagazine.org/feed/",
        "type": "rss",
        "website": "https://www.quantamagazine.org",
        "category": "Science",
    },

    "sciencealert": {
        "name": "ScienceAlert",
        "url": "https://www.sciencealert.com/feed",
        "type": "rss",
        "website": "https://www.sciencealert.com",
        "category": "Science",
    },

    "futurism": {
        "name": "Futurism",
        "url": "https://futurism.com/feed",
        "type": "rss",
        "website": "https://futurism.com",
        "category": "Science",
    },

    "live_science": {
        "name": "Live Science",
        "url": "https://www.livescience.com/feeds/all",
        "type": "rss",
        "website": "https://www.livescience.com",
        "category": "Science",
    },

    "space_com": {
        "name": "Space.com",
        "url": "https://www.space.com/feeds/all",
        "type": "rss",
        "website": "https://www.space.com",
        "category": "Science",
    },

    "smithsonian": {
        "name": "Smithsonian Magazine",
        "url": "https://www.smithsonianmag.com/rss/latest_articles/",
        "type": "rss",
        "website": "https://www.smithsonianmag.com",
        "category": "Science",
    },

    "bbc_science": {
        "name": "BBC Science",
        "url": "https://feeds.bbci.co.uk/news/science_and_environment/rss.xml",
        "type": "rss",
        "website": "https://www.bbc.com/news/science_and_environment",
        "category": "Science",
    },

    "npr_science": {
        "name": "NPR Science",
        "url": "https://feeds.npr.org/1007/rss.xml",
        "type": "rss",
        "website": "https://www.npr.org/sections/science",
        "category": "Science",
    },

    "cbs_news_science": {
        "name": "CBS News Science",
        "url": "https://www.cbsnews.com/latest/rss/science",
        "type": "rss",
        "website": "https://www.cbsnews.com/science",
        "category": "Science",
    },

    "nbc_news_science": {
        "name": "NBC News Science",
        "url": "https://feeds.nbcnews.com/nbcnews/public/science",
        "type": "rss",
        "website": "https://www.nbcnews.com/science",
        "category": "Science",
    },

    "pbs_science": {
        "name": "PBS NewsHour Science",
        "url": "https://www.pbs.org/newshour/feeds/rss/science",
        "type": "rss",
        "website": "https://www.pbs.org/newshour/science",
        "category": "Science",
    },

    # ===== Health =====
    "stat_news": {
        "name": "STAT News",
        "url": "https://www.statnews.com/feed/",
        "type": "rss",
        "website": "https://www.statnews.com",
        "category": "Health",
    },

    "kff_health_news": {
        "name": "KFF Health News",
        "url": "https://kffhealthnews.org/feed/",
        "type": "rss",
        "website": "https://kffhealthnews.org",
        "category": "Health",
    },

    "science_daily_health": {
        "name": "Science Daily Health",
        "url": "https://www.sciencedaily.com/rss/health_medicine.xml",
        "type": "rss",
        "website": "https://www.sciencedaily.com",
        "category": "Health",
    },

    "the_lancet": {
        "name": "The Lancet",
        "url": "https://www.thelancet.com/rssfeed/lancet_online.xml",
        "type": "rss",
        "website": "https://www.thelancet.com",
        "category": "Health",
    },

    "nature_medicine": {
        "name": "Nature Medicine",
        "url": "https://www.nature.com/nm.rss",
        "type": "rss",
        "website": "https://www.nature.com/nm",
        "category": "Health",
    },

    "genetic_engineering_news": {
        "name": "Genetic Engineering News",
        "url": "https://www.genengnews.com/feed/",
        "type": "rss",
        "website": "https://www.genengnews.com",
        "category": "Health",
    },

    "nutrition_org": {
        "name": "Nutrition.org",
        "url": "https://nutrition.org/feed/",
        "type": "rss",
        "website": "https://nutrition.org",
        "category": "Health",
    },

    "bbc_health": {
        "name": "BBC Health",
        "url": "https://feeds.bbci.co.uk/news/health/rss.xml",
        "type": "rss",
        "website": "https://www.bbc.com/news/health",
        "category": "Health",
    },

    "cbs_news_health": {
        "name": "CBS News Health",
        "url": "https://www.cbsnews.com/latest/rss/health",
        "type": "rss",
        "website": "https://www.cbsnews.com/health",
        "category": "Health",
    },

    "nbc_news_health": {
        "name": "NBC News Health",
        "url": "https://feeds.nbcnews.com/nbcnews/public/health",
        "type": "rss",
        "website": "https://www.nbcnews.com/health",
        "category": "Health",
    },

    "abc_news_health": {
        "name": "ABC News Health",
        "url": "https://abcnews.go.com/abcnews/healthheadlines",
        "type": "rss",
        "website": "https://abcnews.go.com/Health",
        "category": "Health",
    },

    "pbs_health": {
        "name": "PBS NewsHour Health",
        "url": "https://www.pbs.org/newshour/feeds/rss/health",
        "type": "rss",
        "website": "https://www.pbs.org/newshour/health",
        "category": "Health",
    },

    "politico_healthcare": {
        "name": "Politico Healthcare",
        "url": "https://rss.politico.com/healthcare.xml",
        "type": "rss",
        "website": "https://www.politico.com/healthcare",
        "category": "Health",
    },
}

# YouTube video sources - most reputable crypto channels
VIDEO_SOURCES = {
    # ===== CryptoCurrency =====
    "coin_bureau": {
        "name": "Coin Bureau",
        "channel_id": "UCqK_GSMbpiV8spgD3ZGloSw",
        "url": "https://www.youtube.com/feeds/videos.xml?channel_id=UCqK_GSMbpiV8spgD3ZGloSw",
        "website": "https://www.youtube.com/@CoinBureau",
        "description": "Educational crypto content & analysis",
        "category": "CryptoCurrency",
    },

    "benjamin_cowen": {
        "name": "Benjamin Cowen",
        "channel_id": "UCRvqjQPSeaWn-uEx-w0XOIg",
        "url": "https://www.youtube.com/feeds/videos.xml?channel_id=UCRvqjQPSeaWn-uEx-w0XOIg",
        "website": "https://www.youtube.com/@intothecryptoverse",
        "description": "Technical analysis & market cycles",
        "category": "CryptoCurrency",
    },

    "altcoin_daily": {
        "name": "Altcoin Daily",
        "channel_id": "UCbLhGKVY-bJPcawebgtNfbw",
        "url": "https://www.youtube.com/feeds/videos.xml?channel_id=UCbLhGKVY-bJPcawebgtNfbw",
        "website": "https://www.youtube.com/@AltcoinDaily",
        "description": "Daily crypto news & updates",
        "category": "CryptoCurrency",
    },

    "bankless": {
        "name": "Bankless",
        "channel_id": "UCAl9Ld79qaZxp9JzEOwd3aA",
        "url": "https://www.youtube.com/feeds/videos.xml?channel_id=UCAl9Ld79qaZxp9JzEOwd3aA",
        "website": "https://www.youtube.com/@Bankless",
        "description": "Ethereum & DeFi ecosystem",
        "category": "CryptoCurrency",
    },

    "the_defiant": {
        "name": "The Defiant",
        "channel_id": "UCL0J4MLEdLP0-UyLu0hCktg",
        "url": "https://www.youtube.com/feeds/videos.xml?channel_id=UCL0J4MLEdLP0-UyLu0hCktg",
        "website": "https://www.youtube.com/@TheDefiant",
        "description": "DeFi news & interviews",
        "category": "CryptoCurrency",
    },

    "crypto_banter": {
        "name": "Crypto Banter",
        "channel_id": "UCN9Nj4tjXbVTLYWN0EKly_Q",
        "url": "https://www.youtube.com/feeds/videos.xml?channel_id=UCN9Nj4tjXbVTLYWN0EKly_Q",
        "website": "https://www.youtube.com/@CryptoBanter",
        "description": "Live crypto shows & trading",
        "category": "CryptoCurrency",
    },

    "datadash": {
        "name": "DataDash",
        "channel_id": "UCCatR7nWbYrkVXdxXb4cGXw",
        "url": "https://www.youtube.com/feeds/videos.xml?channel_id=UCCatR7nWbYrkVXdxXb4cGXw",
        "website": "https://www.youtube.com/@DataDash",
        "description": "Macro markets & crypto analysis",
        "category": "CryptoCurrency",
    },

    "cryptosrus": {
        "name": "CryptosRUs",
        "channel_id": "UCI7M65p3A-D3P4v5qW8POxQ",
        "url": "https://www.youtube.com/feeds/videos.xml?channel_id=UCI7M65p3A-D3P4v5qW8POxQ",
        "website": "https://www.youtube.com/@CryptosRUs",
        "description": "Market analysis & project reviews",
        "category": "CryptoCurrency",
    },

    "the_moon": {
        "name": "The Moon",
        "channel_id": "UCc4Rz_T9Sb1w5rqqo9pL1Og",
        "url": "https://www.youtube.com/feeds/videos.xml?channel_id=UCc4Rz_T9Sb1w5rqqo9pL1Og",
        "website": "https://www.youtube.com/@TheMoonCarl",
        "description": "Daily Bitcoin analysis & news",
        "category": "CryptoCurrency",
    },

    "digital_asset_news": {
        "name": "Digital Asset News",
        "channel_id": "UCJgHxpqfhWEEjYH9cLXqhIQ",
        "url": "https://www.youtube.com/feeds/videos.xml?channel_id=UCJgHxpqfhWEEjYH9cLXqhIQ",
        "website": "https://www.youtube.com/@DigitalAssetNews",
        "description": "Bite-sized crypto news updates",
        "category": "CryptoCurrency",
    },

    "paul_barron": {
        "name": "Paul Barron Network",
        "channel_id": "UC4VPa7EOvObpyCRI4YKRQRw",
        "url": "https://www.youtube.com/feeds/videos.xml?channel_id=UC4VPa7EOvObpyCRI4YKRQRw",
        "website": "https://www.youtube.com/@paulbarronnetwork",
        "description": "Tech, AI & crypto intersection",
        "category": "CryptoCurrency",
    },

    "lark_davis": {
        "name": "Lark Davis",
        "channel_id": "UCl2oCaw8hdR_kbqyqd2klIA",
        "url": "https://www.youtube.com/feeds/videos.xml?channel_id=UCl2oCaw8hdR_kbqyqd2klIA",
        "website": "https://www.youtube.com/@TheCryptoLark",
        "description": "Altcoin analysis & opportunities",
        "category": "CryptoCurrency",
    },

    "pompliano": {
        "name": "Anthony Pompliano",
        "channel_id": "UCevXpeL8cNyAnww-NqJ4m2w",
        "url": "https://www.youtube.com/feeds/videos.xml?channel_id=UCevXpeL8cNyAnww-NqJ4m2w",
        "website": "https://www.youtube.com/@AnthonyPompliano",
        "description": "Bitcoin advocate & market commentary",
        "category": "CryptoCurrency",
    },

    "whiteboard_crypto": {
        "name": "Whiteboard Crypto",
        "channel_id": "UCsYYksPHiGqXHPoHI-fm5sg",
        "url": "https://www.youtube.com/feeds/videos.xml?channel_id=UCsYYksPHiGqXHPoHI-fm5sg",
        "website": "https://www.youtube.com/@WhiteboardCrypto",
        "description": "Educational crypto explainers",
        "category": "CryptoCurrency",
    },

    # ===== AI =====
    "two_minute_papers": {
        "name": "Two Minute Papers",
        "channel_id": "UCbfYPyITQ-7l4upoX8nvctg",
        "url": "https://www.youtube.com/feeds/videos.xml?channel_id=UCbfYPyITQ-7l4upoX8nvctg",
        "website": "https://www.youtube.com/@TwoMinutePapers",
        "description": "AI research explained in short videos",
        "category": "AI",
    },

    "ai_explained": {
        "name": "AI Explained",
        "channel_id": "UCNJ1Ymd5yFuUPtn21xtRbbw",
        "url": "https://www.youtube.com/feeds/videos.xml?channel_id=UCNJ1Ymd5yFuUPtn21xtRbbw",
        "website": "https://www.youtube.com/@aiexplained-official",
        "description": "Clear AI news and explanations",
        "category": "AI",
    },

    "matt_wolfe": {
        "name": "Matt Wolfe",
        "channel_id": "UC5Wz4fFacYuON6IKbhSa7Zw",
        "url": "https://www.youtube.com/feeds/videos.xml?channel_id=UC5Wz4fFacYuON6IKbhSa7Zw",
        "website": "https://www.youtube.com/@MattVidPro",
        "description": "AI tools, news & tutorials",
        "category": "AI",
    },

    # ===== Finance =====
    "financial_times": {
        "name": "Financial Times",
        "channel_id": "UCoUxsWakJucWg46KW5RsvPw",
        "url": "https://www.youtube.com/feeds/videos.xml?channel_id=UCoUxsWakJucWg46KW5RsvPw",
        "website": "https://www.youtube.com/@FinancialTimes",
        "description": "Financial news and analysis",
        "category": "Finance",
    },

    "graham_stephan": {
        "name": "Graham Stephan",
        "channel_id": "UCV6KDgJskWaEckne5aPA0aQ",
        "url": "https://www.youtube.com/feeds/videos.xml?channel_id=UCV6KDgJskWaEckne5aPA0aQ",
        "website": "https://www.youtube.com/@GrahamStephan",
        "description": "Personal finance & investing",
        "category": "Finance",
    },

    # ===== World =====
    "france24": {
        "name": "FRANCE 24 English",
        "channel_id": "UCQfwfsi5VrQ8yKZ-UWmAEFg",
        "url": "https://www.youtube.com/feeds/videos.xml?channel_id=UCQfwfsi5VrQ8yKZ-UWmAEFg",
        "website": "https://www.youtube.com/@France24_en",
        "description": "International news from FRANCE 24",
        "category": "World",
    },

    "dw_news": {
        "name": "DW News",
        "channel_id": "UCknLrEdhRCp1aegoMqRaCZg",
        "url": "https://www.youtube.com/feeds/videos.xml?channel_id=UCknLrEdhRCp1aegoMqRaCZg",
        "website": "https://www.youtube.com/@dwnews",
        "description": "Deutsche Welle international news",
        "category": "World",
    },

    "channel4_news": {
        "name": "Channel 4 News",
        "channel_id": "UCTrQ7HXWRRxr7OsOtodr2_w",
        "url": "https://www.youtube.com/feeds/videos.xml?channel_id=UCTrQ7HXWRRxr7OsOtodr2_w",
        "website": "https://www.youtube.com/@Channel4News",
        "description": "UK-based international news coverage",
        "category": "World",
    },

    # ===== Nation =====
    "pbs_newshour_yt": {
        "name": "PBS NewsHour",
        "channel_id": "UC6ZFN9Tx6xh-skXCuRHCDpQ",
        "url": "https://www.youtube.com/feeds/videos.xml?channel_id=UC6ZFN9Tx6xh-skXCuRHCDpQ",
        "website": "https://www.youtube.com/@PBSNewsHour",
        "description": "In-depth US national news",
        "category": "Nation",
    },

    "nbc_news": {
        "name": "NBC News",
        "channel_id": "UCeY0bbntWzzVIaj2z3QigXg",
        "url": "https://www.youtube.com/feeds/videos.xml?channel_id=UCeY0bbntWzzVIaj2z3QigXg",
        "website": "https://www.youtube.com/@NBCNews",
        "description": "Major US network news",
        "category": "Nation",
    },

    "abc_news": {
        "name": "ABC News",
        "channel_id": "UCBi2mrWuNuyYy4gbM6fU18Q",
        "url": "https://www.youtube.com/feeds/videos.xml?channel_id=UCBi2mrWuNuyYy4gbM6fU18Q",
        "website": "https://www.youtube.com/@ABCNews",
        "description": "Major US network news",
        "category": "Nation",
    },

    # ===== Business =====
    "cnbc_yt": {
        "name": "CNBC",
        "channel_id": "UCvJJ_dzjViJCoLf5uKUTwoA",
        "url": "https://www.youtube.com/feeds/videos.xml?channel_id=UCvJJ_dzjViJCoLf5uKUTwoA",
        "website": "https://www.youtube.com/@CNBC",
        "description": "Business and financial news",
        "category": "Business",
    },

    "bloomberg": {
        "name": "Bloomberg Television",
        "channel_id": "UCIALMKvObZNtJ6AmdCLP7Lg",
        "url": "https://www.youtube.com/feeds/videos.xml?channel_id=UCIALMKvObZNtJ6AmdCLP7Lg",
        "website": "https://www.youtube.com/@bloombergtv",
        "description": "Global business and financial news",
        "category": "Business",
    },

    "yahoo_finance": {
        "name": "Yahoo Finance",
        "channel_id": "UCEAZeUIeJs0IjQiqTCdVSIg",
        "url": "https://www.youtube.com/feeds/videos.xml?channel_id=UCEAZeUIeJs0IjQiqTCdVSIg",
        "website": "https://www.youtube.com/@YahooFinance",
        "description": "Financial news and market analysis",
        "category": "Business",
    },

    # ===== Technology =====
    "mkbhd": {
        "name": "Marques Brownlee",
        "channel_id": "UCBJycsmduvYEL83R_U4JriQ",
        "url": "https://www.youtube.com/feeds/videos.xml?channel_id=UCBJycsmduvYEL83R_U4JriQ",
        "website": "https://www.youtube.com/@mkbhd",
        "description": "Tech reviews and commentary",
        "category": "Technology",
    },

    "linus_tech_tips": {
        "name": "Linus Tech Tips",
        "channel_id": "UCXuqSBlHAE6Xw-yeJA0Tunw",
        "url": "https://www.youtube.com/feeds/videos.xml?channel_id=UCXuqSBlHAE6Xw-yeJA0Tunw",
        "website": "https://www.youtube.com/@LinusTechTips",
        "description": "Tech reviews and builds",
        "category": "Technology",
    },

    "the_verge_yt": {
        "name": "The Verge",
        "channel_id": "UCddiUEpeqJcYeBxX1IVBKvQ",
        "url": "https://www.youtube.com/feeds/videos.xml?channel_id=UCddiUEpeqJcYeBxX1IVBKvQ",
        "website": "https://www.youtube.com/@TheVerge",
        "description": "Technology news and reviews",
        "category": "Technology",
    },

    # ===== Entertainment =====
    "screen_junkies": {
        "name": "Screen Junkies",
        "channel_id": "UCOpcACMWblDls9Z6GERVi1A",
        "url": "https://www.youtube.com/feeds/videos.xml?channel_id=UCOpcACMWblDls9Z6GERVi1A",
        "website": "https://www.youtube.com/@ScreenJunkies",
        "description": "Movie commentary and Honest Trailers",
        "category": "Entertainment",
    },

    "collider": {
        "name": "Collider",
        "channel_id": "UC5hX0jtOEAobccb2dvSnYbw",
        "url": "https://www.youtube.com/feeds/videos.xml?channel_id=UC5hX0jtOEAobccb2dvSnYbw",
        "website": "https://www.youtube.com/@Collider",
        "description": "Movies and TV discussion",
        "category": "Entertainment",
    },

    "ign": {
        "name": "IGN",
        "channel_id": "UCKy1dAqELo0zrOtPkf0eTMw",
        "url": "https://www.youtube.com/feeds/videos.xml?channel_id=UCKy1dAqELo0zrOtPkf0eTMw",
        "website": "https://www.youtube.com/@IGN",
        "description": "Gaming and entertainment news",
        "category": "Entertainment",
    },

    # ===== Sports =====
    "espn_yt": {
        "name": "ESPN",
        "channel_id": "UCiWLfSweyRNmLpgEHekhoAg",
        "url": "https://www.youtube.com/feeds/videos.xml?channel_id=UCiWLfSweyRNmLpgEHekhoAg",
        "website": "https://www.youtube.com/@espn",
        "description": "Sports news and highlights",
        "category": "Sports",
    },

    "cbs_sports_yt": {
        "name": "CBS Sports",
        "channel_id": "UCja8sZ2T4ylIqjggA1Zuukg",
        "url": "https://www.youtube.com/feeds/videos.xml?channel_id=UCja8sZ2T4ylIqjggA1Zuukg",
        "website": "https://www.youtube.com/@CBSSports",
        "description": "Sports coverage and analysis",
        "category": "Sports",
    },

    "pat_mcafee": {
        "name": "The Pat McAfee Show",
        "channel_id": "UCxcTeAKWJca6XyJ37_ZoKIQ",
        "url": "https://www.youtube.com/feeds/videos.xml?channel_id=UCxcTeAKWJca6XyJ37_ZoKIQ",
        "website": "https://www.youtube.com/@ThePatMcAfeeShow",
        "description": "Sports talk and commentary",
        "category": "Sports",
    },

    # ===== Science =====
    "veritasium": {
        "name": "Veritasium",
        "channel_id": "UCHnyfMqiRRG1u-2MsSQLbXA",
        "url": "https://www.youtube.com/feeds/videos.xml?channel_id=UCHnyfMqiRRG1u-2MsSQLbXA",
        "website": "https://www.youtube.com/@veritasium",
        "description": "Science education and experiments",
        "category": "Science",
    },

    "kurzgesagt": {
        "name": "Kurzgesagt",
        "channel_id": "UCsXVk37bltHxD1rDPwtNM8Q",
        "url": "https://www.youtube.com/feeds/videos.xml?channel_id=UCsXVk37bltHxD1rDPwtNM8Q",
        "website": "https://www.youtube.com/@kurzgesagt",
        "description": "Animated science explainers",
        "category": "Science",
    },

    "smarter_every_day": {
        "name": "SmarterEveryDay",
        "channel_id": "UC6107grRI4m0o2-emgoDnAA",
        "url": "https://www.youtube.com/feeds/videos.xml?channel_id=UC6107grRI4m0o2-emgoDnAA",
        "website": "https://www.youtube.com/@smartereveryday",
        "description": "Science and engineering exploration",
        "category": "Science",
    },

    # ===== Health =====
    "doctor_mike": {
        "name": "Doctor Mike",
        "channel_id": "UC0QHWhjbe5fGJEPz3sVb6nw",
        "url": "https://www.youtube.com/feeds/videos.xml?channel_id=UC0QHWhjbe5fGJEPz3sVb6nw",
        "website": "https://www.youtube.com/@DoctorMike",
        "description": "Medical education and health advice",
        "category": "Health",
    },

    "medlife_crisis": {
        "name": "Medlife Crisis",
        "channel_id": "UCgRBRE1DUP2w7HTH9j_L4OQ",
        "url": "https://www.youtube.com/feeds/videos.xml?channel_id=UCgRBRE1DUP2w7HTH9j_L4OQ",
        "website": "https://www.youtube.com/@MedlifeCrisis",
        "description": "Medical topics from a cardiologist",
        "category": "Health",
    },

    "dr_eric_berg": {
        "name": "Dr. Eric Berg DC",
        "channel_id": "UC3w193M5tYPJqF0Hi-7U-2g",
        "url": "https://www.youtube.com/feeds/videos.xml?channel_id=UC3w193M5tYPJqF0Hi-7U-2g",
        "website": "https://www.youtube.com/@drberg",
        "description": "Health and nutrition advice",
        "category": "Health",
    },
}
