from pathlib import Path

import pytest

from flights_cli import config


def test_environment_wins_over_env_file(home, monkeypatch):
    (home / ".env").write_text("# note\nPOINTSYEAH_API_KEY='from#file'\nexport FLIGHTS_PROGRAMS=UA, AA\n")
    assert config.get("POINTSYEAH_API_KEY") == "from#file"
    assert config.get_list("FLIGHTS_PROGRAMS") == ["UA", "AA"]
    monkeypatch.setenv("POINTSYEAH_API_KEY", "from-env")
    assert config.get("POINTSYEAH_API_KEY") == "from-env"


def test_a_byte_order_mark_does_not_hide_the_first_setting(home):
    (home / ".env").write_bytes(b"\xef\xbb\xbfFLIGHTS_SOURCES=[gf]\n")
    assert config.get_list("FLIGHTS_SOURCES") == ["gf"]


@pytest.mark.parametrize(
    "value",
    ["[gf kiwi sky]", "[gf, kiwi, sky]", '["gf", "kiwi", "sky"]', '"[gf kiwi sky]"', "gf kiwi sky", "gf,kiwi,sky"],
)
def test_a_list_can_be_written_in_brackets(home, value):
    (home / ".env").write_text(f"FLIGHTS_SOURCES={value}\nFLIGHTS_PROGRAMS=[]\n")
    assert config.get_list("FLIGHTS_SOURCES") == ["gf", "kiwi", "sky"]
    assert config.get_list("FLIGHTS_PROGRAMS") == []


@pytest.mark.parametrize(
    "value", ["home:[SEA PAE] HUBS:[LAS, DEN]", "HOME: [SEA PAE]; HUBS:LAS DEN", "HOME:SEA,PAE;HUBS:LAS,DEN"]
)
def test_groups_can_be_written_in_brackets(monkeypatch, value):
    monkeypatch.setenv("FLIGHTS_GROUPS", value)
    assert config.airport_groups() == {"HOME": ["SEA", "PAE"], "HUBS": ["LAS", "DEN"]}


def test_a_key_added_after_the_example_file_is_used(home):
    example = (Path(__file__).parent.parent / ".env.example").read_text()
    (home / ".env").write_text(example + "POINTSYEAH_API_KEY=real\n")
    assert config.get("POINTSYEAH_API_KEY") == "real"


def test_an_empty_environment_variable_turns_a_setting_off(home, monkeypatch):
    (home / ".env").write_text("FLIGHTS_PROXIES=http://host:1\n")
    monkeypatch.setenv("FLIGHTS_PROXIES", "")
    assert config.get_list("FLIGHTS_PROXIES") == []
