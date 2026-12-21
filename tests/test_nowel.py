from __future__ import annotations

from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

import db
from cogs.nowel import (
    NOWEL_IMAGE_URL,
    NowelCog,
    anonymous_bar_chart,
    anonymous_stats_lines,
    nowel_deadlines,
    nowel_event_embed,
    nowel_results_embed,
)
from config import PARIS
from tests.fakes import FakeBot, FakeChannel, FakeInteraction, FakeUser

GUILD_ID = 2


def _guild():
    return SimpleNamespace(id=GUILD_ID)


def _user(user_id: int, name: str, *, admin: bool = False, bot: bool = False) -> FakeUser:
    user = FakeUser(user_id, name)
    user.guild_permissions = SimpleNamespace(administrator=admin)
    user.bot = bot
    return user


def _when(event, key: str) -> datetime:
    return datetime.fromisoformat(event[key])


def _start_edition(**overrides) -> None:
    params = {
        "guild_id": GUILD_ID,
        "edition_year": 2026,
        "channel_id": 100,
        "close_at": "2026-12-31T23:59:00+01:00",
        "reveal_at": "2027-01-01T10:00:00+01:00",
        "created_by": 1,
    }
    params.update(overrides)
    db.start_nowel_edition(**params)


# --------------------------------------------------------------- logique pure


def test_nowel_deadlines_closes_on_31_12_and_reveals_on_01_01():
    now = datetime(2026, 12, 21, 18, 0, tzinfo=PARIS)

    year, close_at, reveal_at = nowel_deadlines(now)

    assert year == 2026
    assert close_at == datetime(2026, 12, 31, 23, 59, tzinfo=PARIS)
    assert reveal_at == datetime(2027, 1, 1, 10, 0, tzinfo=PARIS)


def test_nowel_deadlines_rolls_over_after_close():
    now = datetime(2027, 1, 1, 12, 0, tzinfo=PARIS)

    year, close_at, reveal_at = nowel_deadlines(now)

    assert year == 2027
    assert close_at == datetime(2027, 12, 31, 23, 59, tzinfo=PARIS)
    assert reveal_at == datetime(2028, 1, 1, 10, 0, tzinfo=PARIS)


def test_bar_chart_is_anonymous_and_sorted():
    chart = anonymous_bar_chart({11: 1, 22: 5, 33: 3})

    lines = chart.strip("`").strip().splitlines()
    assert lines[0].startswith("5 vote(s) |")
    assert lines[1].startswith("3 vote(s) |")
    assert lines[2].startswith("1 vote(s) |")
    assert lines[0].count("█") > lines[1].count("█") > lines[2].count("█")
    assert "<@" not in chart
    for user_id in (11, 22, 33):
        assert str(user_id) not in chart


def test_bar_chart_without_votes():
    assert anonymous_bar_chart({}) == "Aucun vote pour le moment."


def test_bar_chart_limits_the_number_of_bars():
    counts = {user_id: 20 - user_id for user_id in range(1, 15)}

    chart = anonymous_bar_chart(counts)

    assert chart.count("vote(s) |") == 10
    assert "+ 4 autre(s) belette(s) avec des votes" in chart


def test_stats_lines_are_anonymous():
    lines = anonymous_stats_lines(4, {2: 3, 4: 1})
    text = "\n".join(lines)

    assert "**Votes exprimés :** 4" in text
    assert "**Belettes avec au moins un vote :** 2" in text
    assert "<@" not in text


def test_event_embed_uses_papa_nowel_image_and_belettes_wording():
    event = {
        "edition_year": 2026,
        "close_at": datetime(2026, 12, 31, 23, 59, tzinfo=PARIS).isoformat(),
        "reveal_at": datetime(2027, 1, 1, 10, 0, tzinfo=PARIS).isoformat(),
        "closed_at": None,
    }

    embed = nowel_event_embed(event, vote_counts={1: 2, 2: 1}, vote_count=3)

    assert embed.image.url == NOWEL_IMAGE_URL
    assert NOWEL_IMAGE_URL == "https://api.dofusdb.fr/img/monsters/487.png"
    assert "Bonjour les belettes" in embed.description
    assert "/nowel vote" in embed.description
    assert "n'importe quelle belette" in embed.description
    assert "Vote définitif" in embed.description
    assert "inscription" not in embed.description
    assert "compte multiple" not in embed.description
    assert "changer d'avis" not in embed.description
    assert "sa pp" not in embed.description
    assert "31/12 à 23h59" in embed.description
    assert "01/01 à 10h00" in embed.description
    assert "60 min" not in embed.footer.text
    assert "MAJ" not in embed.footer.text
    field = embed.fields[0]
    assert field.name == "📊 Les votes en direct"
    assert "vote(s) |" in field.value
    assert "**Votes exprimés :** 3" in field.value
    assert "<@" not in field.value


