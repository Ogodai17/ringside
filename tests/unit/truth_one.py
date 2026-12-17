"""
What the saved onefc.com pages in tests/_fixtures/ really say, bout by bout.

Read off each page's <div class="event-matchup"> blocks by hand-checked
script, NOT produced by scraper/scrape.py — so tests can compare the
scraper against the page rather than against itself. Fetched 2026-12-14.

Each bout: (label, fighter A, A's profile slug, fighter B, B's profile slug, result)
  label   the block's .title text
  A / B   a.face.face1 / a.face.face2 (left / right on the page); names are
          the link text in the block's stats table
  result  None (no sticker text), ("a"|"b", method, round) for a WIN sticker
          on that side, or NC for "No Contest" stickers on both sides
"""
NC = "nc"

EVENTS = {
    "one-friday-fights-181": {
        "name": "ONE Friday Fights 181 & The Inner Circle 41",
        "date": "2026-12-04", "start": "2026-12-04T18:30:00+07:00",
        "venue": "Lumpinee Stadium, Bangkok",
    },
    "one-friday-fights-182": {
        "name": "ONE Friday Fights 182 & The Inner Circle 42",
        "date": "2026-12-11", "start": "2026-12-11T18:30:00+07:00",
        "venue": "Lumpinee Stadium, Bangkok",
    },
    "one-friday-fights-183": {
        "name": "ONE Friday Fights 183 & The Inner Circle 43",
        "date": "2026-12-18", "start": "2026-12-18T18:30:00+07:00",
        "venue": "Lumpinee Stadium, Bangkok",
    },
    "one-samurai-6": {
        "name": "ONE SAMURAI 6",
        "date": "2026-12-02", "start": "2026-12-02T17:30:00+09:00",
        "venue": "Yokohama Buntai, Yokohama",
    },
    "onefightnight50": {
        "name": "ONE Fight Night 50",
        "date": "2026-12-19", "start": "2026-12-19T09:00:00+07:00",
        "venue": "Lumpinee Stadium, Bangkok",
    },
}
FINISHED = ("one-friday-fights-181", "one-friday-fights-182", "one-samurai-6")
# How often each event's artwork date code (the YYMMDD in ".../261204-BKK-...jpg")
# appears in a page's <meta>/<img>/<source> tags. Every page also carries the
# two upcoming events' artwork, 7 codes each, from the menu's
# <template id="events-upcoming">.
ARTWORK_DATES = {
    "one-friday-fights-181": {"2026-12-04": 16, "2026-12-18": 7, "2026-12-19": 7},
    "one-friday-fights-182": {"2026-12-11": 16, "2026-12-18": 7, "2026-12-19": 7},
    "one-samurai-6": {"2026-12-02": 16, "2026-12-18": 7, "2026-12-19": 7},
    "one-friday-fights-183": {"2026-12-18": 23, "2026-12-19": 7},
    "onefightnight50": {"2026-12-19": 23, "2026-12-18": 7},
}
UPCOMING = ("one-friday-fights-183", "onefightnight50")

