"""
What the saved ESPN scoreboards in tests/_fixtures/ really say, bout by bout.

Read straight from the JSON (competitors sorted by their "order" field),
NOT produced by scraper/scrape_ufc.py. Fetched 2026-12-14, all three cards
finished.

Each bout, in ESPN's own order (early prelims first, main event last):
  (competition id, start, weight class, scheduled rounds, fighter A, fighter B,
   winner, last round, clock in that round (seconds), "Unofficial Winner ..." details)
  winner   "a" / "b" from the competitors' winner flags, None when neither is set
  details  ESPN's only statement of HOW a bout ended, e.g. ["Kotko"],
           ["Submission"], ["Decision"]. ESPN keeps just the newest 10 detail
           lines per bout, so the list can be empty even for a normal decision
           (401933604), and one bout carries two different ones (401936998).
"""
EVENTS = {
    "20261114": {
        "id": "600061400", "name": "UFC 334", "subtitle": "Gane vs. Hokit",
        "date": "2026-11-14", "start": "2026-11-14T22:00:00Z",
        "venue": "Madison Square Garden, New York, USA",
        "url": "https://www.espn.com/mma/fightcenter/_/id/600061400/league/ufc",
        "main_event": ("Ciryl Gane", "Josh Hokit"),
    },
    "20261205": {
        "id": "600062700", "name": "UFC Fight Night", "subtitle": "Adesanya vs Kopylov",
        "date": "2026-12-05", "start": "2026-12-05T15:00:00Z",
        "venue": "ANB Arena, Riyadh, Saudi Arabia",
        "url": "https://www.espn.com/mma/fightcenter/_/id/600062700/league/ufc",
        "main_event": ("Israel Adesanya", "Roman Kopylov"),
    },
    "20261212": {
        "id": "600061401", "name": "UFC 335", "subtitle": "Oliveira vs. Lopes",
        "date": "2026-12-12", "start": "2026-12-12T22:00:00Z",
        "venue": "T-Mobile Arena, Las Vegas, USA",
        "url": "https://www.espn.com/mma/fightcenter/_/id/600061401/league/ufc",
        "main_event": ("Charles Oliveira", "Diego Lopes"),
    },
}