def test_results_embed_reveals_winner_with_avatar():
    event = {
        "edition_year": 2026,
        "close_at": datetime(2026, 12, 31, 23, 59, tzinfo=PARIS).isoformat(),
        "reveal_at": datetime(2027, 1, 1, 10, 0, tzinfo=PARIS).isoformat(),
        "closed_at": datetime(2026, 12, 31, 23, 59, tzinfo=PARIS).isoformat(),
    }
    ranking = [(7, 5, "Vullwen"), (8, 2, "Alice")]

    embed = nowel_results_embed(event, ranking, avatar_url="https://cdn.example/avatar.png")

    assert embed.image.url == "https://cdn.example/avatar.png"
    assert embed.thumbnail.url == NOWEL_IMAGE_URL
    assert "**Vullwen**" in embed.description
    assert "belette la plus sage" in embed.description
    assert "<@7>" in embed.description
    assert "5 vote(s)" in embed.description
    assert "7 vote(s) exprimé(s)" in embed.fields[0].value


def test_results_embed_handles_ex_aequo_and_empty_vote():
    event = {
        "edition_year": 2026,
        "close_at": datetime(2026, 12, 31, 23, 59, tzinfo=PARIS).isoformat(),
        "reveal_at": datetime(2027, 1, 1, 10, 0, tzinfo=PARIS).isoformat(),
        "closed_at": datetime(2026, 12, 31, 23, 59, tzinfo=PARIS).isoformat(),
    }

    ex_aequo = nowel_results_embed(event, [(7, 3, "Vullwen"), (8, 3, "Alice")])
    assert "Ex-aequo" in ex_aequo.description
    assert ex_aequo.image.url == NOWEL_IMAGE_URL

    empty = nowel_results_embed(event, [])
    assert "Aucune belette n'a reçu de vote" in empty.description


# ------------------------------------------------------------------ persistance


def test_vote_is_definitive(tmp_path):
    db.reset_for_tests(str(tmp_path / "t.db"))
    _start_edition()

    assert db.cast_nowel_vote(GUILD_ID, 1, 2) is True
    assert db.cast_nowel_vote(GUILD_ID, 1, 3) is False
    assert db.cast_nowel_vote(GUILD_ID, 3, 2) is True

    assert db.get_nowel_vote(GUILD_ID, 1)["target_id"] == 2
    assert db.count_nowel_votes(GUILD_ID) == 2
    assert db.get_nowel_vote_counts(GUILD_ID) == {2: 2}

    db.mark_nowel_closed(GUILD_ID, "2026-12-31T23:59:30+01:00")
    db.mark_nowel_revealed(GUILD_ID, "2027-01-01T10:00:00+01:00", 555)
    event = db.get_nowel_event(GUILD_ID)
    assert event["closed_at"] == "2026-12-31T23:59:30+01:00"
    assert event["results_message_id"] == 555
    assert db.list_pending_nowel_events() == []


