"""Event de Nowel : la belette la plus sage de l'année.

- `/nowel summon` (organisateurs) publie l'embed de l'event dans le salon courant.
- N'importe quelle belette vote pour n'importe qui avec `/nowel vote @membre` :
  un seul vote, secret et définitif (pas d'inscription, pas de changement d'avis).
- L'embed affiche en permanence un graphique anonyme des plus gros scores ; il
  est rafraîchi toutes les 60 minutes (aucun pseudo, aucune mention).
- Les votes ferment le 31 décembre à 23h59 et le résultat est révélé le
  1er janvier suivant : classement nominatif, mentions et avatar du gagnant.
- `/nowel ban @membre` exclut un compte multiple de l'event et annule ses votes
  (`/nowel unban @membre` pour revenir en arrière).
"""
from __future__ import annotations

import asyncio
import logging
from datetime import date, datetime, time
from typing import Iterable, Mapping, Optional, Sequence

import discord
from discord import app_commands
from discord.ext import commands

import db
from config import PARIS
from utils.dates import format_dt_fr
from utils.perms import is_raid_organizer

logger = logging.getLogger("dofus-raid-bot.nowel")

# Papa Nowel : monstre DofusDB 872 (https://dofusdb.fr/fr/database/monster/872),
# dont l'illustration est servie par l'API sous l'identifiant graphique 487.
NOWEL_IMAGE_URL = "https://api.dofusdb.fr/img/monsters/487.png"
NOWEL_RED = 0xC0392B
NOWEL_GOLD = 0xF1C40F
NOWEL_GREEN = 0x2ECC71

# Clôture des votes : 31 décembre 23h59. Révélation : 1er janvier 10h00.
NOWEL_CLOSE_TIME = time(hour=23, minute=59)
NOWEL_REVEAL_TIME = time(hour=10, minute=0)

# Graphique anonyme rafraîchi toutes les 60 minutes.
NOWEL_STATS_INTERVAL_SECONDS = 3600
NOWEL_TICK_SECONDS = 60
NOWEL_CHART_MAX_BARS = 10
NOWEL_CHART_WIDTH = 14

MEDALS = ("🥇", "🥈", "🥉")


# ------------------------------------------------------------------ logique pure


def nowel_deadlines(now: datetime) -> tuple[int, datetime, datetime]:
    """Édition visée, clôture (31/12 23h59) et révélation (01/01 10h00) en heure de Paris."""
    edition_year = now.year
    close_at = datetime.combine(date(edition_year, 12, 31), NOWEL_CLOSE_TIME, tzinfo=PARIS)
    if close_at <= now:
        edition_year += 1
        close_at = datetime.combine(date(edition_year, 12, 31), NOWEL_CLOSE_TIME, tzinfo=PARIS)
    reveal_at = datetime.combine(date(edition_year + 1, 1, 1), NOWEL_REVEAL_TIME, tzinfo=PARIS)
    return edition_year, close_at, reveal_at


def _parse_when(value: str) -> datetime:
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=PARIS)
    return parsed


def _edition_year(event) -> int:
    return int(event["edition_year"])


def anonymous_bar_chart(vote_counts: Mapping[int, int]) -> str:
    """Graphique en barres des plus gros scores, strictement anonyme.

    Seuls des nombres de votes apparaissent : aucun pseudo, aucune mention, donc
    aucune identité devinable à partir des barres.
    """
    scores = sorted((count for count in vote_counts.values() if count > 0), reverse=True)
    if not scores:
        return "Aucun vote pour le moment."

    shown = scores[:NOWEL_CHART_MAX_BARS]
    top = shown[0]
    label_width = len(str(top))
    lines = []
    for score in shown:
        filled = max(1, round(score / top * NOWEL_CHART_WIDTH))
        lines.append(f"{score:>{label_width}} vote(s) |{'█' * filled}")
    hidden = len(scores) - len(shown)
    if hidden:
        lines.append(f"+ {hidden} autre(s) belette(s) avec des votes")
    return "```\n" + "\n".join(lines) + "\n```"