BOUTS = {
    "20261114": [
        ("401932013", "2026-11-14T22:00Z", "Lightweight", 3, "Evan Elder", "Samuel Sanches", "a", 3, 300, ["Decision"]),
        ("401933936", "2026-11-14T22:00Z", "Bantamweight", 3, "Alatengheili", "Juan Diaz", "b", 3, 300, ["Decision"]),
        ("401922645", "2026-11-14T22:00Z", "W Bantamweight", 3, "Macy Chiasson", "Bia Mesquita", "b", 1, 203, ["Submission"]),
        ("401931774", "2026-11-14T22:00Z", "Lightweight", 3, "Jared Gordon", "Melquizael Costa", "b", 3, 300, ["Decision"]),
        ("401931773", "2026-11-15T00:00Z", "Catch Weight", 3, "Donte Johnson", "Cesar Almeida", "b", 1, 200, ["Kotko"]),
        ("401922643", "2026-11-15T00:00Z", "Lightweight", 3, "Jim Miller", "Terrance McKinney", "b", 1, 113, ["Kotko"]),
        ("401922642", "2026-11-15T00:00Z", "Lightweight", 3, "Drew Dober", "Chris Duncan", "b", 3, 300, ["Decision"]),
        ("401913647", "2026-11-15T00:00Z", "Welterweight", 3, "Stephen Thompson", "Charles Radtke", "a", 3, 174, ["Kotko"]),
        ("401922641", "2026-11-15T02:00Z", "Flyweight", 3, "Bilal Hasan", "Luis Gurule", "b", 3, 300, ["Decision"]),
        ("401922640", "2026-11-15T02:00Z", "Welterweight", 3, "Uroš Medić", "Kevin Holland", None, 3, 300, []),
        ("401922639", "2026-11-15T02:00Z", "Middleweight", 3, "Caio Borralho", "Yousri Belgaroui", "a", 3, 300, ["Decision"]),
        ("401922638", "2026-11-15T02:00Z", "W Bantamweight", 5, "Kayla Harrison", "Amanda Nunes", "a", 4, 89, ["Submission"]),
        ("401913646", "2026-11-15T02:00Z", "Heavyweight", 5, "Ciryl Gane", "Josh Hokit", "a", 5, 300, ["Decision"]),
    ],
    "20261205": [
        ("401937586", "2026-12-05T14:50Z", "Middleweight", 3, "Anvarbek Daniyalbekov", "Robert Bryczek", "a", 3, 300, ["Decision"]),
        ("401933603", "2026-12-05T14:50Z", "Middleweight", 3, "Marco Tulio", "JunYong Park", "b", 3, 300, ["Decision"]),
        ("401933604", "2026-12-05T14:50Z", "Bantamweight", 3, "Pavel Andrusca", "Mehemmedeli Osmanli", "a", 3, 300, []),
        ("401933601", "2026-12-05T14:50Z", "Flyweight", 3, "Bruno Silva", "Jafel Filho", "b", 1, 203, ["Submission"]),
        ("401933605", "2026-12-05T14:50Z", "Middleweight", 3, "Modestino Rodrigues", "Matthieu Letho Duclos", "b", 3, 300, ["Decision"]),
        ("401936473", "2026-12-05T14:50Z", "Lightweight", 3, "Mateusz Rębecki", "Elves Brener", "b", 2, 241, ["Kotko"]),
        ("401933606", "2026-12-05T14:50Z", "Bantamweight", 3, "Abdul Hussein", "Hecher Sosa", "a", 3, 300, ["Decision"]),
        ("401933602", "2026-12-05T14:50Z", "Light Heavyweight", 3, "Uran Satybaldiev", "Ivan Gnizditskiy", "a", 2, 243, ["Kotko"]),
        ("401933600", "2026-12-05T18:00Z", "Light Heavyweight", 3, "Magomed Tuchalov", "Ion Cutelaba", "a", 3, 300, ["Decision"]),
        ("401933599", "2026-12-05T18:00Z", "Lightweight", 3, "Mairon Santos", "Akbar Abdullaev", "a", 2, 44, ["Kotko"]),
        ("401933598", "2026-12-05T18:00Z", "Welterweight", 3, "Levan Chokheli", "Islam Dulatov", "a", 3, 300, ["Decision"]),
        ("401936244", "2026-12-05T18:00Z", "Featherweight", 3, "Luke Riley", "Gabriel Santos", "a", 3, 300, ["Decision"]),
        ("401933596", "2026-12-05T18:00Z", "Welterweight", 5, "Ian Machado Garry", "Yaroslav Amosov", "a", 4, 228, ["Submission"]),
        ("401938020", "2026-12-05T18:00Z", "Middleweight", 5, "Israel Adesanya", "Roman Kopylov", "b", 5, 300, ["Decision"]),
    ],
    "20261212": [
        ("401936140", "2026-12-12T22:00Z", "Flyweight", 3, "Roque Conceição", "Nilson Rojas", "a", 3, 300, ["Decision"]),
        ("401938971", "2026-12-12T22:00Z", "W Strawweight", 3, "Angela Hill", "Shanelle Dyer", "a", 3, 300, ["Decision"]),
        ("401938970", "2026-12-12T22:00Z", "Featherweight", 3, "Malcolm Wellmaker", "John Yannis", "b", 3, 300, ["Decision"]),
        ("401936998", "2026-12-12T22:00Z", "W Bantamweight", 3, "Jacqueline Cavalcanti", "Michelle Montague", "b", 2, 140, ["Kotko", "Submission"]),
        ("401930356", "2026-12-13T00:00Z", "Catch Weight", 3, "Quentin Pasley", "Junior Tafa", "b", 1, 234, ["Kotko"]),
        ("401937588", "2026-12-13T00:00Z", "Bantamweight", 3, "Chris Gutierrez", "Cody Haddon", "b", 2, 96, ["Submission"]),
        ("401937587", "2026-12-13T00:00Z", "Lightweight", 3, "Chase Hooper", "Chris Padilla", None, 2, 88, []),
        ("401936138", "2026-12-13T00:00Z", "Bantamweight", 3, "Kyler Phillips", "Ethyn Ewing", "b", 3, 300, ["Decision"]),
        ("401938150", "2026-12-13T02:00Z", "Light Heavyweight", 3, "Damian Pinas", "Chris Ewert", "a", 1, 151, ["Kotko"]),
        ("401938585", "2026-12-13T02:00Z", "Catch Weight", 3, "King Green", "Jared Gordon", "b", 3, 300, ["Decision"]),
        ("401913651", "2026-12-13T02:00Z", "Flyweight", 3, "Brandon Moreno", "Charles Johnson", "a", 3, 300, ["Decision"]),
        ("401928327", "2026-12-13T02:00Z", "Heavyweight", 5, "Alex Pereira", "Sergei Pavlovich", "a", 2, 148, ["Kotko"]),
        ("401913649", "2026-12-13T02:00Z", "Lightweight", 5, "Charles Oliveira", "Diego Lopes", "b", 1, 58, ["Kotko"]),
    ],
}

METHOD_OF_DETAIL = {"Kotko": "KO/TKO", "Submission": "Submission", "Decision": "Decision"}


def went_the_distance(bout) -> bool:
    return bout[7] == bout[3] and bout[8] >= 299


def label(bout) -> str:
    """The bout label as the site shows it: "W " spelled out, 5-rounders tagged."""
    weight = bout[2]
    if weight.startswith("W "):
        weight = "Women's " + weight[2:]
    return weight + (" (5 rds)" if bout[3] == 5 else "")