def test_ban_removes_votes_and_hides_target_from_counts(tmp_path):
    db.reset_for_tests(str(tmp_path / "t.db"))
    _start_edition()
    db.cast_nowel_vote(GUILD_ID, 1, 3)
    db.cast_nowel_vote(GUILD_ID, 3, 2)
    db.cast_nowel_vote(GUILD_ID, 4, 3)

    removed = db.ban_nowel_user(GUILD_ID, 3, banned_by=1, reason="Multi-comptes")

    assert removed == {"own_vote": 1, "received_votes": 2}
    assert db.is_nowel_banned(GUILD_ID, 3) is True
    assert db.count_nowel_votes(GUILD_ID) == 0
    assert db.get_nowel_vote_counts(GUILD_ID) == {}
    assert db.get_nowel_vote(GUILD_ID, 1) is None
    assert db.get_nowel_vote(GUILD_ID, 4) is None

    # les votants dont le vote a été annulé peuvent revoter, le compte exclu reste exclu
    assert db.cast_nowel_vote(GUILD_ID, 1, 2) is True
    assert db.get_nowel_vote_counts(GUILD_ID) == {2: 1}

    assert db.unban_nowel_user(GUILD_ID, 3) is True
    assert db.is_nowel_banned(GUILD_ID, 3) is False
    assert db.unban_nowel_user(GUILD_ID, 3) is False
    assert [row["user_id"] for row in db.list_nowel_bans(GUILD_ID)] == []


def test_new_edition_resets_votes_and_bans(tmp_path):
    db.reset_for_tests(str(tmp_path / "t.db"))
    _start_edition()
    db.cast_nowel_vote(GUILD_ID, 1, 2)
    db.ban_nowel_user(GUILD_ID, 3, banned_by=1, reason="Multi-comptes")

    _start_edition(
        edition_year=2027,
        close_at="2027-12-31T23:59:00+01:00",
        reveal_at="2028-01-01T10:00:00+01:00",
    )

    event = db.get_nowel_event(GUILD_ID)
    assert event["edition_year"] == 2027
    assert event["closed_at"] is None
    assert db.count_nowel_votes(GUILD_ID) == 0
    assert db.is_nowel_banned(GUILD_ID, 3) is False


# -------------------------------------------------------------------- commandes


@pytest.mark.asyncio
async def test_summon_publishes_event_embed_without_button(tmp_path):
    db.reset_for_tests(str(tmp_path / "t.db"))
    channel = FakeChannel(100)
    cog = NowelCog(FakeBot(channel=channel))
    interaction = FakeInteraction(user=_user(1, "Chef", admin=True), guild=_guild(), channel=channel)

    await NowelCog.summon.callback(cog, interaction)

    assert len(channel.sent) == 1
    message = channel.sent[0]
    assert message.embed.image.url == NOWEL_IMAGE_URL
    assert message.view is None
    event = db.get_nowel_event(GUILD_ID)
    assert event["message_id"] == message.id
    assert event["channel_id"] == 100
    assert _when(event, "close_at").hour == 23
    assert _when(event, "close_at").minute == 59
    assert _when(event, "reveal_at").hour == 10


@pytest.mark.asyncio
async def test_summon_and_stats_require_organizer(tmp_path):
    db.reset_for_tests(str(tmp_path / "t.db"))
    channel = FakeChannel(100)
    cog = NowelCog(FakeBot(channel=channel))
    member = FakeInteraction(user=_user(2, "Belette"), guild=_guild(), channel=channel)

    await NowelCog.summon.callback(cog, member)
    assert channel.sent == []
    assert member.response.messages[0][0] == "Permission refusée."

    chef = FakeInteraction(user=_user(1, "Chef", admin=True), guild=_guild(), channel=channel)
    await NowelCog.summon.callback(cog, chef)

    stats_denied = FakeInteraction(user=_user(2, "Belette"), guild=_guild(), channel=channel)
    await NowelCog.stats.callback(cog, stats_denied)
    assert stats_denied.response.messages[0][0] == "Permission refusée."

    stats_admin = FakeInteraction(user=_user(1, "Chef", admin=True), guild=_guild(), channel=channel)
    await NowelCog.stats.callback(cog, stats_admin)
    embed = stats_admin.response.messages[0][1]["embed"]
    assert "les votes" in embed.title


@pytest.mark.asyncio
async def test_summon_again_keeps_votes(tmp_path):
    db.reset_for_tests(str(tmp_path / "t.db"))
    channel = FakeChannel(100)
    cog = NowelCog(FakeBot(channel=channel))
    chef = FakeInteraction(user=_user(1, "Chef", admin=True), guild=_guild(), channel=channel)
    await NowelCog.summon.callback(cog, chef)
    db.cast_nowel_vote(GUILD_ID, 2, 3)

    await NowelCog.summon.callback(cog, chef)

    assert db.count_nowel_votes(GUILD_ID) == 1
    assert db.get_nowel_event(GUILD_ID)["message_id"] == channel.sent[1].id