BOUTS = {
    "one-friday-fights-181": [
        ("Strawweight Muay Thai", "Petsangwan Sor Samarngarment", "petsangwan-sor-samarngarment", "Jomhod Por Amornlada", "jomhod-por-amornlada", ("a", "Decision", 3)),
        ("Flyweight Muay Thai", "Anusorn Jitmuangnon", "anusorn-jitmuangnon", "Petsuphan Lookmuangpet", "petsuphan-lookmuangpet", ("b", "KO/TKO", 2)),
        ("Lightweight Muay Thai", "Kompikart Sor Tawanrung", "kompikart-sor-tawanrung", "Marley Zwanenberg", "marley-zwanenberg", ("a", "KO/TKO", 1)),
        ("Flyweight Muay Thai", "Burengnong Lukjaoporongtom", "burengnong-lukjaoporongtom", "Kritngern Gigpraram7", "kritngern-gigpraram7", ("a", "KO/TKO", 1)),
        ("Featherweight MMA", "Oliver Axelsson", "oliver-axelsson", "Eduard Khubezhov", "eduard-khubezhov", ("b", "KO/TKO", 2)),
        ("Flyweight Muay Thai", "Kumanthong Jitmuangnon", "kumanthong-jitmuangnon", "Berkbarn Lookmuangpet", "berkbarn-lookmuangpet", NC),
        ("Featherweight MMA", "Oscar Marquez", "oscar-marquez", "Julian Mayorga", "julian-mayorga", ("a", "Decision", 3)),
        ("Bantamweight Kickboxing", "Walid Sakhraji", "walid-sakhraji", "Kosei Yoshida", "kosei-yoshida", ("b", "Decision", 3)),
        ("Flyweight Kickboxing", "Lamnamoonlek TDed99", "lamnamoonlek-tded99", "Panpayak Jitmuangnon", "panpayak", ("b", "Decision", 3)),
        ("Flyweight Muay Thai", "Gingsanglek Wor Kumchamnarn", "gingsanglek-tor-laksong", "Petmuangsri TDed99", "petmuangsri", ("b", "Decision", 3)),
        ("Flyweight Muay Thai", "Yonis Anane", "yonis-anane", "Abdessamie Rhenimi", "abdessamie-rhenimi", ("a", "Decision", 3)),
        ("Strawweight Muay Thai", "Cherry Duangjaiphor", "cherry-duangjaiphor", "Kritpet PK Saenchai", "kritpet-pk-saenchai", ("a", "Decision", 3)),
        ("Bantamweight Muay Thai", "Ilyas Musaev", "ilyas-musaev", "Lauri Suomela", "lauri-suomela", ("a", "KO/TKO", 2)),
    ],
    "one-friday-fights-182": [
        ("Bantamweight Muay Thai", "Dedduanglek Torfunfarm", "dedduanglek", "Denis Dotsenko", "denis-dotsenko", ("a", "KO/TKO", 3)),
        ("Bantamweight Muay Thai", "Sonrak Fairtex", "sonrak-fairtex", "Korpai Sor Yingcharoenkarnchang", "korpai-sor-yingcharoenkarnchang", ("b", "KO/TKO", 2)),
        ("Flyweight Muay Thai", "Khunponnoi Sor Sommai", "khunponnoi-sor-sommai", "Saw Min Min", "saw-min-min", ("a", "Decision", 3)),
        ("Strawweight Kickboxing", "Petsiam T2A Waterubon", "petsiam-jor-patreeyakelasiamsurin", "Jung Hyun Woo", "jung-hyun-woo", ("a", "Decision", 3)),
        ("Bantamweight MMA", "Rasul Rahimov", "rasul-rahimov", "Moses Mokhari", "moses-mokhari", ("b", "KO/TKO", 1)),
        ("Bantamweight Muay Thai", "Chalamkhao Sitkhunma", "chalamkhao-sitkhunma", "Slatan Jitmuangnon", "slatan-jitmuangnon", ("a", "KO/TKO", 3)),
        ("Strawweight Muay Thai", "Bakjo Sitkhunma", "bakjo-sitkhunma", "Fergus Smith", "fergus-smith", ("b", "Decision", 3)),
        ("Featherweight MMA", "A’Keitheon Whitner", "akeitheon-whitner", "Go Todoroki", "go-todoroki", ("a", "KO/TKO", 1)),
        ("Flyweight Muay Thai", "Doniyor Akhmatov", "doniyor-akhmatov", "Tomoki Sato", "tomoki-sato", ("a", "KO/TKO", 3)),
        ("Strawweight Kickboxing", "Aziz Calim", "aziz-calim", "Iszham Ramlan", "iszham-ramlan", ("b", "Decision", 3)),
        ("Featherweight MMA World Championship", "Tang Kai", "tang-kai", "Enkh-Orgil Baatarkhuu", "enkh-orgil-baatarkhuu", ("a", "Decision", 5)),
        ("Strawweight Kickboxing World Championship", "Jonathan Di Bella", "jonathan-di-bella", "Wang Junguang", "wang-junguang", ("a", "Decision", 5)),
        ("Atomweight Muay Thai", "Songchainoi Kiatsongrit", "songchainoi-kiatsongrit", "Rifdean Masdor", "rifdean-masdor", ("a", "Decision", 3)),
        ("Flyweight Muay Thai", "Johan Ghazali", "johan-ghazali", "Johan Estupinan", "johan-estupinan", ("b", "Decision", 3)),
    ],
    "one-friday-fights-183": [
        ("Flyweight Muay Thai", "Jaradchai Maxjandee", "jaradchai-maxjandee", "Sandro Bosi", "sandro-bosi", None),
        ("Atomweight Muay Thai", "Akram Hamidi", "akram-hamidi", "Teeyai Torfunfarm", "teeyai-torfunfarm", None),
        ("Atomweight Muay Thai", "Petninmungkorn NamkangIceland", "petninmungkorn-namkangiceland", "Saw Kyaw Phawt", "saw-kyaw-phawt", None),
        ("Featherweight Muay Thai", "Konstantin Shakhtarin", "konstantin-shakhtarin", "Amir Vahabnia", "amir-vahabnia", None),
        ("Strawweight Muay Thai", "Sunday Sor Sombatfarm", "sunday-boomdeksean", "Alex Usieto", "alex-usieto", None),
        ("Featherweight Muay Thai", "Michel Dirlenbach", "michel-dirlenbach", "Michael Baranov", "michael-baranov", None),
        ("Atomweight Muay Thai", "Nongfahsai Pooksuphan PK", "nongfahsai-pooksuphan-pk", "Looknam Kor Khomkleaw", "looknam-kor-khomkleaw", None),
        ("Flyweight Kickboxing", "Yodkatanyu Jitmuangnon", "yodkatanyu-jitmuangnon", "Kyo Kawakami", "kyo-kawakami", None),
        ("Strawweight Muay Thai", "Superbest Winnermuaythai", "superbest-winnermuaythai", "Hiroyuki", "hiroyuki", None),
        ("Featherweight Muay Thai World Championship", "Nico Carrillo", "nico-carrillo", "Nabil Anane", "nabil-anane", None),
        ("Strawweight Muay Thai World Championship", "Aliff Sor Dechapan", "aliff-sor-dechapan", "Abdallah Ondash", "abdallah-ondash", None),
        ("Bantamweight Kickboxing", "Sangarthit Looksaikongdin", "sangarthit-looksaikongdin", "Zhao Chongyang", "zhao-chongyang", None),
        ("Heavyweight Kickboxing", "Jeremy Mercera", "jeremy-mercera", "Karim El Omrani", "karim-el-omrani", None),
        ("102 LBS Muay Thai", "Olivia Bahsous", "olivia-bahsous", "Rabiatul Yunus", "rabiatul-yunus", None),
    ],
    "one-samurai-6": [
        ("Featherweight Kickboxing", "Hiromi Wajima", "hiromi-wajima", "Mohammad Siasarani", "mohammad-siasarani", ("b", "Decision", 3)),
        ("Bantamweight Kickboxing", "Taiju Shiratori", "taiju-shiratori", "Shota Tezuka", "shota-tezuka", ("a", "KO/TKO", 2)),
        ("Atomweight Muay Thai", "Ryuya Okuwaki", "ryuya-okuwaki", "Thongpoon PK Saenchai", "thongpoon-pk-saenchai", ("a", "KO/TKO", 3)),
        ("Strawweight MMA", "Hiroba Minowa", "hiroba-minowa", "Fabio Henrique", "fabio-henrique", ("a", "Submission", 3)),
        ("Bantamweight Kickboxing", "Ranma", "ranma", "Masahito Okuyama", "masahito-okuyama", ("a", "Decision", 3)),
        ("105 LBS Kickboxing", "Misaki", "misaki", "Duangdawnoi Looksaikongdin", "duangdawnoi", ("b", "Decision", 3)),
        ("Lightweight MMA", "Taiga Orii", "taiga-orii", "Ryo Hirayama", "ryo-hirayama", ("a", "KO/TKO", 2)),
    ],
    "onefightnight50": [
        ("Featherweight Muay Thai", "Ricardo Bravo", "ricardo-bravo", "Bampara Kouyate", "bampara-kouyate", None),
        ("Flyweight Submission Grappling World Championship", "Diogo Reis", "diogo-reis", "Bebeto Oliveira", "bebeto-oliveira", None),
        ("Flyweight Muay Thai", "Suablack Tor Pran49", "suablack-tor-pran49", "Jordan Estupinan", "jordan-estupinan", None),
        ("Flyweight MMA", "Antonio Cesar", "antonio-cesar", "Viet Anh Do", "viet-anh-do", None),
        ("Lightweight MMA", "Ok Rae Yoon", "ok-rae-yoon", "Enzo Sanchez", "enzo-sanchez", None),
        ("Atomweight Muay Thai", "Kana", "kana", "Yu Yau Pui", "yu-yau-pui", None),
        ("Featherweight MMA", "Pedro Dantas", "pedro-dantas", "Adlan Umarov", "adlan-umarov", None),
        ("Bantamweight Kickboxing", "Ferrari Fairtex", "ferrari-fairtex", "Denis Souza Jr.", "denis-souza-jr", None),
        ("Welterweight MMA", "Maurice Abevi", "maurice-abevi", "Dzhabir Dzhabrailov", "dzhabir-dzhabrailov", None),
    ],
}


def discipline(label: str) -> str:
    """mma / mt / kb / grappling from a bout label, as the site stores it."""
    low = label.lower()
    for word, code in (("mma", "mma"), ("muay thai", "mt"), ("kickboxing", "kb"), ("grappling", "grappling")):
        if word in low:
            return code
    return "unknown"


def profile(slug: str) -> str:
    return f"https://www.onefc.com/athletes/{slug}/"
