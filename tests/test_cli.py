import asyncio
import sys
from collections.abc import Callable
from contextlib import closing
from dataclasses import replace
from datetime import timedelta
from pathlib import Path

import httpx
import pytest
from samo_site import DAY, Site, Tour
from telegram_bot import TOKEN, Bot

from tour_parser import cli, telegram
from tour_parser.store import Store


@pytest.fixture
def run(tmp_path: Path, http: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(cli, "new_http", lambda: http)
    monkeypatch.setattr("tour_parser.client.asyncio.sleep", _no_sleep)
    monkeypatch.setenv("COLUMNS", "140")

    def run(*words: str) -> int | str | None:
        monkeypatch.setattr(sys, "argv", ["tour-parser", "--db", f"{tmp_path}/tours.db", *words])
        with pytest.raises(SystemExit) as finished:
            cli.main()
        return finished.value.code

    return run


async def _no_sleep(_: float) -> None: ...


def printed(capsys: pytest.CaptureFixture[str]) -> str:
    return capsys.readouterr().out.replace("\N{NO-BREAK SPACE}", " ")


def test_sync_then_search(run, sites: dict[str, Site], capsys: pytest.CaptureFixture[str]) -> None:
    sites["selfie"].tours = [Tour(price=700_000, cell="Sun [bold]Bay 4* (Beach)")]
    sites["kompas"].tours = [Tour(price=600_000, cell="Sun [bold]Bay 4* (Beach)")]
    assert run("sync", "ala", "ae", "--from", DAY.isoformat()) == 0
    assert "KOMPAS        вариантов: 1" in printed(capsys)
    assert run("search", "ALA", "AE", "--shared", "--meal", "bb") == 0
    output = printed(capsys)
    assert "Sun [bold]Bay 4*" in output and "700 000" in output and "600 000" in output
    assert "FUN&SUN" not in output


def test_a_family_is_asked_for_and_shown(
    run, sites: dict[str, Site], capsys: pytest.CaptureFixture[str]
) -> None:
    sites["kompas"].tours = [Tour(price=900_000)]
    family = ("--adults", "2", "--children", "7,3")
    assert run("sync", "ALA", "AE", "--from", DAY.isoformat(), *family) == 0
    assert "на двоих взрослых и детей 3 и 7 лет" in printed(capsys)
    assert {search["AGES"] for search in sites["kompas"].searches} == {"3,7"}
    assert run("search", "ALA", "AE", *family) == 0
    output = printed(capsys)
    assert "900 000" in output and "Цены за двоих взрослых и детей 3 и 7 лет" in output
    assert run("search", "ALA", "AE", "--adults", "1", "--children", "3") == 0
    assert "tour-parser sync ALA AE --adults 1 --children 3\n" in printed(capsys)


def test_flights_are_shown_and_can_be_required_to_match(
    run, sites: dict[str, Site], capsys: pytest.CaptureFixture[str]
) -> None:
    lagoon = Tour(hotel_id="2", cell="Lagoon 4* (Beach)")
    sites["selfie"].tours = [Tour(price=700_000), replace(lagoon, departure="05:10")]
    sites["kompas"].tours = [Tour(price=600_000), replace(lagoon, seats="RY")]
    run("sync", "ALA", "AE", "--from", DAY.isoformat())
    capsys.readouterr()
    run("search", "ALA", "AE", "--same-flight")
    output = printed(capsys)
    assert "чартер в 03:00" in output and "тот же рейс" in output and "Lagoon" not in output
    run("search", "ALA", "AE", "--confirmed", "--shared")
    assert "Lagoon" not in printed(capsys)


def test_a_dear_operator_is_named_when_it_is_in_the_table(
    run, sites: dict[str, Site], capsys: pytest.CaptureFixture[str]
) -> None:
    for operator, extra, seats in (("kompas", 0, "YY"), ("selfie", 165_000, "RY")):
        sites[operator].tours = [
            Tour(hotel_id=name, cell=f"{name} 4* (Beach)", price=price + extra, seats=seats)
            for name, price in (
                ("Coral", 510_000),
                ("Lagoon", 520_000),
                ("Palm", 530_000),
                ("Reef", 540_000),
                ("Dune", 550_000),
            )
        ]
    run("sync", "ALA", "AE", "--from", DAY.isoformat())
    sentence = "дороже, чем у KOMPAS, примерно на 165 тыс., хотя рейс тот же."
    run("search", "ALA", "AE")
    assert printed(capsys).count(sentence) == 1
    run("search", "ALA", "AE", "--confirmed")
    output = printed(capsys)
    assert "550 000" in output and sentence not in output


def test_a_price_limit_leaves_the_dearer_operators_beside_the_cheapest(
    run, sites: dict[str, Site], capsys: pytest.CaptureFixture[str]
) -> None:
    palm = Tour(hotel_id="2", cell="Palm 4* (Bay)", price=900_000)
    sites["kompas"].tours = [Tour(price=500_000), palm]
    sites["selfie"].tours = [Tour(price=700_000)]
    run("sync", "ALA", "AE", "--from", DAY.isoformat())
    capsys.readouterr()
    run("search", "ALA", "AE", "--max-price", "600000")
    output = printed(capsys)
    assert "500 000" in output and "700 000" in output and "Palm" not in output


def test_a_price_beyond_the_cut_is_called_unread(
    run, sites: dict[str, Site], capsys: pytest.CaptureFixture[str]
) -> None:
    sites["selfie"].tours = [Tour(price=500_000)]
    sites["kompas"].page_size = 1
    sites["kompas"].tours = [
        Tour(hotel_id=name, cell=f"{name} 4* (Beach)", price=price)
        for name, price in (("Lagoon", 300_000), ("Palm", 900_000))
    ]
    run("sync", "ALA", "AE", "--from", DAY.isoformat())
    assert "только самые дешёвые на каждый день" in printed(capsys)
    run("search", "ALA", "AE")
    output = printed(capsys)
    assert "не прочитано" in output and "дороже 300 тыс." in output and "Palm" not in output


def test_search_without_prices_says_what_to_run(run, capsys: pytest.CaptureFixture[str]) -> None:
    assert run("search", "ALA", "TR") == 0
    assert "tour-parser sync ALA TR" in printed(capsys)


def test_without_a_command_the_page_opens(run, monkeypatch: pytest.MonkeyPatch) -> None:
    served = []
    monkeypatch.setattr(cli, "serve", lambda *args, **options: served.append((args[1], options)))
    assert run() == 0
    assert run("serve", "--port", "9000", "--no-browser") == 0
    assert served == [(8790, {"open_browser": True}), (9000, {"open_browser": False})]


def test_sync_fails_when_nobody_answers(run, sites: dict[str, Site]) -> None:
    for site in sites.values():
        site.status = 500
    assert run("sync", "ALA", "AE") == 1


@pytest.mark.parametrize(
    ("option", "value", "message"),
    [
        ("--from", "2020-01-01", "уже прошло"),
        ("--from", "9999-12-31", "слишком далеко"),
        ("--from", "завтра", "«завтра» не дата"),
        ("--nights", "9-7", "первое число больше второго"),
        ("--nights", "week", "нужно 7 или 7-10"),
        ("--nights", "7-40", "от 1 до 28"),
        ("--days", "0", "от 1 до 14"),
        ("--adults", "5", "от 1 до 4"),
        ("--children", "18", "от 0 до 17"),
    ],
)
def test_bad_arguments_are_explained_and_never_reach_the_operators(
    run, sites: dict[str, Site], capsys: pytest.CaptureFixture[str], option, value, message
) -> None:
    assert run("sync", "ALA", "AE", option, value) == 2
    assert message in capsys.readouterr().err
    assert not any(site.requests for site in sites.values())


def test_a_search_with_reversed_days_is_refused(run) -> None:
    days = ("--from", DAY.isoformat(), "--to", (DAY - timedelta(days=1)).isoformat())
    assert "раньше" in str(run("search", "ALA", "AE", *days))


def test_a_file_that_is_not_an_index_is_named(run, tmp_path: Path) -> None:
    (tmp_path / "tours.db").write_text("something else entirely")
    assert "tours.db: file is not a database" in str(run("search", "ALA", "AE"))


ONE_DAY = ("ALA", "AE", "--from", DAY.isoformat(), "--days", "1")


def test_a_watch_is_added_run_and_removed_in_the_terminal(
    run,
    sites: dict[str, Site],
    connect: Callable[[], httpx.AsyncClient],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(cli, "new_http", connect)
    sites["kompas"].tours = [Tour(price=600_000)]
    assert run("watch", "add", *ONE_DAY, "--max-price", "700000", "--meal", "bb") == 0
    output = printed(capsys)
    assert "1. Алматы → ОАЭ" in output and "вариант до 700 000" in output
    assert "Свежих цен нет, их прочитает tour-parser watch run." in output
    assert run("watch", "add", *ONE_DAY, "--max-price", "700000", "--meal", "BB") == 0
    assert "уже следит" in printed(capsys)

    assert run("watch", "run") == 0
    output = printed(capsys)
    assert "KOMPAS        вариантов: 1" in output
    assert "Sun Bay Hotel 4*, " in output and "завтрак: 600 000 у KOMPAS, новый вариант" in output
    assert "\n   https://online.kz.kompastour.com/search_tour?" in output
    sites["kompas"].requests.clear()
    assert run("watch", "run") == 0
    output = printed(capsys)
    assert "читать снова рано" in output and "Новостей нет." in output
    assert sites["kompas"].requests == []

    assert run("watch", "list") == 0
    output = printed(capsys)
    assert "завтрак или лучше. Сообщу" in output
    assert "Сейчас от 600 000 у KOMPAS, Sun Bay Hotel." in output and "новый вариант" in output
    assert "номером 7 нет" in str(run("watch", "remove", "7"))
    assert run("watch", "remove", "1") == 0
    run("watch")
    assert "ни за чем не следит" in printed(capsys)


def test_sync_tells_the_news_of_the_watches_and_sends_them(
    run,
    sites: dict[str, Site],
    connect: Callable[[], httpx.AsyncClient],
    bot: Bot,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(cli, "new_http", connect)
    sites["kompas"].tours = [Tour(price=600_000)]
    run("sync", *ONE_DAY)
    run("watch", "add", *ONE_DAY)
    with closing(Store(tmp_path / "tours.db")) as store:
        asyncio.run(telegram.connect(store, connect(), TOKEN, ""))
    capsys.readouterr()
    sites["kompas"].tours = [Tour(price=500_000)]
    assert run("sync", *ONE_DAY) == 0
    assert "дешевле на 100 000 (17%)" in printed(capsys)
    assert "дешевле на 100 000 (17%)" in bot.texts[-1].replace("\N{NO-BREAK SPACE}", " ")
    bot.status = 500
    sites["kompas"].tours = [Tour(price=400_000)]
    assert run("sync", *ONE_DAY) == 1
    assert "в Telegram не ушло. Telegram ответил: Too Many" in capsys.readouterr().err


def test_a_quiet_run_prints_only_news_and_problems(
    run,
    sites: dict[str, Site],
    connect: Callable[[], httpx.AsyncClient],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(cli, "new_http", connect)
    sites["kompas"].tours = [Tour(price=600_000)]
    sites["selfie"].status = 500
    run("watch", "add", *ONE_DAY)
    capsys.readouterr()
    assert run("watch", "run", "--quiet") == 0
    output = printed(capsys)
    lines = output.strip().splitlines()
    assert lines[0].endswith("на двоих: Selfie Travel HTTP 500")
    assert "вариантов:" not in output and "новый вариант" in lines[-2]
    assert run("watch", "run", "--quiet") == 0
    assert printed(capsys) == ""


def test_telegram_is_connected_in_the_terminal_without_showing_the_token(
    run,
    connect: Callable[[], httpx.AsyncClient],
    bot: Bot,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(cli, "new_http", connect)
    monkeypatch.setattr("builtins.input", lambda prompt: "")
    monkeypatch.setattr(cli.getpass, "getpass", lambda prompt: "123:wrong")
    assert "не похоже на токен" in str(run("watch", "telegram"))
    monkeypatch.setattr(cli.getpass, "getpass", lambda prompt: TOKEN)
    assert run("watch", "telegram") == 0
    output = capsys.readouterr().out
    assert "бот 123456789, чат 4242" in output and TOKEN not in output
    assert bot.texts == [telegram.GREETING]
    assert run("watch", "telegram", "--off") == 0
    with closing(Store(tmp_path / "tours.db")) as store:
        assert telegram.stored(store) is None


def test_one_hotel_can_be_watched_by_its_name(
    run,
    sites: dict[str, Site],
    connect: Callable[[], httpx.AsyncClient],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(cli, "new_http", connect)
    sites["kompas"].tours = [
        Tour(hotel_id="1", cell="Sun Bay Hotel 4* (Beach)"),
        Tour(hotel_id="2", cell="Sun Palace 5* (Beach)", price=900_000),
    ]
    run("sync", *ONE_DAY)
    assert "разные отели: Sun Bay Hotel, Sun Palace" in str(
        run("watch", "add", *ONE_DAY, "--hotel", "sun")
    )
    assert "нет отеля «Moon»" in str(run("watch", "add", *ONE_DAY, "--hotel", "Moon"))
    capsys.readouterr()
    assert run("watch", "add", *ONE_DAY, "--hotel", "palace SUN") == 0
    output = printed(capsys)
    assert "1. Sun Palace: Алматы → ОАЭ" in output and "Сейчас от 900 000 у KOMPAS" in output
    with closing(Store(tmp_path / "tours.db")) as store:
        [watch] = store.watches()
    assert watch.hotel_key == "sun-palace"
