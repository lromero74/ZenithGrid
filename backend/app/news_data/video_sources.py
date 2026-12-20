"""
YouTube video source configurations, grouped by category.

Split out of the former combined news_sources.py (Python L2):
categories live in news_categories.py, RSS sources in
news_sources.py.
"""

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