def anonymous_stats_lines(vote_count: int, vote_counts: Mapping[int, int]) -> list[str]:
    """Compteurs anonymes (aucun pseudo, aucune mention)."""
    lines = [
        f"**Votes exprimés :** {vote_count}",
        f"**Belettes avec au moins un vote :** {len(vote_counts)}",
    ]
    if not vote_counts:
        lines.append("_Aucun vote pour le moment._")
    return lines


def nowel_event_embed(
    event,
    *,
    vote_counts: Optional[Mapping[int, int]] = None,
    vote_count: int = 0,
) -> discord.Embed:
    """Embed public de l'event : règles + graphique anonyme permanent."""
    close_at = _parse_when(event["close_at"])
    reveal_at = _parse_when(event["reveal_at"])
    year = _edition_year(event)
    closed = event["closed_at"] is not None
    counts = vote_counts or {}

    embed = discord.Embed(
        title="🎅 Le Papa Nowel veut savoir quelle belette a été la plus sage cette année !",
        description=(
            "Bonjour les belettes 🎅\n\n"
            f"Le **Papa Nowel** veut déterminer quelle belette a été la plus sage "
            f"de **{year}**.\n\n"
            "**Comment voter ?**\n"
            "• `/nowel vote @pseudo` : vote pour **n'importe quelle belette** du serveur.\n"
            "• *Vote définitif*\n\n"
            f"🕛 **Clôture des votes :** {format_dt_fr(close_at)}\n"
            f"🎁 **Résultats :** le {format_dt_fr(reveal_at)}"
        ),
        color=NOWEL_GREEN if closed else NOWEL_RED,
    )
    embed.add_field(
        name="📊 Les votes en direct",
        value=f"{anonymous_bar_chart(counts)}\n**Votes exprimés :** {vote_count}",
        inline=False,
    )
    embed.set_image(url=NOWEL_IMAGE_URL)
    footer = (
        f"Votes clos le {format_dt_fr(close_at)} • Résultats le {format_dt_fr(reveal_at)}"
        if closed
        else f"Clôture des votes le {format_dt_fr(close_at)}"
    )
    embed.set_footer(text=footer)
    return embed


def ranking_lines(ranking: Sequence[tuple[int, int, str]]) -> list[str]:
    """Lignes de classement nominatif avec médailles par score distinct."""
    distinct_scores: list[int] = []
    for _, votes, _ in ranking:
        if votes and votes not in distinct_scores:
            distinct_scores.append(votes)
    medals = {
        score: (MEDALS[index] if index < len(MEDALS) else "🎄")
        for index, score in enumerate(distinct_scores)
    }
    return [
        f"{medals[votes]} **{name}** (<@{user_id}>) : {votes} vote(s)"
        for user_id, votes, name in ranking
        if votes > 0
    ]


def nowel_results_embed(
    event,
    ranking: Sequence[tuple[int, int, str]],
    *,
    avatar_url: Optional[str] = None,
) -> discord.Embed:
    """Embed de résultats : classement nominatif + avatar du gagnant.

    `ranking` : suite de (user_id, votes, nom affiché), triée par votes décroissants.
    """
    year = _edition_year(event)
    close_at = _parse_when(event["close_at"])
    top_votes = ranking[0][1] if ranking else 0
    winners = [row for row in ranking if top_votes > 0 and row[1] == top_votes]

    embed = discord.Embed(
        title=f"🎁 Papa Nowel a rendu son verdict : les plus sages de {year}",
        color=NOWEL_GOLD,
    )
    if not winners:
        embed.description = (
            "Aucune belette n'a reçu de vote cette année… Papa Nowel repart avec son "
            "traîneau vide. 🎄 Rendez-vous l'année prochaine les belettes !"
        )
        embed.set_image(url=NOWEL_IMAGE_URL)
        embed.set_footer(text=f"Votes clos le {format_dt_fr(close_at)} • Joyeux Nowel !")
        return embed

    if len(winners) == 1:
        user_id, _, name = winners[0]
        headline = (
            f"**{name}** (<@{user_id}>) est la belette la plus sage de **{year}** "
            f"avec **{top_votes}** vote(s) ! 🎅"
        )
    else:
        names = ", ".join(f"**{name}** (<@{user_id}>)" for user_id, _, name in winners)
        headline = (
            f"Ex-aequo avec **{top_votes}** vote(s) : {names}.\n"
            f"Papa Nowel n'a pas su départager les plus sages de **{year}** ! 🎅"
        )

    lines = ranking_lines(ranking)

    embed.description = headline if not lines else headline + "\n\n" + "\n".join(lines)
    embed.add_field(
        name="Participation",
        value=f"{sum(row[1] for row in ranking)} vote(s) exprimé(s) • "
        f"{len([row for row in ranking if row[1] > 0])} belette(s) citée(s)",
        inline=False,
    )
    embed.set_image(url=avatar_url or NOWEL_IMAGE_URL)
    embed.set_thumbnail(url=NOWEL_IMAGE_URL)
    embed.set_footer(text=f"Votes clos le {format_dt_fr(close_at)} • Joyeux Nowel les belettes !")
    return embed


