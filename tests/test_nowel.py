from __future__ import annotations

from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

import db
from cogs.nowel import (
    NOWEL_IMAGE_URL,
    NowelCog,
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


def _user(user_id: int, name: str, *, admin: bool = False) -> FakeUser:
    user = FakeUser(user_id, name)
    user.guild_permissions = SimpleNamespace(administrator=admin)
    return user


def _when(event, key: str) -> datetime:
    return datetime.fromisoformat(event[key])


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


def test_anonymous_stats_never_leak_a_name():
    lines = anonymous_stats_lines([1, 2, 3, 4], {2: 3, 4: 1}, 4)
    text = "\n".join(lines)

    assert "**Inscrits :** 4" in text
    assert "**Votes exprimés :** 4" in text
    assert "**En tête :** 3 vote(s) — 1 personne(s)" in text
    assert "1 personne(s) à 3 vote(s)" in text
    assert "2 personne(s) à 0 vote(s)" in text
    assert "<@" not in text


def test_anonymous_stats_without_votes():
    lines = anonymous_stats_lines([1, 2], {}, 0)

    assert "**Inscrits :** 2" in lines
    assert "_Aucun vote pour le moment._" in lines


def test_event_embed_uses_dofusdb_monster_image():
    event = {
        "edition_year": 2026,
        "close_at": datetime(2026, 12, 31, 23, 59, tzinfo=PARIS).isoformat(),
        "reveal_at": datetime(2027, 1, 1, 10, 0, tzinfo=PARIS).isoformat(),
        "closed_at": None,
    }

    embed = nowel_event_embed(
        event,
        participant_ids=[1, 2],
        vote_counts={1: 1},
        vote_count=1,
        last_stats_at=datetime(2026, 12, 21, 18, 0, tzinfo=PARIS),
    )

    assert embed.image.url == NOWEL_IMAGE_URL
    assert "Papa Nowel" in embed.title
    assert "31/12 à 23h59" in embed.description
    assert "01/01 à 10h00" in embed.description
    assert "/nowel vote" in embed.description
    assert "toutes les 60 min" in embed.footer.text
    assert embed.fields[0].name == "📊 Statistiques anonymes"
    assert "<@" not in embed.fields[0].value


def test_results_embed_reveals_winner_with_avatar():
    event = {
        "edition_year": 2026,
        "close_at": datetime(2026, 12, 31, 23, 59, tzinfo=PARIS).isoformat(),
        "reveal_at": datetime(2027, 1, 1, 10, 0, tzinfo=PARIS).isoformat(),
        "closed_at": datetime(2026, 12, 31, 23, 59, tzinfo=PARIS).isoformat(),
    }
    ranking = [(7, 5, "Vullwen"), (8, 2, "Alice"), (9, 0, "Bob")]

    embed = nowel_results_embed(
        event,
        ranking,
        participant_count=3,
        avatar_url="https://cdn.example/avatar.png",
    )

    assert embed.image.url == "https://cdn.example/avatar.png"
    assert embed.thumbnail.url == NOWEL_IMAGE_URL
    assert "**Vullwen**" in embed.description
    assert "<@7>" in embed.description
    assert "5 vote(s)" in embed.description
    assert "Bob" not in embed.description
    assert "3 inscrit(s)" in embed.fields[0].value


def test_results_embed_handles_ex_aequo_and_empty_vote():
    event = {
        "edition_year": 2026,
        "close_at": datetime(2026, 12, 31, 23, 59, tzinfo=PARIS).isoformat(),
        "reveal_at": datetime(2027, 1, 1, 10, 0, tzinfo=PARIS).isoformat(),
        "closed_at": datetime(2026, 12, 31, 23, 59, tzinfo=PARIS).isoformat(),
    }

    ex_aequo = nowel_results_embed(
        event, [(7, 3, "Vullwen"), (8, 3, "Alice")], participant_count=2
    )
    assert "Ex-aequo" in ex_aequo.description
    assert ex_aequo.image.url == NOWEL_IMAGE_URL

    empty = nowel_results_embed(event, [(7, 0, "Vullwen")], participant_count=1)
    assert "Aucun vote" in empty.description


# ------------------------------------------------------------------ persistance


def test_vote_is_unique_and_replaced(tmp_path):
    db.reset_for_tests(str(tmp_path / "t.db"))
    db.start_nowel_edition(
        guild_id=GUILD_ID,
        edition_year=2026,
        channel_id=100,
        close_at="2026-12-31T23:59:00+01:00",
        reveal_at="2027-01-01T10:00:00+01:00",
        created_by=1,
    )
    for user_id in (1, 2, 3):
        assert db.add_nowel_participant(GUILD_ID, user_id, f"user-{user_id}") is True
    assert db.add_nowel_participant(GUILD_ID, 1, "user-1") is False

    db.set_nowel_vote(GUILD_ID, 1, 2)
    db.set_nowel_vote(GUILD_ID, 3, 2)
    db.set_nowel_vote(GUILD_ID, 3, 1)

    assert db.count_nowel_participants(GUILD_ID) == 3
    assert db.count_nowel_votes(GUILD_ID) == 2
    assert db.get_nowel_vote(GUILD_ID, 3)["target_id"] == 1
    assert db.get_nowel_vote_counts(GUILD_ID) == {1: 1, 2: 1}

    db.mark_nowel_closed(GUILD_ID, "2026-12-31T23:59:30+01:00")
    db.mark_nowel_revealed(GUILD_ID, "2027-01-01T10:00:00+01:00", 555)
    event = db.get_nowel_event(GUILD_ID)
    assert event["closed_at"] == "2026-12-31T23:59:30+01:00"
    assert event["results_message_id"] == 555
    assert db.list_pending_nowel_events() == []


def test_new_edition_resets_participants_and_votes(tmp_path):
    db.reset_for_tests(str(tmp_path / "t.db"))
    db.start_nowel_edition(
        guild_id=GUILD_ID,
        edition_year=2026,
        channel_id=100,
        close_at="2026-12-31T23:59:00+01:00",
        reveal_at="2027-01-01T10:00:00+01:00",
        created_by=1,
    )
    db.add_nowel_participant(GUILD_ID, 1, "user-1")
    db.add_nowel_participant(GUILD_ID, 2, "user-2")
    db.set_nowel_vote(GUILD_ID, 1, 2)

    db.start_nowel_edition(
        guild_id=GUILD_ID,
        edition_year=2027,
        channel_id=100,
        close_at="2027-12-31T23:59:00+01:00",
        reveal_at="2028-01-01T10:00:00+01:00",
        created_by=1,
    )

    event = db.get_nowel_event(GUILD_ID)
    assert event["edition_year"] == 2027
    assert event["closed_at"] is None
    assert db.count_nowel_participants(GUILD_ID) == 0
    assert db.count_nowel_votes(GUILD_ID) == 0


def test_ban_removes_registration_and_votes(tmp_path):
    db.reset_for_tests(str(tmp_path / "t.db"))
    db.start_nowel_edition(
        guild_id=GUILD_ID,
        edition_year=2026,
        channel_id=100,
        close_at="2026-12-31T23:59:00+01:00",
        reveal_at="2027-01-01T10:00:00+01:00",
        created_by=1,
    )
    for user_id in (1, 2, 3):
        db.add_nowel_participant(GUILD_ID, user_id, f"user-{user_id}")
    db.set_nowel_vote(GUILD_ID, 1, 3)
    db.set_nowel_vote(GUILD_ID, 3, 2)

    removed = db.ban_nowel_user(GUILD_ID, 3, banned_by=1, reason="Multi-comptes")

    assert removed == {"participant": 1, "own_vote": 1, "received_votes": 1}
    assert db.is_nowel_banned(GUILD_ID, 3) is True
    assert db.count_nowel_participants(GUILD_ID) == 2
    assert db.count_nowel_votes(GUILD_ID) == 0
    assert db.get_nowel_vote_counts(GUILD_ID) == {}
    assert db.get_nowel_vote(GUILD_ID, 1) is None

    assert db.unban_nowel_user(GUILD_ID, 3) is True
    assert db.is_nowel_banned(GUILD_ID, 3) is False
    assert db.unban_nowel_user(GUILD_ID, 3) is False
    assert [row["user_id"] for row in db.list_nowel_bans(GUILD_ID)] == []


def test_new_edition_clears_bans(tmp_path):
    db.reset_for_tests(str(tmp_path / "t.db"))
    db.start_nowel_edition(
        guild_id=GUILD_ID,
        edition_year=2026,
        channel_id=100,
        close_at="2026-12-31T23:59:00+01:00",
        reveal_at="2027-01-01T10:00:00+01:00",
        created_by=1,
    )
    db.ban_nowel_user(GUILD_ID, 3, banned_by=1, reason="Multi-comptes")

    db.start_nowel_edition(
        guild_id=GUILD_ID,
        edition_year=2027,
        channel_id=100,
        close_at="2027-12-31T23:59:00+01:00",
        reveal_at="2028-01-01T10:00:00+01:00",
        created_by=1,
    )

    assert db.is_nowel_banned(GUILD_ID, 3) is False


# -------------------------------------------------------------------- commandes


@pytest.mark.asyncio
async def test_summon_publishes_event_embed_with_button(tmp_path):
    db.reset_for_tests(str(tmp_path / "t.db"))
    channel = FakeChannel(100)
    bot = FakeBot(channel=channel)
    cog = NowelCog(bot)
    interaction = FakeInteraction(user=_user(1, "Chef", admin=True), guild=_guild(), channel=channel)

    await NowelCog.summon.callback(cog, interaction)

    assert len(channel.sent) == 1
    message = channel.sent[0]
    assert message.embed.image.url == NOWEL_IMAGE_URL
    assert message.view is not None
    event = db.get_nowel_event(GUILD_ID)
    assert event["message_id"] == message.id
    assert event["channel_id"] == 100
    assert event["edition_year"] == _when(event, "close_at").year
    assert _when(event, "close_at").hour == 23
    assert _when(event, "close_at").minute == 59
    assert _when(event, "reveal_at").hour == 10
    assert bot.added_views


@pytest.mark.asyncio
async def test_summon_requires_organizer(tmp_path):
    db.reset_for_tests(str(tmp_path / "t.db"))
    channel = FakeChannel(100)
    cog = NowelCog(FakeBot(channel=channel))
    interaction = FakeInteraction(user=_user(2, "Membre"), guild=_guild(), channel=channel)

    await NowelCog.summon.callback(cog, interaction)

    assert channel.sent == []
    assert interaction.response.messages[0][0] == "Permission refusée."


@pytest.mark.asyncio
async def test_summon_again_keeps_votes(tmp_path):
    db.reset_for_tests(str(tmp_path / "t.db"))
    channel = FakeChannel(100)
    cog = NowelCog(FakeBot(channel=channel))
    chef = FakeInteraction(user=_user(1, "Chef", admin=True), guild=_guild(), channel=channel)
    await NowelCog.summon.callback(cog, chef)
    db.add_nowel_participant(GUILD_ID, 2, "Alice")
    db.add_nowel_participant(GUILD_ID, 3, "Bob")
    db.set_nowel_vote(GUILD_ID, 2, 3)

    await NowelCog.summon.callback(cog, chef)

    assert db.count_nowel_participants(GUILD_ID) == 2
    assert db.count_nowel_votes(GUILD_ID) == 1
    assert db.get_nowel_event(GUILD_ID)["message_id"] == channel.sent[1].id


@pytest.mark.asyncio
async def test_register_button_and_vote_flow(tmp_path):
    db.reset_for_tests(str(tmp_path / "t.db"))
    channel = FakeChannel(100)
    bot = FakeBot(channel=channel)
    cog = NowelCog(bot)
    chef = FakeInteraction(user=_user(1, "Chef", admin=True), guild=_guild(), channel=channel)
    await NowelCog.summon.callback(cog, chef)

    alice = _user(2, "Alice")
    bob = _user(3, "Bob")
    outsider = _user(4, "Zoé")
    for user in (alice, bob):
        await cog.register(FakeInteraction(user=user, guild=_guild(), channel=channel))

    # double inscription = message dédié, pas de doublon
    duplicate = FakeInteraction(user=alice, guild=_guild(), channel=channel)
    await cog.register(duplicate)
    assert "déjà inscrit" in duplicate.response.messages[0][0]
    assert db.count_nowel_participants(GUILD_ID) == 2

    # vote pour soi-même refusé
    self_vote = FakeInteraction(user=alice, guild=_guild(), channel=channel)
    await NowelCog.vote.callback(cog, self_vote, alice)
    assert "toi-même" in self_vote.response.messages[0][0]

    # vote pour un non-inscrit refusé
    stranger_vote = FakeInteraction(user=alice, guild=_guild(), channel=channel)
    await NowelCog.vote.callback(cog, stranger_vote, outsider)
    assert "n'est pas inscrit" in stranger_vote.response.messages[0][0]

    # vote valide puis changement de vote : un seul vote compte
    first = FakeInteraction(user=alice, guild=_guild(), channel=channel)
    await NowelCog.vote.callback(cog, first, bob)
    assert "Vote enregistré" in first.response.messages[0][0]
    assert "secret" in first.response.messages[0][0]
    second = FakeInteraction(user=bob, guild=_guild(), channel=channel)
    await NowelCog.vote.callback(cog, second, alice)
    assert db.get_nowel_vote_counts(GUILD_ID) == {2: 1, 3: 1}

    # vote non inscrit refusé
    not_registered = FakeInteraction(user=outsider, guild=_guild(), channel=channel)
    await NowelCog.vote.callback(cog, not_registered, alice)
    assert "Inscris-toi" in not_registered.response.messages[0][0]


@pytest.mark.asyncio
async def test_stats_command_is_anonymous(tmp_path):
    db.reset_for_tests(str(tmp_path / "t.db"))
    channel = FakeChannel(100)
    cog = NowelCog(FakeBot(channel=channel))
    chef = FakeInteraction(user=_user(1, "Chef", admin=True), guild=_guild(), channel=channel)
    await NowelCog.summon.callback(cog, chef)
    db.add_nowel_participant(GUILD_ID, 2, "Alice")
    db.add_nowel_participant(GUILD_ID, 3, "Bob")
    db.set_nowel_vote(GUILD_ID, 2, 3)

    interaction = FakeInteraction(user=_user(2, "Alice"), guild=_guild(), channel=channel)
    await NowelCog.stats.callback(cog, interaction)

    embed = interaction.response.messages[0][1]["embed"]
    assert "**Inscrits :** 2" in embed.description
    assert "**Votes exprimés :** 1" in embed.description
    assert "Alice" not in embed.description
    assert "Bob" not in embed.description


@pytest.mark.asyncio
async def test_scheduler_refreshes_stats_closes_and_reveals(tmp_path):
    db.reset_for_tests(str(tmp_path / "t.db"))
    channel = FakeChannel(100)
    winner = _user(3, "Bob")
    winner.display_avatar = SimpleNamespace(url="https://cdn.example/bob.png")
    bot = FakeBot(channel=channel, users=[winner])
    cog = NowelCog(bot)
    chef = FakeInteraction(user=_user(1, "Chef", admin=True), guild=_guild(), channel=channel)
    await NowelCog.summon.callback(cog, chef)
    announcement = channel.sent[0]

    for user_id, name in ((2, "Alice"), (3, "Bob")):
        db.add_nowel_participant(GUILD_ID, user_id, name)
    db.set_nowel_vote(GUILD_ID, 2, 3)

    event = db.get_nowel_event(GUILD_ID)
    close_at = _when(event, "close_at")
    reveal_at = _when(event, "reveal_at")

    # 1) moins d'une heure après la dernière MAJ : pas d'édition
    soon = datetime.fromisoformat(event["stats_updated_at"]) + timedelta(minutes=10)
    await cog.run_due_actions(now=soon)
    assert announcement.edits == []

    # 2) une heure plus tard : l'embed est rafraîchi avec les stats anonymes
    await cog.run_due_actions(now=soon + timedelta(minutes=55))
    assert len(announcement.edits) == 1
    stats_value = announcement.edits[-1]["embed"].fields[0].value
    assert "**Inscrits :** 2" in stats_value
    assert "**Votes exprimés :** 1" in stats_value
    assert "En tête" in stats_value
    assert "Alice" not in stats_value

    # 3) clôture le 31/12 : bouton désactivé, votes refusés
    await cog.run_due_actions(now=close_at + timedelta(seconds=30))
    event = db.get_nowel_event(GUILD_ID)
    assert event["closed_at"] is not None
    assert announcement.edits[-1]["view"].children[0].disabled is True
    assert event["revealed_at"] is None
    late = FakeInteraction(user=_user(2, "Alice"), guild=_guild(), channel=channel)
    await NowelCog.vote.callback(cog, late, winner)
    assert "clos" in late.response.messages[0][0]
    late_register = FakeInteraction(user=_user(9, "Rémy"), guild=_guild(), channel=channel)
    await cog.register(late_register)
    assert "clos" in late_register.response.messages[0][0]

    # 4) 1er janvier : résultats révélés avec avatar du gagnant
    await cog.run_due_actions(now=reveal_at + timedelta(minutes=5))
    event = db.get_nowel_event(GUILD_ID)
    assert event["revealed_at"] is not None
    assert len(channel.sent) == 2
    results = channel.sent[1]
    assert results.id == event["results_message_id"]
    assert results.embed.image.url == "https://cdn.example/bob.png"
    assert "**Bob**" in results.embed.description
    assert "Alice" not in results.embed.description

    # 5) plus rien à faire ensuite
    edits_before = len(announcement.edits)
    await cog.run_due_actions(now=reveal_at + timedelta(days=1))
    assert len(announcement.edits) == edits_before
    assert len(channel.sent) == 2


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
    assert "Aucun vote" in results.embed.description
    assert db.get_nowel_event(GUILD_ID)["revealed_at"] is not None


@pytest.mark.asyncio
async def test_ban_command_blocks_registration_and_votes(tmp_path):
    db.reset_for_tests(str(tmp_path / "t.db"))
    channel = FakeChannel(100)
    cog = NowelCog(FakeBot(channel=channel))
    chef = _user(1, "Chef", admin=True)
    chef_interaction = FakeInteraction(user=chef, guild=_guild(), channel=channel)
    await NowelCog.summon.callback(cog, chef_interaction)

    alice = _user(2, "Alice")
    double = _user(3, "Sosie")
    for user in (alice, double):
        await cog.register(FakeInteraction(user=user, guild=_guild(), channel=channel))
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
    assert "inscription annulée" in message
    assert "son vote annulé" in message
    assert "1 vote(s) qui le visaient" in message
    assert db.is_nowel_banned(GUILD_ID, 3) is True
    assert db.count_nowel_participants(GUILD_ID) == 1
    assert db.count_nowel_votes(GUILD_ID) == 0

    # le compte exclu ne peut plus s'inscrire ni voter, et personne ne vote pour lui
    retry_register = FakeInteraction(user=double, guild=_guild(), channel=channel)
    await cog.register(retry_register)
    assert "exclu" in retry_register.response.messages[0][0]

    retry_vote = FakeInteraction(user=double, guild=_guild(), channel=channel)
    await NowelCog.vote.callback(cog, retry_vote, alice)
    assert "exclu" in retry_vote.response.messages[0][0]

    target_vote = FakeInteraction(user=alice, guild=_guild(), channel=channel)
    await NowelCog.vote.callback(cog, target_vote, double)
    assert "exclu" in target_vote.response.messages[0][0]

    # Alice peut revoter pour un compte valide
    other = _user(4, "Bob")
    await cog.register(FakeInteraction(user=other, guild=_guild(), channel=channel))
    valid = FakeInteraction(user=alice, guild=_guild(), channel=channel)
    await NowelCog.vote.callback(cog, valid, other)
    assert "Vote enregistré" in valid.response.messages[0][0]

    # unban : le compte peut se réinscrire
    unban = FakeInteraction(user=chef, guild=_guild(), channel=channel)
    await NowelCog.unban.callback(cog, unban, double)
    assert "peut à nouveau s'inscrire" in unban.response.messages[0][0]
    again = FakeInteraction(user=double, guild=_guild(), channel=channel)
    await cog.register(again)
    assert "Inscription enregistrée" in again.response.messages[0][0]


def test_register_view_keeps_persistent_custom_id():
    from cogs.nowel import NOWEL_REGISTER_CUSTOM_ID, NowelRegisterView

    view = NowelRegisterView(SimpleNamespace())
    assert view.is_persistent()
    assert view.children[0].custom_id == NOWEL_REGISTER_CUSTOM_ID