@pytest.mark.asyncio
async def test_vote_flow_without_registration_and_definitive(tmp_path):
    db.reset_for_tests(str(tmp_path / "t.db"))
    channel = FakeChannel(100)
    cog = NowelCog(FakeBot(channel=channel))
    chef_user = _user(1, "Chef", admin=True)
    chef = FakeInteraction(user=chef_user, guild=_guild(), channel=channel)
    await NowelCog.summon.callback(cog, chef)

    alice = _user(2, "Alice")
    bob = _user(3, "Bob")
    robot = _user(4, "Bot", bot=True)

    # pas d'inscription : n'importe quelle belette peut voter pour n'importe qui
    vote = FakeInteraction(user=alice, guild=_guild(), channel=channel)
    await NowelCog.vote.callback(cog, vote, bob)
    assert "Vote enregistré" not in vote.response.messages[0][0]
    assert "enregistré" in vote.response.messages[0][0]
    assert "définitif" in vote.response.messages[0][0]
    assert db.get_nowel_vote_counts(GUILD_ID) == {3: 1}

    # vote définitif : impossible de changer d'avis
    again = FakeInteraction(user=alice, guild=_guild(), channel=channel)
    await NowelCog.vote.callback(cog, again, chef_user)
    assert "définitif" in again.response.messages[0][0]
    assert db.get_nowel_vote(GUILD_ID, 2)["target_id"] == 3

    # vote pour soi-même / un bot refusés
    self_vote = FakeInteraction(user=bob, guild=_guild(), channel=channel)
    await NowelCog.vote.callback(cog, self_vote, bob)
    assert "toi-même" in self_vote.response.messages[0][0]

    bot_vote = FakeInteraction(user=bob, guild=_guild(), channel=channel)
    await NowelCog.vote.callback(cog, bot_vote, robot)
    assert "bot" in bot_vote.response.messages[0][0]

    # n'importe quelle cible est acceptée, même un membre sans inscription
    other = _user(5, "Charlotte")
    ok = FakeInteraction(user=bob, guild=_guild(), channel=channel)
    await NowelCog.vote.callback(cog, ok, other)
    assert db.get_nowel_vote_counts(GUILD_ID) == {3: 1, 5: 1}


@pytest.mark.asyncio
async def test_ban_command_blocks_votes(tmp_path):
    db.reset_for_tests(str(tmp_path / "t.db"))
    channel = FakeChannel(100)
    cog = NowelCog(FakeBot(channel=channel))
    chef = _user(1, "Chef", admin=True)
    await NowelCog.summon.callback(
        cog, FakeInteraction(user=chef, guild=_guild(), channel=channel)
    )

    alice = _user(2, "Alice")
    double = _user(3, "Sosie")
    await NowelCog.vote.callback(
        cog, FakeInteraction(user=alice, guild=_guild(), channel=channel), double
    )
    await NowelCog.vote.callback(
        cog, FakeInteraction(user=double, guild=_guild(), channel=channel), alice
    )

    # un membre simple ne peut pas bannir
    denied = FakeInteraction(user=alice, guild=_guild(), channel=channel)
    await NowelCog.ban.callback(cog, denied, double, None)
    assert denied.response.messages[0][0] == "Permission refusée."

    # un organisateur exclut le second compte
    ban = FakeInteraction(user=chef, guild=_guild(), channel=channel)
    await NowelCog.ban.callback(cog, ban, double, "deuxième compte")
    message = ban.response.messages[0][0]
    assert "exclu" in message
    assert "son vote annulé" in message
    assert "1 vote(s) qui le visaient" in message
    assert db.is_nowel_banned(GUILD_ID, 3) is True
    assert db.count_nowel_votes(GUILD_ID) == 0

    # le compte exclu ne peut plus voter, personne ne vote pour lui
    retry_vote = FakeInteraction(user=double, guild=_guild(), channel=channel)
    await NowelCog.vote.callback(cog, retry_vote, alice)
    assert "exclu" in retry_vote.response.messages[0][0]

    target_vote = FakeInteraction(user=alice, guild=_guild(), channel=channel)
    await NowelCog.vote.callback(cog, target_vote, double)
    assert "exclu" in target_vote.response.messages[0][0]

    # Alice, dont le vote a été annulé, peut revoter pour un compte valide
    other = _user(4, "Bob")
    valid = FakeInteraction(user=alice, guild=_guild(), channel=channel)
    await NowelCog.vote.callback(cog, valid, other)
    assert "enregistré" in valid.response.messages[0][0]

    # unban : le compte peut revoter
    unban = FakeInteraction(user=chef, guild=_guild(), channel=channel)
    await NowelCog.unban.callback(cog, unban, double)
    assert "peut à nouveau voter" in unban.response.messages[0][0]
    again = FakeInteraction(user=_user(6, "Zoé"), guild=_guild(), channel=channel)
    await NowelCog.vote.callback(cog, again, double)
    assert "enregistré" in again.response.messages[0][0]


