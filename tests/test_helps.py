"""Help coverage: the game's help matching rules, the gap checks, and classifying canned live replies."""

import sqlite3

from xania_sim import helps as H
from xania_sim.findings import Journal

E = H.HelpEntry
SUMMARY = E(-1, "SUMMARY", "- Here's a list of |Csome|w general commands -\nnorth south east west\n", "Help.are", 59)
AREAS = E(0, "AREAS", "Syntax: areas [min level [max level]]\n\nAREAS shows you a list of areas in the game, "
                      "optionally between two levels.\n", "Help.are", 200)
OPEN = E(0, "OPEN CLOSE LOCK UNLOCK PICK", "Syntax: open   <object|direction>\nSyntax: pick   <object|direction>\n\n"
                                           "OPEN and CLOSE open and close an object or a door, if you can.\n",
         "Help.are", 867)
PICK = E(-1, "PICK 'PICK LOCK'", "Syntax: pick <object|direction>\n\nLock picking is the art of opening a lock "
                                 "without its key; thieves love it.\n", "HelpGroups.are", 826)
MISSILES = E(0, "'ACID BLAST' FIREBALL 'LIGHTNING BOLT'\n  'MAGIC MISSILE'",
             "Syntax: cast 'magic missile' <victim>\n\nThese spells hurt their victim, the more the higher you are.\n",
             "Help.are", 1773)
AUTO = E(0, "AUTO AUTOLOOT AUTOSPLIT\nAUTOPEEK", "Syntax: autoloot\n\nThe auto commands turn on things you'd "
                                              "otherwise do by hand after each fight, like looting.\n", "x.are", 514)
HASTE = E(0, "HASTE", "Syntax: caste haste <character>\n\nThis increases the speed of a character, see also help "
                      "nonsuch.\n", "Help.are", 2081)
FLY = E(0, "FLY", "Syntax: cast 'fly' <character>\nThis spell lets you fly.", "Help.are", 3000)
CLANS = E(0, "CLANCHANNELS", "Syntax:   |Gclantalk <message>|w\n\nTalk to the other members of your clan, wherever "
                             "they are in the realm.\n", "HelpClans.are", 85)
GODS = E(95, "GODS ADVANCE", "Syntax: advance <character> <level>\n\nRaises a character to a level, as only the "
                             "highest gods may.\n", "Help.are", 1100)
TAX = E(0, "TAX TAXES", "Gold is taxed when you deposit it in a bank anywhere in the realm, at a small rate.\n",
        "HelpRomXania.are", 465)
ENTRIES = [SUMMARY, AREAS, OPEN, PICK, MISSILES, AUTO, HASTE, FLY, CLANS, GODS, TAX]

CPP = """
    add_command("north", do_north, Position::Type::Standing, 0, CommandLogLevel::Never, false);
    add_command("north", do_north, Position::Type::Standing, 0, CommandLogLevel::Never, false);
    add_command("areas", do_areas);
    add_command("cast", do_cast, Position::Type::Fighting);
    add_command("open", do_open, Position::Type::Resting);
    add_command("pick", do_pick, Position::Type::Resting);
    add_command("autoloot", do_autoloot);
    add_command("autopeek", do_autopeek);
    add_command("clantalk", do_clantalk);
    add_command("sit", do_sit, Position::Type::Sleeping);
    add_command("qui", do_qui, Position::Type::Dead, 0, CommandLogLevel::Normal, false);
    add_command("quit", do_quit);
    add_command("advance", do_advance, Position::Type::Dead, ML, CommandLogLevel::Always);
    add_command("goto", do_goto, Position::Type::Dead, L8);
    add_command("mpecho", do_mpecho, Position::Type::Dead, 0, CommandLogLevel::Normal, false);
"""
SOURCES = {"InterpreterImpl.cpp": CPP,
           "act_comm.cpp": 'void do_qui(Char *ch) { ch->send_line("If you want to QUIT, spell it out."); }\n'
                           'void do_quit(Char *ch) {\n    save(ch);\n}\nvoid do_motd(Char *ch) { do_help(ch, "motd"); }',
           "MudImpl.cpp": 'do_help(desc->character(), "selectrace");\nconst auto *g = help_.lookup(0, "greeting");'}


def catalog() -> H.Catalog:
    commands = H.parse_commands(CPP)
    return H.Catalog(ENTRIES, commands, {"magic missile": (True, 1), "fly": (True, 10), "haste": (True, 20),
                                         "pick lock": (False, 5), "venom": (True, 30), "dragon breath": (True, None)},
                     ["attack"], ["mage"], ["human", "hobbit"], ["smile"], H.source_help_topics(SOURCES),
                     H.guard_commands(commands, SOURCES), {"HelpLore.are": 3})