# ------------------------------------------------------------------------ vues


class _RevealNamesButton(discord.ui.Button):
    """Bouton réservé aux organisateurs : affiche le classement nominatif."""

    def __init__(self, cog: "NowelCog"):
        super().__init__(
            label="Désanonymiser",
            emoji="🔍",
            style=discord.ButtonStyle.secondary,
        )
        self.cog = cog

    async def callback(self, interaction: discord.Interaction) -> None:
        await self.cog.show_named_stats(interaction)


class StatsView(discord.ui.View):
    def __init__(self, cog: "NowelCog"):
        super().__init__(timeout=600)
        self.add_item(_RevealNamesButton(cog))


class _ResetStepButton(discord.ui.Button):
    def __init__(self, cog: "NowelCog", *, step: int):
        label = "⚠️ Confirmer (1/2)" if step == 1 else "🚨 Confirmer définitivement (2/2)"
        super().__init__(
            label=label,
            style=discord.ButtonStyle.danger if step == 2 else discord.ButtonStyle.primary,
        )
        self.cog = cog
        self.step = step

    async def callback(self, interaction: discord.Interaction) -> None:
        if self.step == 1:
            await self.cog.confirm_reset_step_one(interaction)
        else:
            await self.cog.apply_reset(interaction)


class _AbortResetButton(discord.ui.Button):
    def __init__(self, cog: "NowelCog"):
        super().__init__(label="❌ Annuler", style=discord.ButtonStyle.secondary)
        self.cog = cog

    async def callback(self, interaction: discord.Interaction) -> None:
        await self.cog.abort_reset(interaction)


class ResetConfirmView(discord.ui.View):
    """Première confirmation du /nowel reset."""

    def __init__(self, cog: "NowelCog"):
        super().__init__(timeout=180)
        self.add_item(_ResetStepButton(cog, step=1))
        self.add_item(_AbortResetButton(cog))


class ResetFinalConfirmView(discord.ui.View):
    """Seconde confirmation du /nowel reset."""

    def __init__(self, cog: "NowelCog"):
        super().__init__(timeout=180)
        self.add_item(_ResetStepButton(cog, step=2))
        self.add_item(_AbortResetButton(cog))


# -------------------------------------------------------------------------- cog