@pytest.mark.asyncio
async def test_scheduler_refreshes_chart_closes_and_reveals(tmp_path):
    db.reset_for_tests(str(tmp_path / "t.db"))
    channel = FakeChannel(100)
    winner = _user(3, "Bob")
    winner.display_avatar = SimpleNamespace(url="https://cdn.example/bob.png")
    bot = FakeBot(channel=channel, users=[winner])
    cog = NowelCog(bot)
    chef = FakeInteraction(user=_user(1, "Chef", admin=True), guild=_guild(), channel=channel)
    await NowelCog.summon.callback(cog, chef)
    announcement = channel.sent[0]
    db.cast_nowel_vote(GUILD_ID, 2, 3)

    event = db.get_nowel_event(GUILD_ID)
    close_at = _when(event, "close_at")
    reveal_at = _when(event, "reveal_at")

    # 1) moins d'une heure après la dernière MAJ : rien ne bouge
    soon = datetime.fromisoformat(event["stats_updated_at"]) + timedelta(minutes=10)
    await cog.run_due_actions(now=soon)
    assert announcement.edits == []

    # 2) une heure plus tard : le graphique anonyme est rafraîchi
    await cog.run_due_actions(now=soon + timedelta(minutes=55))
    assert len(announcement.edits) == 1
    edit = announcement.edits[-1]
    assert edit["view"] is None
    chart_value = edit["embed"].fields[0].value
    assert "vote(s) |" in chart_value
    assert "**Votes exprimés :** 1" in chart_value
    assert "Alice" not in chart_value
    assert "<@3>" not in chart_value

    # 3) clôture le 31/12 : votes refusés, embed marqué clos
    await cog.run_due_actions(now=close_at + timedelta(seconds=30))
    event = db.get_nowel_event(GUILD_ID)
    assert event["closed_at"] is not None
    assert "Votes clos" in announcement.edits[-1]["embed"].footer.text
    late = FakeInteraction(user=_user(2, "Alice"), guild=_guild(), channel=channel)
    await NowelCog.vote.callback(cog, late, winner)
    assert "clos" in late.response.messages[0][0]

    # 4) 1er janvier : résultats révélés avec l'avatar du gagnant
    await cog.run_due_actions(now=reveal_at + timedelta(minutes=5))
    event = db.get_nowel_event(GUILD_ID)
    assert event["revealed_at"] is not None
    assert len(channel.sent) == 2
    results = channel.sent[1]
    assert results.id == event["results_message_id"]
    assert results.embed.image.url == "https://cdn.example/bob.png"
    assert "**Bob**" in results.embed.description

    # 5) plus rien à faire ensuite
    edits_before = len(announcement.edits)
    await cog.run_due_actions(now=reveal_at + timedelta(days=1))
    assert len(announcement.edits) == edits_before
    assert len(channel.sent) == 2