# -- matching rules ----------------------------------------------------------------------------------------------
def test_keywords_split_on_spaces_and_quotes_but_not_line_breaks():
    assert H.split_args("'ACID BLAST' FIREBALL\n  'MAGIC MISSILE'") == ["ACID BLAST", "FIREBALL\n", "MAGIC MISSILE"]
    assert AUTO.names == ("auto", "autoloot", "autosplit\nautopeek")


def test_is_name_is_exact_or_every_word_a_prefix():
    assert H.is_name("magic missile", MISSILES.keywords)
    assert H.is_name("ar", "AREAS") and H.is_name("fire", MISSILES.keywords)
    assert not H.is_name("areass", "AREAS") and not H.is_name("autopeek", AUTO.keywords)
    assert not H.is_name("lig bo", MISSILES.keywords)  # "bo" prefixes no keyword: "lightning bolt" is one
    assert H.is_name("pick lock", OPEN.keywords)  # "pick" and "lock" are both keywords of OPEN ...


def test_lookup_takes_the_first_match_the_level_reaches():
    assert H.lookup(ENTRIES, 1, "pick lock") is OPEN  # ... so PICK LOCK's own entry is never reached
    assert H.lookup(ENTRIES, 1, "advance") is None and H.lookup(ENTRIES, 100, "advance") is GODS
    assert H.lookup(ENTRIES, 1, "xyzzy") is None


def test_colour_codes_vanish_and_other_bars_are_swallowed():
    assert H.strip_colour("|Csome|w and || <object|direction>") == "some and | <objectdirection>"
    assert H.lost_bars(OPEN.text) == ["Syntax: open   <object|direction>", "Syntax: pick   <object|direction>"]
    assert H.lost_bars(CLANS.text) == []


# -- what the game has -------------------------------------------------------------------------------------------
def test_commands_levels_and_hidden_ones():
    cmds = {c.name: c for c in H.parse_commands(CPP)}
    assert cmds["advance"].level == 100 and cmds["goto"].level == 92 and cmds["areas"].level == 0
    assert not cmds["north"].show and cmds["cast"].show and cmds["cast"].fun == "do_cast"
    assert H.guard_commands(list(cmds.values()), SOURCES) == {"qui"}
    assert H.source_help_topics(SOURCES) == {"motd": "act_comm.cpp", "selectrace": "MudImpl.cpp",
                                             "greeting": "MudImpl.cpp"}


def test_topics_skip_guards_mob_programs_and_unlearnable_skills():
    c = catalog()
    mortal = {t.name: t.category for t in c.topics()}
    assert mortal["north"] == "command" and mortal["magic missile"] == "spell" and mortal["pick lock"] == "skill"
    assert mortal["hobbit"] == "race" and mortal["selectrace"] == "source" and mortal["alignment"] == "concept"
    assert "qui" not in mortal and "mpecho" not in mortal and "dragon breath" not in mortal and "advance" not in mortal
    assert {t.name for t in c.topics(immortal=True)} == {"advance", "goto"}


# -- classification ----------------------------------------------------------------------------------------------
def gaps(topic, category="command", trust=1, shown=...):
    c = catalog()
    t = H.Topic(topic, category)
    return H.classify(t, H.lookup(c.entries, trust, topic) if shown is ... else shown, c.entries, trust)


def test_missing_says_where_else_it_is_documented():
    [g] = gaps("clantalk")
    assert g.kind == "missing" and g.title == "No help for the command 'clantalk'"
    assert g.evidence["documented_in"] == ["CLANCHANNELS"]
    [g] = gaps("autopeek")
    assert "autosplit\nautopeek" in g.evidence["near"] or g.evidence["near"]
    assert gaps("advance") == []  # it has help, just not at level 1: reported (if at all) as unreachable


def test_wrong_entry_when_an_earlier_entry_shadows_its_own():
    [g] = gaps("pick lock", "skill")
    assert g.kind == "wrong-entry" and g.evidence["own"]["where"] == "HelpGroups.are:826"
    assert gaps("are") == []  # a prefix of AREAS is still about areas
    [g] = gaps("lock", "concept", shown=MISSILES)  # the game showed something unrelated
    assert g.kind == "wrong-entry"


def test_stub_and_present():
    [g] = gaps("fly", "spell")
    assert g.kind == "stub" and g.severity == "low"
    assert gaps("areas") == [] and gaps("magic missile", "spell") == []


