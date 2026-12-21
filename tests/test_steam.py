from pathlib import Path

import pytest

from jarvis.tools.base import ToolError
from jarvis.tools.steam import Steam, installed_games, library_dirs, parse_vdf

LIBRARYFOLDERS = r'''
"libraryfolders"
{
	"0"
	{
		"path"		"{main}"
		"label"		""
		"apps"
		{
			"228980"		"0"
		}
	}
	"1"
	{
		"path"		"{second}"
	}
}
'''


def manifest(app_id: str, name: str) -> str:
    return f'''"AppState"
{{
	"appid"		"{app_id}"
	"Universe"		"1"
	"name"		"{name}"
	"StateFlags"		"4"
	"UserConfig"
	{{
		"language"		"english"
	}}
}}
'''


@pytest.fixture
def steam_dir(tmp_path: Path) -> Path:
    main, second = tmp_path / "Steam", tmp_path / "SteamLibrary"
    for lib in (main, second):
        (lib / "steamapps").mkdir(parents=True)
    # Windows paths in the file use doubled backslashes.
    text = LIBRARYFOLDERS.replace("{main}", str(main).replace("\\", "\\\\")).replace(
        "{second}", str(second).replace("\\", "\\\\")
    )
    (main / "steamapps" / "libraryfolders.vdf").write_text(text, encoding="utf-8")
    (main / "steamapps" / "appmanifest_553850.acf").write_text(encoding="utf-8", data=manifest("553850", "HELLDIVERS™ 2"))
    (main / "steamapps" / "appmanifest_228980.acf").write_text(
        manifest("228980", "Steamworks Common Redistributables"), encoding="utf-8"
    )
    (second / "steamapps" / "appmanifest_548430.acf").write_text(encoding="utf-8", data=manifest("548430", "Deep Rock Galactic"))
    (second / "steamapps" / "appmanifest_bad.acf").write_text('"AppState" { "appid" ', encoding="utf-8")
    return main


def test_parse_vdf_nesting_escapes_and_comments():
    data = parse_vdf('// comment\n"a" { "b" "c\\"d" "e" { "f" "C:\\\\Games" } }')
    assert data == {"a": {"b": 'c"d', "e": {"f": "C:\\Games"}}}


def test_parse_vdf_rejects_unbalanced():
    with pytest.raises(ValueError):
        parse_vdf('"a" { "b" "c" } }')


def test_finds_games_in_every_library_and_skips_redistributables(steam_dir):
    assert len(library_dirs(steam_dir)) == 2
    names = [g.name for g in installed_games(steam_dir)]
    assert names == ["Deep Rock Galactic", "HELLDIVERS™ 2"]


def test_launch_opens_steam_uri_with_app_id(steam_dir):
    opened = []
    steam = Steam(steam_dir, aliases={"HD2": "Helldivers 2"}, opener=opened.append)
    r = steam.launch("hell divers two")
    assert r.ok and r.message == "Launching HELLDIVERS™ 2"
    assert opened == ["steam://rungameid/553850"]
    steam.launch("hd2")
    assert opened[-1] == "steam://rungameid/553850"


def test_unknown_game_is_a_spoken_error(steam_dir):
    steam = Steam(steam_dir, opener=lambda uri: pytest.fail("should not launch"))
    with pytest.raises(ToolError, match="couldn't find minecraft"):
        steam.launch("minecraft")


def test_newly_installed_game_found_after_rescan(steam_dir):
    opened = []
    steam = Steam(steam_dir, opener=opened.append)
    steam.games()
    (steam_dir / "steamapps" / "appmanifest_1145360.acf").write_text(encoding="utf-8", data=manifest("1145360", "Hades"))
    steam.launch("hades")
    assert opened == ["steam://rungameid/1145360"]


def test_downloads_and_playtime(tmp_path):
    steamapps = tmp_path / "steamapps"
    steamapps.mkdir()
    (tmp_path / "steamapps" / "libraryfolders.vdf").write_text('"libraryfolders"\n{\n}\n')
    (steamapps / "appmanifest_1.acf").write_text(
        '"AppState"\n{\n"appid" "1"\n"name" "Big Game"\n"StateFlags" "1026"\n'
        '"BytesToDownload" "200"\n"BytesDownloaded" "50"\n}\n')
    (steamapps / "appmanifest_2.acf").write_text('"AppState"\n{\n"appid" "2"\n"name" "Done Game"\n"StateFlags" "4"\n}\n')
    cfg = tmp_path / "userdata" / "42" / "config"
    cfg.mkdir(parents=True)
    (cfg / "localconfig.vdf").write_text(
        '"UserLocalConfigStore"\n{\n"Software"\n{\n"Valve"\n{\n"Steam"\n{\n"apps"\n{\n'
        '"1"\n{\n"Playtime" "30"\n}\n"2"\n{\n"Playtime" "600"\n}\n}\n}\n}\n}\n}\n')
    s = Steam(tmp_path)
    assert s.downloads().message == "Downloading Big Game 25%."
    assert s.playtime("done game").message == "You've played Done Game for 10 hours."
    assert s.playtime("big game").message == "You've played Big Game for 30 minutes."
    assert s.playtime().message.startswith("Most played: Done Game, 10 hours")