@pytest.mark.asyncio
async def test_scheduler_force_refresh_ignores_hourly_timer(tmp_path):
    db.reset_for_tests(str(tmp_path / "t.db"))
    channel = FakeChannel(100)
    cog = NowelCog(FakeBot(channel=channel))
    chef = FakeInteraction(user=_user(1, "Chef", admin=True), guild=_guild(), channel=channel)
    await NowelCog.summon.callback(cog, chef)
    announcement = channel.sent[0]
    event = db.get_nowel_event(GUILD_ID)

    soon = datetime.fromisoformat(event["stats_updated_at"]) + timedelta(minutes=1)
    await cog.run_due_actions(now=soon, force=True)

    assert len(announcement.edits) == 1


@pytest.mark.asyncio
async def test_scheduler_reveals_even_without_any_vote(tmp_path):
    db.reset_for_tests(str(tmp_path / "t.db"))
    channel = FakeChannel(100)
    cog = NowelCog(FakeBot(channel=channel))
    chef = FakeInteraction(user=_user(1, "Chef", admin=True), guild=_guild(), channel=channel)
    await NowelCog.summon.callback(cog, chef)
    event = db.get_nowel_event(GUILD_ID)

    await cog.run_due_actions(now=_when(event, "reveal_at") + timedelta(minutes=1))

    results = channel.sent[1]
    assert "Aucune belette n'a reçu de vote" in results.embed.description
    assert db.get_nowel_event(GUILD_ID)["revealed_at"] is not None


@pytest.mark.asyncio
async def test_refresh_command_is_admin_only_and_edits_immediately(tmp_path):
    db.reset_for_tests(str(tmp_path / "t.db"))
    channel = FakeChannel(100)
    cog = NowelCog(FakeBot(channel=channel))
    chef = FakeInteraction(user=_user(1, "Chef", admin=True), guild=_guild(), channel=channel)
    await NowelCog.summon.callback(cog, chef)
    announcement = channel.sent[0]
    db.cast_nowel_vote(GUILD_ID, 2, 3)

    denied = FakeInteraction(user=_user(2, "Belette"), guild=_guild(), channel=channel)
    await NowelCog.refresh.callback(cog, denied)
    assert denied.response.messages[0][0] == "Permission refusée."
    assert announcement.edits == []

    # moins d'une heure après la dernière MAJ : le refresh manuel édite quand même
    admin = FakeInteraction(user=_user(1, "Chef", admin=True), guild=_guild(), channel=channel)
    await NowelCog.refresh.callback(cog, admin)

    assert len(announcement.edits) == 1
    assert "**Votes exprimés :** 1" in announcement.edits[-1]["embed"].fields[0].value
    assert admin.followup.messages[0][0].startswith("♻️")


@pytest.mark.asyncio
async def test_refresh_without_event_or_with_deleted_message(tmp_path):
    db.reset_for_tests(str(tmp_path / "t.db"))
    channel = FakeChannel(100)
    cog = NowelCog(FakeBot(channel=channel))
    chef = _user(1, "Chef", admin=True)

    no_event = FakeInteraction(user=chef, guild=_guild(), channel=channel)
    await NowelCog.refresh.callback(cog, no_event)
    assert no_event.response.messages[0][0] == "Aucun event de Nowel en cours."

    await NowelCog.summon.callback(
        cog, FakeInteraction(user=chef, guild=_guild(), channel=channel)
    )
    # message supprimé côté Discord -> l'édition échoue et on le signale
    message = channel.sent[0]
    del channel._messages[message.id]

    broken = FakeInteraction(user=chef, guild=_guild(), channel=channel)
    await NowelCog.refresh.callback(cog, broken)
    assert "Impossible de rafraîchir l'embed" in broken.followup.messages[0][0]


