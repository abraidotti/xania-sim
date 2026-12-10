"""Snapshot parsing and diffing (persist.py), on output captured from the test MUD."""

from types import SimpleNamespace

from xania_sim.persist import (Change, Snapshot, TripResult, diff, explain, findings_for, parse_affects,
                               parse_autolist, parse_equipment, parse_items, parse_look_room, parse_practice,
                               parse_score, parse_stat_char, unsaved_reasons)

SCORE = """You are: Persistx the Unforgotten.
Level: 15               Age: 17 years (0 hours)
Race: human             Class: cleric
Sex: neutral            Position: resting
Items: 14 / 63          Weight: 64 / 177
Gold: 1234
Wimpy: 20               Score: 15000 (1000 to next level)

Hit: 33 / 125           Mana: 105 / 156         Move: 115 / 184
You are: hopelessly vulnerable to piercing.
You are: hopelessly vulnerable to bashing.
You are: hopelessly vulnerable to slashing.
You are: hopelessly vulnerable to magic.
Hit roll: 0             Damage roll: 1

Strength: 14 (14)       Intelligence: 14 (14)   Wisdom: 17 (17)
Dexterity: 14 (14)      Constitution: 14 (14)
Practices: 33           Training sessions: 17
Alignment: neutral (0).
"""

INVENTORY = """You are carrying:
     (U) (Glowing) (Humming) the Arbiter's shield
     a key
( 2) a map of the city of Midgaard
     a potion of cure light wounds
     a bag
     (Glowing) a war banner
"""

EQUIPMENT = """You are using:
<used as light>     a hooded brass lantern
<worn on finger>    a ring of protection
<worn on body>      a leather jerkin
<wielded>           a long sword
"""

AFFECTS = """You are affected by:
Spell: 'armor' modifies armor class by -20 for 24 hours.
Spell: 'bless' modifies hit roll by 2 for 26 hours.
Spell: 'bless' modifies save vs spell by -2 for 26 hours.
"""

PRACTICE = """armor               80% bless                1% blindness            1%
cure light           1% cure poison          1% cure serious         1%
mace                40% shield block         1% scrolls              1%
recall              50%
You have 33 practice sessions left.
"""

AUTOLIST = """   action     status
---------------------
ANSI colour    OFF
autoexit       OFF
autoloot       OFF
autosplit      ON
combine items  ON
Your corpse is safe from thieves.
You cannot be summoned.
Compact mode is set.
"""

STAT = """Name: Persistx     Clan: (none)     Rank: (none).
Vnum: 0  Format: pc  Race: human  Sex: neutral  Room: 3014
Act: autoassist autogold no_summon autopeek
Comm: prompt combine show_afk show_def
Long  description: (none)
"""


def test_score():
    s = parse_score(SCORE)
    assert (s["name"], s["title"], s["level"], s["cls"], s["position"]) == ("Persistx", "the Unforgotten", 15,
                                                                            "cleric", "resting")
    assert (s["items"], s["weight"], s["gold"], s["wimpy"], s["xp"]) == (14, 64, 1234, 20, 15000)
    assert (s["hp"], s["max_hp"], s["max_mana"], s["max_moves"]) == (33, 125, 156, 184)
    assert s["stats"] == {"str": "14 (14)", "int": "14 (14)", "wis": "17 (17)", "dex": "14 (14)", "con": "14 (14)"}
    assert s["armour"]["magic"] == "hopelessly vulnerable"
    assert (s["practices"], s["trains"], s["alignment"], s["damroll"]) == (33, 17, 0, 1)


def test_items_count_combined_lines():
    items = parse_items(INVENTORY, r"^You are carrying:")
    assert items.count("a map of the city of Midgaard") == 2
    assert "(U) (Glowing) (Humming) the Arbiter's shield" in items and len(items) == 7
    assert parse_items("A box contains:\n     a bread\n     a scroll of recall\n", "contains:$") == (
        "a bread", "a scroll of recall")
    assert parse_items("You are carrying:\n     Nothing.\n", r"^You are carrying:") == ()
    assert parse_items("You do not see that here.\n", "contains:$") == ()


