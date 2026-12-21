"""Event de Nowel : le guildeux le plus sage de l'année.

- `/nowel summon` publie l'embed de l'event dans le salon courant (organisateurs).
- Les membres s'inscrivent avec le bouton de l'embed, puis votent pour une seule
  personne avec `/nowel vote @membre` (vote secret, modifiable jusqu'à la clôture).
- Les statistiques affichées sont anonymisées (aucun pseudo) et rafraîchies
  toutes les 60 minutes.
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

# Papa Nowel (monstre DofusDB 872) utilisé comme visuel de l'event.
NOWEL_IMAGE_URL = "https://api.dofusdb.fr/img/monsters/872.png"
NOWEL_RED = 0xC0392B
NOWEL_GOLD = 0xF1C40F
NOWEL_GREEN = 0x2ECC71

# Clôture des votes : 31 décembre 23h59. Révélation : 1er janvier 10h00.
NOWEL_CLOSE_TIME = time(hour=23, minute=59)
NOWEL_REVEAL_TIME = time(hour=10, minute=0)

# Stats anonymisées rafraîchies toutes les 60 minutes.
NOWEL_STATS_INTERVAL_SECONDS = 3600
NOWEL_TICK_SECONDS = 60

NOWEL_REGISTER_CUSTOM_ID = "bebraid:nowel:register"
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


def anonymous_stats_lines(
    participant_ids: Iterable[int],
    vote_counts: Mapping[int, int],
    vote_count: int,
) -> list[str]:
    """Lignes de statistiques strictement anonymes (aucun pseudo, aucune mention)."""
    participants = list(participant_ids)
    lines = [
        f"**Inscrits :** {len(participants)}",
        f"**Votes exprimés :** {vote_count}",
    ]
    if not participants or vote_count == 0:
        lines.append("_Aucun vote pour le moment._")
        return lines

    scores = [vote_counts.get(user_id, 0) for user_id in participants]
    top = max(scores)
    if top > 0:
        leaders = sum(1 for score in scores if score == top)
        lines.append(f"**En tête :** {top} vote(s) — {leaders} personne(s)")

    distribution: dict[int, int] = {}
    for score in scores:
        distribution[score] = distribution.get(score, 0) + 1
    details = " • ".join(
        f"{people} personne(s) à {score} vote(s)"
        for score, people in sorted(distribution.items(), reverse=True)
    )
    lines.append(f"**Répartition :** {details}")
    return lines


def nowel_event_embed(
    event,
    *,
    participant_ids: Sequence[int] = (),
    vote_counts: Optional[Mapping[int, int]] = None,
    vote_count: int = 0,
    last_stats_at: Optional[datetime] = None,
) -> discord.Embed:
    """Embed public de l'event (annonce + statistiques anonymes)."""
    close_at = _parse_when(event["close_at"])
    reveal_at = _parse_when(event["reveal_at"])
    year = _edition_year(event)
    closed = event["closed_at"] is not None
    counts = vote_counts or {}

    embed = discord.Embed(
        title="🎅 Papa Nowel veut savoir qui a été le plus sage cette année !",
        description=(
            f"Cette année encore, **Papa Nowel** veut déterminer quel guildeux a été "
            f"le plus sage de **{year}**.\n\n"
            "**Comment participer ?**\n"
            "1️⃣ Inscris-toi avec le bouton **🎅 Se présenter** ci-dessous.\n"
            "2️⃣ Une fois inscrit, vote pour **une seule personne** avec `/nowel vote @pseudo`.\n"
            "3️⃣ Ton vote reste secret et tu peux changer d'avis jusqu'à la clôture.\n"
            "4️⃣ Un seul compte par personne : les comptes multiples sont exclus de l'event.\n\n"
            f"🕛 **Clôture des votes :** {format_dt_fr(close_at)}\n"
            f"🎁 **Résultats :** le {format_dt_fr(reveal_at)}, avec le grand gagnant et sa pp !"
        ),
        color=NOWEL_GREEN if closed else NOWEL_RED,
    )
    embed.add_field(
        name="📊 Statistiques anonymes",
        value="\n".join(
            anonymous_stats_lines(participant_ids, counts, vote_count)
        ),
        inline=False,
    )
    embed.set_image(url=NOWEL_IMAGE_URL)
    if closed:
        footer = f"Votes clos le {format_dt_fr(close_at)} • Résultats le {format_dt_fr(reveal_at)}"
    else:
        updated = f" • MAJ {last_stats_at:%d/%m %Hh%M}" if last_stats_at else ""
        footer = f"Mise à jour anonyme toutes les 60 min{updated}"
    embed.set_footer(text=footer)
    return embed