@pytest.mark.asyncio
async def test_stats_button_reveals_names_only_for_organizers(tmp_path):
    db.reset_for_tests(str(tmp_path / "t.db"))
    channel = FakeChannel(100)
    bot = FakeBot(channel=channel, users=[_user(3, "Bob")])
    cog = NowelCog(bot)
    chef = _user(1, "Chef", admin=True)
    await NowelCog.summon.callback(
        cog, FakeInteraction(user=chef, guild=_guild(), channel=channel)
    )
    db.cast_nowel_vote(GUILD_ID, 2, 3)
    db.cast_nowel_vote(GUILD_ID, 4, 3)

    stats = FakeInteraction(user=chef, guild=_guild(), channel=channel)
    await NowelCog.stats.callback(cog, stats)
    view = stats.response.messages[0][1]["view"]
    assert view is not None
    button = view.children[0]
    assert button.label == "Désanonymiser"

    # un membre simple qui tenterait de cliquer est refusé
    denied = FakeInteraction(user=_user(9, "Belette"), guild=_guild(), channel=channel)
    await button.callback(denied)
    assert denied.response.messages[0][0] == "Permission refusée."

    # l'admin voit le classement nominatif
    revealed = FakeInteraction(user=_user(1, "Chef", admin=True), guild=_guild(), channel=channel)
    await button.callback(revealed)
    embed = revealed.response.messages[0][1]["embed"]
    assert "votes nominatifs" in embed.title
    assert "**Bob**" in embed.description
    assert "<@3>" in embed.description
    assert "2 vote(s)" in embed.description


@pytest.mark.asyncio
async def test_reset_requires_two_confirmations(tmp_path):
    db.reset_for_tests(str(tmp_path / "t.db"))
    channel = FakeChannel(100)
    cog = NowelCog(FakeBot(channel=channel))
    chef = _user(1, "Chef", admin=True)
    await NowelCog.summon.callback(
        cog, FakeInteraction(user=chef, guild=_guild(), channel=channel)
    )
    db.cast_nowel_vote(GUILD_ID, 2, 3)
    db.ban_nowel_user(GUILD_ID, 5, banned_by=1, reason="Multi-comptes")

    # un membre simple ne peut pas lancer le reset
    denied = FakeInteraction(user=_user(2, "Belette"), guild=_guild(), channel=channel)
    await NowelCog.reset.callback(cog, denied)
    assert denied.response.messages[0][0] == "Permission refusée."

    step1 = FakeInteraction(user=chef, guild=_guild(), channel=channel)
    await NowelCog.reset.callback(cog, step1)
    view = step1.response.messages[0][1]["view"]
    assert "confirmation 1/2" in step1.response.messages[0][1]["embed"].title
    assert db.count_nowel_votes(GUILD_ID) == 1  # rien n'est supprimé à ce stade

    # premier clic : on demande une seconde confirmation, toujours rien de supprimé
    await view.children[0].callback(step1)
    content, kwargs = step1.response.edits[-1]
    assert "2/2" in content
    final_view = kwargs["view"]
    assert db.count_nowel_votes(GUILD_ID) == 1

    # un non-admin ne peut pas valider la seconde confirmation
    intruder = FakeInteraction(user=_user(2, "Belette"), guild=_guild(), channel=channel)
    await final_view.children[0].callback(intruder)
    assert intruder.response.messages[0][0] == "Permission refusée."
    assert db.count_nowel_votes(GUILD_ID) == 1

    # second clic par l'admin : tout est remis à zéro et l'embed est rafraîchi
    await final_view.children[0].callback(step1)
    assert db.count_nowel_votes(GUILD_ID) == 0
    assert db.list_nowel_bans(GUILD_ID) == []
    event = db.get_nowel_event(GUILD_ID)
    assert event["closed_at"] is None and event["revealed_at"] is None
    assert _when(event, "close_at").hour == 23
    assert "réinitialisé" in step1.response.edits[-1][0]
    assert channel.sent[0].edits  # embed de l'event rafraîchi


@pytest.mark.asyncio
async def test_reset_can_be_aborted(tmp_path):
    db.reset_for_tests(str(tmp_path / "t.db"))
    channel = FakeChannel(100)
    cog = NowelCog(FakeBot(channel=channel))
    chef = _user(1, "Chef", admin=True)
    await NowelCog.summon.callback(
        cog, FakeInteraction(user=chef, guild=_guild(), channel=channel)
    )
    db.cast_nowel_vote(GUILD_ID, 2, 3)

    step = FakeInteraction(user=chef, guild=_guild(), channel=channel)
    await NowelCog.reset.callback(cog, step)
    view = step.response.messages[0][1]["view"]
    await view.children[1].callback(step)  # bouton Annuler

    assert "annulé" in step.response.edits[-1][0]
    assert db.count_nowel_votes(GUILD_ID) == 1