class NowelCog(commands.Cog):
    nowel = app_commands.Group(
        name="nowel",
        description="Event de Nowel : la belette la plus sage de l'année",
    )

    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self._task: Optional[asyncio.Task] = None

    async def cog_load(self) -> None:
        self._task = asyncio.create_task(self._scheduler())
        logger.info("NowelCog prêt")

    async def cog_unload(self) -> None:
        if self._task is not None:
            self._task.cancel()
            self._task = None

    # ------------------------------------------------------------- utilitaires

    async def _get_channel(self, channel_id: Optional[int]):
        if not channel_id:
            return None
        channel = self.bot.get_channel(channel_id)
        if channel is not None:
            return channel
        try:
            return await self.bot.fetch_channel(channel_id)
        except discord.DiscordException as exc:
            logger.warning("Salon nowel introuvable (%s): %s", channel_id, exc)
            return None

    async def _avatar_url(self, user_id: int) -> Optional[str]:
        user = None
        getter = getattr(self.bot, "get_user", None)
        if callable(getter):
            user = getter(user_id)
        if user is None:
            try:
                user = await self.bot.fetch_user(user_id)
            except Exception as exc:  # réseau / membre supprimé
                logger.warning("Avatar nowel introuvable pour %s: %s", user_id, exc)
                return None
        avatar = getattr(user, "display_avatar", None)
        return getattr(avatar, "url", None)

    async def _resolve_names(self, guild, user_ids: Iterable[int]) -> dict[int, str]:
        names: dict[int, str] = {}
        for user_id in user_ids:
            name = None
            if guild is not None:
                getter = getattr(guild, "get_member", None)
                if callable(getter):
                    member = getter(user_id)
                    if member is not None:
                        name = getattr(member, "display_name", None)
            if not name:
                getter = getattr(self.bot, "get_user", None)
                user = getter(user_id) if callable(getter) else None
                if user is not None:
                    name = getattr(user, "display_name", None) or getattr(user, "name", None)
            names[user_id] = name or f"Membre {user_id}"
        return names

    # ------------------------------------------------------------ /nowel summon

    @nowel.command(name="summon", description="Publie l'embed de l'event de Nowel dans ce salon")
    async def summon(self, interaction: discord.Interaction) -> None:
        if interaction.guild is None:
            await interaction.response.send_message("À utiliser dans un serveur.", ephemeral=True)
            return
        if not is_raid_organizer(interaction):
            await interaction.response.send_message("Permission refusée.", ephemeral=True)
            return
        channel = interaction.channel
        if channel is None or not hasattr(channel, "send"):
            await interaction.response.send_message(
                "Impossible de publier l'event dans ce salon.", ephemeral=True
            )
            return

        guild_id = interaction.guild.id
        now = datetime.now(PARIS)
        edition_year, close_at, reveal_at = nowel_deadlines(now)
        existing = db.get_nowel_event(guild_id)
        resuming = (
            existing is not None
            and existing["revealed_at"] is None
            and int(existing["edition_year"]) == edition_year
        )

        await interaction.response.defer(ephemeral=True, thinking=True)
        if not resuming:
            db.start_nowel_edition(
                guild_id=guild_id,
                edition_year=edition_year,
                channel_id=channel.id,
                close_at=close_at.isoformat(),
                reveal_at=reveal_at.isoformat(),
                created_by=interaction.user.id,
            )
        event = db.get_nowel_event(guild_id)

        message = await channel.send(
            embed=nowel_event_embed(
                event,
                vote_counts=db.get_nowel_vote_counts(guild_id),
                vote_count=db.count_nowel_votes(guild_id),
            )
        )
        db.set_nowel_message(guild_id, channel.id, message.id)
        db.touch_nowel_stats(guild_id, now.isoformat())

        if resuming:
            content = (
                "🎅 Event de Nowel déjà en cours : l'embed a été reposté ici et les "
                "votes déjà enregistrés sont conservés."
            )
        else:
            content = (
                f"🎅 Event de Nowel **{edition_year}** lancé dans {channel.mention}.\n"
                f"Clôture des votes : {format_dt_fr(close_at)} • Résultats : {format_dt_fr(reveal_at)}"
            )
        await interaction.followup.send(content, ephemeral=True)

    # -------------------------------------------------------------- /nowel vote

    @nowel.command(name="vote", description="Vote pour la belette la plus sage de l'année")
    @app_commands.describe(membre="La belette pour qui tu votes (un seul vote, définitif)")
    async def vote(self, interaction: discord.Interaction, membre: discord.Member) -> None:
        if interaction.guild is None:
            await interaction.response.send_message("À utiliser dans un serveur.", ephemeral=True)
            return

        guild_id = interaction.guild.id
        now = datetime.now(PARIS)
        event = db.get_nowel_event(guild_id)
        if event is None or event["revealed_at"] is not None:
            await interaction.response.send_message(
                "Aucun event de Nowel en cours. Un organisateur peut le lancer avec `/nowel summon`.",
                ephemeral=True,
            )
            return

        close_at = _parse_when(event["close_at"])
        reveal_at = _parse_when(event["reveal_at"])
        if event["closed_at"] is not None or now >= close_at:
            await interaction.response.send_message(
                f"Les votes sont clos depuis le {format_dt_fr(close_at)}.\n"
                f"Résultats le {format_dt_fr(reveal_at)} 🎁",
                ephemeral=True,
            )
            return

        if db.is_nowel_banned(guild_id, interaction.user.id):
            await interaction.response.send_message(
                "Ton compte est exclu de l'event de Nowel (un seul compte par personne).",
                ephemeral=True,
            )
            return
        if membre.id == interaction.user.id:
            await interaction.response.send_message(
                "Papa Nowel refuse que tu votes pour toi-même 🎅", ephemeral=True
            )
            return
        if getattr(membre, "bot", False):
            await interaction.response.send_message(
                "Impossible de voter pour un bot 🤖", ephemeral=True
            )
            return
        if db.is_nowel_banned(guild_id, membre.id):
            await interaction.response.send_message(
                f"**{membre.display_name}** est exclu(e) de l'event de Nowel.", ephemeral=True
            )
            return
        if db.get_nowel_vote(guild_id, interaction.user.id) is not None:
            await interaction.response.send_message(
                "Ton vote est déjà enregistré et il est **définitif** : impossible de changer "
                "d'avis 🎅",
                ephemeral=True,
            )
            return

        if not db.cast_nowel_vote(guild_id, interaction.user.id, membre.id):
            await interaction.response.send_message(
                "Ton vote est déjà enregistré et il est **définitif** 🎅", ephemeral=True
            )
            return

        await interaction.response.send_message(
            f"✅ Ton vote pour **{membre.display_name}** est enregistré, il est définitif.\n"
            f"Papa Nowel en prend bonne note 🎅. Résultats le {format_dt_fr(reveal_at)}.",
            ephemeral=True,
        )

    # ------------------------------------------------------------- /nowel stats

    @nowel.command(name="stats", description="Graphique anonyme des votes (organisateurs)")
    async def stats(self, interaction: discord.Interaction) -> None:
        if interaction.guild is None:
            await interaction.response.send_message("À utiliser dans un serveur.", ephemeral=True)
            return
        if not is_raid_organizer(interaction):
            await interaction.response.send_message("Permission refusée.", ephemeral=True)
            return
        guild_id = interaction.guild.id
        event = db.get_nowel_event(guild_id)
        if event is None:
            await interaction.response.send_message(
                "Aucun event de Nowel en cours. Un organisateur peut le lancer avec `/nowel summon`.",
                ephemeral=True,
            )
            return
        counts = db.get_nowel_vote_counts(guild_id)
        embed = discord.Embed(
            title=f"📊 Nowel {_edition_year(event)} : les votes",
            description="\n".join(
                anonymous_stats_lines(db.count_nowel_votes(guild_id), counts)
                + ["", anonymous_bar_chart(counts)]
            ),
            color=NOWEL_RED,
        )
        await interaction.response.send_message(
            embed=embed, view=StatsView(self), ephemeral=True
        )

    async def show_named_stats(self, interaction: discord.Interaction) -> None:
        """Bouton « Désanonymiser » : classement nominatif, réservé aux organisateurs."""
        if interaction.guild is None or not is_raid_organizer(interaction):
            await interaction.response.send_message("Permission refusée.", ephemeral=True)
            return
        guild_id = interaction.guild.id
        event = db.get_nowel_event(guild_id)
        if event is None:
            await interaction.response.send_message(
                "Aucun event de Nowel en cours.", ephemeral=True
            )
            return

        counts = db.get_nowel_vote_counts(guild_id)
        names = await self._resolve_names(interaction.guild, counts.keys())
        ranking = sorted(
            (
                (user_id, count, names.get(user_id, f"Membre {user_id}"))
                for user_id, count in counts.items()
            ),
            key=lambda item: (-item[1], item[2].casefold()),
        )
        lines = ranking_lines(ranking)
        embed = discord.Embed(
            title=f"🔍 Nowel {_edition_year(event)} : votes nominatifs",
            description="\n".join(lines) if lines else "Aucun vote pour le moment.",
            color=NOWEL_GOLD,
        )
        embed.set_footer(text=f"{db.count_nowel_votes(guild_id)} vote(s) exprimé(s) • réservé aux organisateurs")
        await interaction.response.send_message(embed=embed, ephemeral=True)

    # ------------------------------------------------------------- /nowel reset

    @nowel.command(
        name="reset",
        description="Remet l'event de Nowel à zéro (double confirmation, organisateurs)",
    )
    async def reset(self, interaction: discord.Interaction) -> None:
        if interaction.guild is None:
            await interaction.response.send_message("À utiliser dans un serveur.", ephemeral=True)
            return
        if not is_raid_organizer(interaction):
            await interaction.response.send_message("Permission refusée.", ephemeral=True)
            return

        guild_id = interaction.guild.id
        event = db.get_nowel_event(guild_id)
        if event is None:
            await interaction.response.send_message(
                "Aucun event de Nowel en cours.", ephemeral=True
            )
            return

        now = datetime.now(PARIS)
        edition_year, close_at, reveal_at = nowel_deadlines(now)
        embed = discord.Embed(
            title="⚠️ Reset de l'event de Nowel (confirmation 1/2)",
            description=(
                f"Cette action supprime **{db.count_nowel_votes(guild_id)} vote(s)** et "
                f"**{len(db.list_nowel_bans(guild_id))} exclusion(s)**, remet les votes à zéro "
                f"et repart sur de nouvelles dates :\n"
                f"• Clôture : {format_dt_fr(close_at)}\n"
                f"• Résultats : {format_dt_fr(reveal_at)}\n\n"
                "L'embed déjà publié est conservé et sera rafraîchi."
            ),
            color=NOWEL_GOLD,
        )
        await interaction.response.send_message(
            embed=embed, view=ResetConfirmView(self), ephemeral=True
        )

    async def confirm_reset_step_one(self, interaction: discord.Interaction) -> None:
        """Premier clic : on redemande une seconde confirmation."""
        if interaction.guild is None or not is_raid_organizer(interaction):
            await interaction.response.send_message("Permission refusée.", ephemeral=True)
            return
        guild_id = interaction.guild.id
        if db.get_nowel_event(guild_id) is None:
            await interaction.response.edit_message(
                content="Aucun event de Nowel en cours.", embed=None, view=None
            )
            return
        await interaction.response.edit_message(
            content=(
                "🚨 **Dernière confirmation (2/2)** : les votes et exclusions de l'event de Nowel "
                "vont être supprimés définitivement. Confirme pour valider."
            ),
            embed=None,
            view=ResetFinalConfirmView(self),
        )

    async def abort_reset(self, interaction: discord.Interaction) -> None:
        if interaction.guild is None or not is_raid_organizer(interaction):
            await interaction.response.send_message("Permission refusée.", ephemeral=True)
            return
        await interaction.response.edit_message(
            content="Reset annulé, l'event de Nowel est inchangé.", embed=None, view=None
        )

    async def apply_reset(self, interaction: discord.Interaction) -> None:
        """Second clic : remise à zéro effective + rafraîchissement de l'embed."""
        if interaction.guild is None or not is_raid_organizer(interaction):
            await interaction.response.send_message("Permission refusée.", ephemeral=True)
            return
        guild_id = interaction.guild.id
        event = db.get_nowel_event(guild_id)
        if event is None:
            await interaction.response.edit_message(
                content="Aucun event de Nowel en cours.", embed=None, view=None
            )
            return

        now = datetime.now(PARIS)
        edition_year, close_at, reveal_at = nowel_deadlines(now)
        removed = db.reset_nowel_edition(
            guild_id=guild_id,
            edition_year=edition_year,
            close_at=close_at.isoformat(),
            reveal_at=reveal_at.isoformat(),
        )
        fresh = db.get_nowel_event(guild_id)
        await self._process_event(fresh, now, force=True)
        logger.info(
            "Nowel %s : reset par %s (%d vote(s), %d exclusion(s))",
            guild_id,
            interaction.user.id,
            removed["votes"],
            removed["bans"],
        )
        await interaction.response.edit_message(
            content=(
                f"✅ Event de Nowel **{edition_year}** réinitialisé : "
                f"{removed['votes']} vote(s) et {removed['bans']} exclusion(s) supprimés.\n"
                f"Nouvelles dates : clôture {format_dt_fr(close_at)}, résultats {format_dt_fr(reveal_at)}."
            ),
            embed=None,
            view=None,
        )

    # ------------------------------------------------------------ /nowel refresh

    @nowel.command(
        name="refresh",
        description="Rafraîchit tout de suite l'embed de l'event (organisateurs)",
    )
    async def refresh(self, interaction: discord.Interaction) -> None:
        if interaction.guild is None:
            await interaction.response.send_message("À utiliser dans un serveur.", ephemeral=True)
            return
        if not is_raid_organizer(interaction):
            await interaction.response.send_message("Permission refusée.", ephemeral=True)
            return

        guild_id = interaction.guild.id
        event = db.get_nowel_event(guild_id)
        if event is None or event["revealed_at"] is not None:
            await interaction.response.send_message(
                "Aucun event de Nowel en cours.", ephemeral=True
            )
            return

        await interaction.response.defer(ephemeral=True, thinking=True)
        before_stats = event["stats_updated_at"]
        await self._process_event(event, datetime.now(PARIS), force=True)
        updated = db.get_nowel_event(guild_id)

        if updated["revealed_at"] is not None:
            content = "🎁 Résultats de Nowel publiés dans le salon de l'event."
        elif updated["stats_updated_at"] == before_stats:
            content = (
                "⚠️ Impossible de rafraîchir l'embed (message supprimé ou salon introuvable) : "
                "relance `/nowel summon` dans le salon de l'event."
            )
        elif updated["closed_at"] is not None and event["closed_at"] is None:
            content = "🕛 Votes clôturés et embed rafraîchi."
        else:
            content = "♻️ Embed de l'event rafraîchi."
        await interaction.followup.send(content, ephemeral=True)

    # ------------------------------------------------------------- /nowel ban

    @nowel.command(name="ban", description="Exclut un compte de l'event (multi-comptes)")
    @app_commands.describe(
        membre="Compte à exclure de l'event de Nowel",
        raison="Raison conservée pour les organisateurs (optionnel)",
    )
    async def ban(
        self,
        interaction: discord.Interaction,
        membre: discord.Member,
        raison: Optional[str] = None,
    ) -> None:
        if interaction.guild is None:
            await interaction.response.send_message("À utiliser dans un serveur.", ephemeral=True)
            return
        if not is_raid_organizer(interaction):
            await interaction.response.send_message("Permission refusée.", ephemeral=True)
            return

        guild_id = interaction.guild.id
        event = db.get_nowel_event(guild_id)
        if event is None or event["revealed_at"] is not None:
            await interaction.response.send_message(
                "Aucun event de Nowel en cours.", ephemeral=True
            )
            return

        clean_reason = (raison or "").strip() or "Multi-comptes"
        removed = db.ban_nowel_user(
            guild_id,
            membre.id,
            banned_by=interaction.user.id,
            reason=clean_reason,
        )
        details = []
        if removed["own_vote"]:
            details.append("son vote annulé")
        if removed["received_votes"]:
            details.append(
                f"{removed['received_votes']} vote(s) qui le visaient annulé(s) "
                "(leurs auteurs peuvent voter à nouveau)"
            )
        suffix = f"\n{', '.join(details)}." if details else "\nAucun vote à annuler."
        await interaction.response.send_message(
            f"🚫 **{membre.display_name}** est exclu(e) de l'event de Nowel "
            f"(un seul compte par personne).{suffix}",
            ephemeral=True,
        )

    @nowel.command(name="unban", description="Réintègre un compte exclu de l'event")
    @app_commands.describe(membre="Compte à réintégrer")
    async def unban(self, interaction: discord.Interaction, membre: discord.Member) -> None:
        if interaction.guild is None:
            await interaction.response.send_message("À utiliser dans un serveur.", ephemeral=True)
            return
        if not is_raid_organizer(interaction):
            await interaction.response.send_message("Permission refusée.", ephemeral=True)
            return

        guild_id = interaction.guild.id
        if db.unban_nowel_user(guild_id, membre.id):
            await interaction.response.send_message(
                f"✅ **{membre.display_name}** peut à nouveau voter à l'event de Nowel.",
                ephemeral=True,
            )
            return
        await interaction.response.send_message(
            f"**{membre.display_name}** n'est pas exclu(e) de l'event de Nowel.", ephemeral=True
        )

    # ------------------------------------------------------------- planificateur

    async def _scheduler(self) -> None:
        try:
            await self.bot.wait_until_ready()
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # pragma: no cover - dépend de discord.py
            logger.warning("Nowel scheduler: attente du bot interrompue: %s", exc)
        # Premier passage forcé : l'embed publié est remis au propre au démarrage.
        force = True
        while True:
            try:
                await self.run_due_actions(force=force)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.exception("Scheduler nowel: %s", exc)
            force = False
            await asyncio.sleep(NOWEL_TICK_SECONDS)

    async def run_due_actions(
        self, now: Optional[datetime] = None, *, force: bool = False
    ) -> None:
        """Clôture, rafraîchit le graphique anonyme et révèle les résultats dus."""
        now = now or datetime.now(PARIS)
        for event in db.list_pending_nowel_events():
            await self._process_event(event, now, force=force)

    async def _process_event(self, event, now: datetime, *, force: bool = False) -> None:
        guild_id = event["guild_id"]
        close_at = _parse_when(event["close_at"])
        reveal_at = _parse_when(event["reveal_at"])

        if event["closed_at"] is None and now >= close_at:
            db.mark_nowel_closed(guild_id, now.isoformat())
            logger.info("Nowel %s : votes clôturés", guild_id)
            event = db.get_nowel_event(guild_id)
            await self._refresh_event_message(event, now)

        if event["closed_at"] is not None and now >= reveal_at:
            await self._publish_results(event, now)
            return

        if force or self._stats_due(event, now):
            await self._refresh_event_message(event, now)

    @staticmethod
    def _stats_due(event, now: datetime) -> bool:
        last = event["stats_updated_at"]
        if not last:
            return True
        return (now - _parse_when(last)).total_seconds() >= NOWEL_STATS_INTERVAL_SECONDS

    async def _refresh_event_message(self, event, now: datetime) -> None:
        guild_id = event["guild_id"]
        message_id = event["message_id"]
        if not message_id:
            return
        channel = await self._get_channel(event["channel_id"])
        if channel is None:
            return
        try:
            message = await channel.fetch_message(message_id)
        except Exception as exc:
            logger.warning("Message nowel introuvable (%s): %s", message_id, exc)
            return

        embed = nowel_event_embed(
            event,
            vote_counts=db.get_nowel_vote_counts(guild_id),
            vote_count=db.count_nowel_votes(guild_id),
        )
        try:
            await message.edit(embed=embed, view=None)
        except Exception as exc:
            logger.warning("Édition du message nowel %s impossible: %s", message_id, exc)
            return
        db.touch_nowel_stats(guild_id, now.isoformat())

    async def _publish_results(self, event, now: datetime) -> None:
        guild_id = event["guild_id"]
        vote_counts = db.get_nowel_vote_counts(guild_id)

        guild = None
        getter = getattr(self.bot, "get_guild", None)
        if callable(getter):
            guild = getter(guild_id)
        names = await self._resolve_names(guild, vote_counts.keys())

        ranking = sorted(
            (
                (user_id, count, names.get(user_id, f"Membre {user_id}"))
                for user_id, count in vote_counts.items()
            ),
            key=lambda item: (-item[1], item[2].casefold()),
        )
        avatar_url = await self._avatar_url(ranking[0][0]) if ranking else None

        channel = await self._get_channel(event["channel_id"])
        if channel is None:
            logger.warning("Salon nowel %s introuvable : résultats non publiés", event["channel_id"])
            return

        embed = nowel_results_embed(event, ranking, avatar_url=avatar_url)
        message = await channel.send(embed=embed)
        db.mark_nowel_revealed(guild_id, now.isoformat(), message.id)
        logger.info("Nowel %s : résultats révélés (%d belette(s) citée(s))", guild_id, len(ranking))


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(NowelCog(bot))