def nowel_results_embed(
    event,
    ranking: Sequence[tuple[int, int, str]],
    *,
    participant_count: int,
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
        title=f"🎁 Papa Nowel a rendu son verdict — les plus sages de {year}",
        color=NOWEL_GOLD,
    )
    if not winners:
        embed.description = (
            "Aucun vote n'a été exprimé cette année… Papa Nowel repart avec son traîneau vide. "
            "🎄 Rendez-vous l'année prochaine !"
        )
        embed.set_image(url=NOWEL_IMAGE_URL)
        embed.set_footer(text=f"Clôture du {format_dt_fr(close_at)} • {participant_count} inscrit(s)")
        return embed

    if len(winners) == 1:
        user_id, _, name = winners[0]
        headline = (
            f"**{name}** (<@{user_id}>) est le guildeux le plus sage de **{year}** "
            f"avec **{top_votes}** vote(s) ! 🎅"
        )
    else:
        names = ", ".join(f"**{name}** (<@{user_id}>)" for user_id, _, name in winners)
        headline = (
            f"Ex-aequo avec **{top_votes}** vote(s) : {names}.\n"
            f"Papa Nowel n'a pas su départager les plus sages de **{year}** ! 🎅"
        )

    distinct_scores: list[int] = []
    for _, votes, _ in ranking:
        if votes and votes not in distinct_scores:
            distinct_scores.append(votes)
    medals = {
        score: (MEDALS[index] if index < len(MEDALS) else "🎄")
        for index, score in enumerate(distinct_scores)
    }

    lines = []
    for user_id, votes, name in ranking:
        if votes == 0:
            continue
        lines.append(f"{medals[votes]} **{name}** (<@{user_id}>) — {votes} vote(s)")

    embed.description = headline if not lines else headline + "\n\n" + "\n".join(lines)
    embed.add_field(
        name="Participation",
        value=f"{participant_count} inscrit(s) • {sum(row[1] for row in ranking)} vote(s) exprimé(s)",
        inline=False,
    )
    embed.set_image(url=avatar_url or NOWEL_IMAGE_URL)
    embed.set_thumbnail(url=NOWEL_IMAGE_URL)
    embed.set_footer(text=f"Votes clos le {format_dt_fr(close_at)} • Joyeux Nowel !")
    return embed


# ------------------------------------------------------------------------ views


class _NowelRegisterButton(discord.ui.Button):
    def __init__(self, cog: "NowelCog", *, disabled: bool = False):
        super().__init__(
            label="🎅 Se présenter",
            style=discord.ButtonStyle.success,
            custom_id=NOWEL_REGISTER_CUSTOM_ID,
            disabled=disabled,
        )
        self.cog = cog

    async def callback(self, interaction: discord.Interaction) -> None:
        await self.cog.register(interaction)


class NowelRegisterView(discord.ui.View):
    def __init__(self, cog: "NowelCog", *, disabled: bool = False):
        super().__init__(timeout=None)
        self.add_item(_NowelRegisterButton(cog, disabled=disabled))


# -------------------------------------------------------------------------- cog