def test_equipment_affects_practice_autolist_stat():
    eq = parse_equipment(EQUIPMENT)
    assert "<wielded> a long sword" in eq and len(eq) == 4
    affects, hours = parse_affects(AFFECTS)
    assert affects == ("armor: modifies armor class by -20", "bless: modifies hit roll by 2",
                       "bless: modifies save vs spell by -2")
    assert hours["armor: modifies armor class by -20"] == 24
    assert parse_affects("You are affected by:\nSpell: 'armor'.\n")[0] == ("armor",)
    skills = parse_practice(PRACTICE)
    assert skills["armor"] == 80 and skills["cure light"] == 1 and skills["recall"] == 50 and len(skills) == 10
    toggles, settings = parse_autolist(AUTOLIST)
    assert toggles == {"ANSI colour": "OFF", "autoexit": "OFF", "autoloot": "OFF", "autosplit": "ON",
                       "combine items": "ON"}
    assert "Compact mode is set." in settings and len(settings) == 3
    st = parse_stat_char(STAT)
    assert st["room_vnum"] == 3014 and "no_summon" in st["act"] and "show_def" in st["comm"]
    assert parse_look_room("\nMarket Square\n\n  You are standing...") == "Market Square"


def _snap(**kw) -> Snapshot:
    base = dict(level=20, gold=100, hp=50, inventory=("a bag", "a key"), skills={"armor": 85},
                containers={"bag": ("a box",)}, affect_hours={"armor": 24})
    return Snapshot(**(base | kw))


def test_diff_ignores_what_changes_by_itself():
    assert diff(_snap(), _snap(hp=90, affect_hours={"armor": 20})) == []


def test_diff_reports_scalars_dicts_and_lost_or_gained_items():
    changes = diff(_snap(), _snap(gold=0, skills={"armor": 1}, inventory=("a bag", "a bread"),
                                  containers={"bag": ()}))
    assert Change("gold", 100, 0) in changes
    assert Change("skills.armor", 85, 1) in changes
    assert Change("inventory", "a key", None) in changes and Change("inventory", None, "a bread") in changes
    assert Change("container bag", "a box", None) in changes
    assert str(Change("inventory", "a key", None)) == "inventory: lost 'a key'"


def test_expected_losses_come_from_save_cpp_rules():
    world = SimpleNamespace(objects={
        3120: SimpleNamespace(type=18, level=0, values=[0], short_descr="a key"),
        3388: SimpleNamespace(type=9, level=86, values=[0], short_descr="the Arbiter's shield"),
        3032: SimpleNamespace(type=15, level=90, values=[0], short_descr="a bag"),
        3022: SimpleNamespace(type=5, level=7, values=[0], short_descr="a long sword"),
    })
    reasons = unsaved_reasons(world, [3120, 3388, 3032, 3022], 20)
    assert set(reasons) == {"a key", "the Arbiter's shield"}
    assert "save.cpp" in explain(Change("inventory", "(U) (Glowing) the Arbiter's shield", None), reasons, False)
    assert explain(Change("inventory", "a long sword", None), reasons, False) is None
    assert explain(Change("items", 17, 15), reasons, True)
    res = TripResult("quit")
    res.judge(_snap(items=3), _snap(items=2, inventory=("a bag",)), reasons)
    assert [c.field for c, _ in res.expected] == ["items", "inventory"] and res.unexpected == []


def test_findings_group_changes_by_field():
    res = TripResult("crash", unexpected=[Change("immediate: inventory", "a sword", None),
                                          Change("immediate: inventory", "a shield", None),
                                          Change("position", "resting", "standing")])
    fs = {f.signature: f for f in findings_for(res)}
    assert set(fs) == {"persist:crash:inventory", "persist:crash:position"}
    assert fs["persist:crash:inventory"].severity == "high" and fs["persist:crash:position"].severity == "medium"
    assert fs["persist:crash:inventory"].kind == "persist"