def test_entry_checks():
    c = catalog()
    found = {(g.kind, g.key) for g in H.entry_gaps(c, immortal=False)}
    assert ("shadowed", "PICK 'PICK LOCK'") in found
    assert ("duplicate", "pick") in found
    assert ("unloaded", "HelpLore.are") in found
    assert ("bad-ref", "HASTE") in found and ("garbled", "OPEN CLOSE LOCK UNLOCK PICK") in found
    assert ("orphan", "TAX TAXES") in found and ("orphan", "AREAS") not in found
    [haste] = [g for g in H.entry_gaps(c, False) if g.key == "HASTE" and g.kind == "bad-ref"]
    assert haste.evidence["refs"] == ["Syntax names no command: caste", "refers to help nonsuch, which doesn't exist"]
    assert {g.kind for g in H.entry_gaps(c, immortal=True)} <= {"duplicate", "bad-ref", "orphan", "shadowed"}


def test_unreachable_mortal_topics():
    gods = E(95, "SIT", "Syntax: sit\n\nOnly gods may read about sitting down, for some reason or another.\n")
    [g] = H.unreachable([gods], [H.Topic("sit", "command")])
    assert g.kind == "unreachable" and "level 95" in g.title


def test_references():
    assert H.references("See also: |c'help lorekeepers' 'help lorephilosophy'|w") == ["lorekeepers", "lorephilosophy"]
    assert H.references("(see also clone, vnum, stat, set)") == ["clone", "vnum", "stat", "set"]
    assert H.references("See also the help sections for individual spells.") == []
    assert H.references("provide one - see help afk).") == ["afk"]


# -- live replies --------------------------------------------------------------------------------------------------
def reply(topic: str, text: str, category: str = "command", trust: int = 1):
    return H.check_reply(H.Topic(topic, category), text, catalog(), trust)


def test_replies_are_identified_with_and_without_a_keyword_line():
    assert reply("areas", "AREAS\nSyntax: areas [min level [max level]]\n\nAREAS shows you a list of areas in the "
                          "game, optionally between two levels.\n\n") == ([], True)
    gaps_, agrees = reply("summary", "- Here's a list of some general commands -\nnorth south east west\n\n", "concept")
    assert agrees and [g.kind for g in gaps_] == ["stub"]  # level -1: no keyword line, just the (short) text
    gaps_, agrees = reply("pick lock", "OPEN CLOSE LOCK UNLOCK PICK\nSyntax: open   <objectdirection>\nSyntax: pick"
                                       "   <objectdirection>\n\nOPEN and CLOSE open and close an object or a door, if "
                                       "you can.\n", "skill")
    assert agrees and [g.kind for g in gaps_] == ["wrong-entry"]


def test_imotd_comes_without_its_keyword_line():
    imotd = E(91, "IMOTD", "Read: help ximm, help commandments for newer rules, and be nice to the mortals.\n\n"
                           "|g[Hit return to continue]|w\n")  # the session pages past this, so the reply lacks it
    assert H.identify("Read: help ximm, help commandments for newer rules, and be nice to the mortals.\n",
                      ENTRIES + [imotd]) is imotd


def test_no_help_and_surprises():
    gaps_, agrees = reply("sit", "No help on that word.\n\n")
    assert agrees and [g.kind for g in gaps_] == ["missing"]
    gaps_, agrees = reply("sit", "No help on that word.\nTip: type 'help' to see the main help menu.\n")  # a tip too
    assert agrees and [g.kind for g in gaps_] == ["missing"]
    gaps_, agrees = reply("areas", "No help on that word.\n")  # the files say there is
    assert not agrees and [g.kind for g in gaps_] == ["mismatch"]
    gaps_, agrees = reply("sit", "You sit down on the floor, not in the files at all.\n")
    assert not agrees and [g.kind for g in gaps_] == ["mismatch"]


def test_findings_are_deduplicated_by_signature():
    db = sqlite3.connect(":memory:")
    j = Journal(db)
    [g] = gaps("clantalk")
    f = H.to_finding("mortal", g, "python -m xania_sim helps --only clantalk")
    assert f.kind == "help-missing" and f.signature == "help:mortal:missing:clantalk" and f.severity == "medium"
    run = j.start_run("helps", "Help coverage (mortal)")
    assert j.record(run, f) and not j.record(run, f)
    assert [r["count"] for r in j.findings()] == [2]


def test_summary_groups_by_kind():
    rep = H.static_report(catalog())
    text = H.summary(rep)
    assert "missing (" in text and "command (" in text and "clantalk" in text and "shadowed (1)" in text