class NowelCog(commands.Cog):
    nowel = app_commands.Group(
        name="nowel",
        description="Event de Nowel : le guildeux le plus sage de l'année",
    )

    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self._task: Optional[asyncio.Task] = None

    async def cog_load(self) -> None:
        pending = db.list_pending_nowel_events()
        if pending:
            # Vue de repli (sans message_id) : n'importe quel message portant le
            # bouton retrouve le cog, même si l'embed a été reposté ailleurs.
            self.bot.add_view(NowelRegisterView(self))
        for event in pending:
            if event["message_id"]:
                self.bot.add_view(
                    NowelRegisterView(self, disabled=event["closed_at"] is not None),
                    message_id=event["message_id"],
                )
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

    async def _resolve_names(self, guild, participants: Sequence[Mapping]) -> dict[int, str]:
        names: dict[int, str] = {}
        for row in participants:
            user_id = row["user_id"]
            member = None
            if guild is not None:
                getter = getattr(guild, "get_member", None)
                if callable(getter):
                    member = getter(user_id)
            if member is not None and getattr(member, "display_name", None):
                names[user_id] = member.display_name
            else:
                names[user_id] = row["display_name"] or f"Membre {user_id}"
        return names

    def _stats_snapshot(self, guild_id: int) -> dict:
        participants = db.list_nowel_participants(guild_id)
        return {
            "participant_ids": [row["user_id"] for row in participants],
            "vote_counts": db.get_nowel_vote_counts(guild_id),
            "vote_count": db.count_nowel_votes(guild_id),
        }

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
                last_stats_at=now,
                **self._stats_snapshot(guild_id),
            ),
            view=NowelRegisterView(self),
        )
        db.set_nowel_message(guild_id, channel.id, message.id)
        db.touch_nowel_stats(guild_id, now.isoformat())
        self.bot.add_view(NowelRegisterView(self), message_id=message.id)

        if resuming:
            content = (
                "🎅 Event de Nowel déjà en cours : l'embed a été reposté ici et les "
                "inscriptions/votes déjà enregistrés sont conservés."
            )
        else:
            content = (
                f"🎅 Event de Nowel **{edition_year}** lancé dans {channel.mention}.\n"
                f"Clôture des votes : {format_dt_fr(close_at)} • Résultats : {format_dt_fr(reveal_at)}"
            )
        await interaction.followup.send(content, ephemeral=True)

    # -------------------------------------------------------------- /nowel vote

    @nowel.command(name="vote", description="Vote pour la personne la plus sage de l'année")
    @app_commands.describe(membre="Le membre pour qui tu votes (un seul vote, modifiable)")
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
        if db.is_nowel_banned(guild_id, membre.id):
            await interaction.response.send_message(
                f"**{membre.display_name}** est exclu(e) de l'event de Nowel.", ephemeral=True
            )
            return
        if not db.is_nowel_participant(guild_id, interaction.user.id):
            await interaction.response.send_message(
                "Inscris-toi d'abord avec le bouton **🎅 Se présenter** de l'embed de l'event.",
                ephemeral=True,
            )
            return
        if not db.is_nowel_participant(guild_id, membre.id):
            await interaction.response.send_message(
                f"**{membre.display_name}** n'est pas inscrit(e) à l'event de Nowel.",
                ephemeral=True,
            )
            return

        previous = db.get_nowel_vote(guild_id, interaction.user.id)
        db.set_nowel_vote(guild_id, interaction.user.id, membre.id)

        if previous is not None and previous["target_id"] != membre.id:
            content = f"✅ Vote modifié : **{membre.display_name}** remplace ton ancien vote."
        else:
            content = f"✅ Vote enregistré pour **{membre.display_name}**."
        content += (
            f"\nTon vote reste secret et tu peux le changer jusqu'au {format_dt_fr(close_at)}."
        )
        await interaction.response.send_message(content, ephemeral=True)

    # ------------------------------------------------------------- /nowel ban

    @nowel.command(name="ban", description="Exclut un compte de l'event (multi-comptes)")
    @app_commands.describe(
        membre="Compte à exclure de l'event de Nowel",
        raison="Raison affichée aux organisateurs (optionnel)",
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
        if removed["participant"]:
            details.append("inscription annulée")
        if removed["own_vote"]:
            details.append("son vote annulé")
        if removed["received_votes"]:
            details.append(
                f"{removed['received_votes']} vote(s) qui le visaient annulé(s) "
                "(leurs auteurs peuvent revoter)"
            )
        suffix = f"\n{', '.join(details)}." if details else "\nAucune inscription ni vote à annuler."
        await interaction.response.send_message(
            f"🚫 **{membre.display_name}** est exclu(e) de l'event de Nowel "
            f"(compte unique par personne).{suffix}",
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
                f"✅ **{membre.display_name}** peut à nouveau s'inscrire à l'event de Nowel "
                "(il/elle doit se réinscrire avec le bouton 🎅).",
                ephemeral=True,
            )
            return
        await interaction.response.send_message(
            f"**{membre.display_name}** n'est pas exclu(e) de l'event de Nowel.", ephemeral=True
        )

    # ------------------------------------------------------------- /nowel stats

    @nowel.command(name="stats", description="Affiche les statistiques anonymisées de l'event")
    async def stats(self, interaction: discord.Interaction) -> None:
        if interaction.guild is None:
            await interaction.response.send_message("À utiliser dans un serveur.", ephemeral=True)
            return
        guild_id = interaction.guild.id
        event = db.get_nowel_event(guild_id)
        if event is None:
            await interaction.response.send_message(
                "Aucun event de Nowel en cours. Un organisateur peut le lancer avec `/nowel summon`.",
                ephemeral=True,
            )
            return
        snapshot = self._stats_snapshot(guild_id)
        lines = anonymous_stats_lines(
            snapshot["participant_ids"], snapshot["vote_counts"], snapshot["vote_count"]
        )
        embed = discord.Embed(
            title=f"📊 Nowel {_edition_year(event)} — statistiques anonymes",
            description="\n".join(lines),
            color=NOWEL_RED,
        )
        embed.set_footer(text="Mise à jour anonyme toutes les 60 min")
        await interaction.response.send_message(embed=embed, ephemeral=True)

    # ------------------------------------------------------- inscription (bouton)

    async def register(self, interaction: discord.Interaction) -> None:
        if interaction.guild is None:
            await interaction.response.send_message("À utiliser dans un serveur.", ephemeral=True)
            return
        guild_id = interaction.guild.id
        now = datetime.now(PARIS)
        event = db.get_nowel_event(guild_id)
        if event is None or event["revealed_at"] is not None:
            await interaction.response.send_message(
                "Aucun event de Nowel en cours.", ephemeral=True
            )
            return
        close_at = _parse_when(event["close_at"])
        if event["closed_at"] is not None or now >= close_at:
            await interaction.response.send_message(
                f"Les votes sont clos depuis le {format_dt_fr(close_at)}. "
                "Rendez-vous le 1er janvier pour les résultats ! 🎁",
                ephemeral=True,
            )
            return

        if db.is_nowel_banned(guild_id, interaction.user.id):
            await interaction.response.send_message(
                "Ton compte est exclu de l'event de Nowel (un seul compte par personne).",
                ephemeral=True,
            )
            return

        added = db.add_nowel_participant(
            guild_id, interaction.user.id, getattr(interaction.user, "display_name", None)
        )
        if not added:
            await interaction.response.send_message(
                "Tu es déjà inscrit(e) 🎅 Tu peux voter avec `/nowel vote @pseudo`.",
                ephemeral=True,
            )
            return
        await interaction.response.send_message(
            "🎅 Inscription enregistrée ! Vote pour une seule personne avec `/nowel vote @pseudo` "
            f"avant le {format_dt_fr(close_at)}.",
            ephemeral=True,
        )

    # ------------------------------------------------------------- planificateur

    async def _scheduler(self) -> None:
        try:
            await self.bot.wait_until_ready()
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # pragma: no cover - dépend de discord.py
            logger.warning("Nowel scheduler: attente du bot interrompue: %s", exc)
        while True:
            try:
                await self.run_due_actions()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.exception("Scheduler nowel: %s", exc)
            await asyncio.sleep(NOWEL_TICK_SECONDS)

    async def run_due_actions(self, now: Optional[datetime] = None) -> None:
        """Clôture, rafraîchit les stats anonymes et révèle les résultats dus."""
        now = now or datetime.now(PARIS)
        for event in db.list_pending_nowel_events():
            await self._process_event(event, now)

    async def _process_event(self, event, now: datetime) -> None:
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

        if self._stats_due(event, now):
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
            last_stats_at=now,
            **self._stats_snapshot(guild_id),
        )
        view = NowelRegisterView(self, disabled=event["closed_at"] is not None)
        try:
            await message.edit(embed=embed, view=view)
        except Exception as exc:
            logger.warning("Édition du message nowel %s impossible: %s", message_id, exc)
            return
        db.touch_nowel_stats(guild_id, now.isoformat())

    async def _publish_results(self, event, now: datetime) -> None:
        guild_id = event["guild_id"]
        participants = db.list_nowel_participants(guild_id)
        vote_counts = db.get_nowel_vote_counts(guild_id)
        guild = None
        getter = getattr(self.bot, "get_guild", None)
        if callable(getter):
            guild = getter(guild_id)
        names = await self._resolve_names(guild, participants)

        ranking = sorted(
            (
                (row["user_id"], vote_counts.get(row["user_id"], 0), names[row["user_id"]])
                for row in participants
            ),
            key=lambda item: (-item[1], item[2].casefold()),
        )
        avatar_url = await self._avatar_url(ranking[0][0]) if ranking else None

        channel = await self._get_channel(event["channel_id"])
        if channel is None:
            logger.warning("Salon nowel %s introuvable : résultats non publiés", event["channel_id"])
            return

        embed = nowel_results_embed(
            event,
            ranking,
            participant_count=len(participants),
            avatar_url=avatar_url,
        )
        message = await channel.send(embed=embed)
        db.mark_nowel_revealed(guild_id, now.isoformat(), message.id)
        logger.info("Nowel %s : résultats révélés (%d inscrit(s))", guild_id, len(participants))


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(NowelCog(bot))
