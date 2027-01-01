import asyncio
import logging
import os
import sqlite3
from pathlib import Path

import discord
from discord import app_commands
from dotenv import load_dotenv
from activity import ActivityTracker, format_activity_time
from away import AwayFeature, register as register_away
from events import EventFeature, register as register_events
from summon_setup import register as register_summon_setup
from chat_lock import register as register_chat_lock
from nickname_reset import register as register_nickname_reset
from server_compare import register as register_server_compare
from profile_card import ProfileStore, register as register_profile
from mafia import register as register_mafia


class DohwaCommandTree(app_commands.CommandTree):
    async def interaction_check(self, interaction):
        bot = self.client
        command = interaction.command.qualified_name if interaction.command else None
        if command == "부활":
            if interaction.guild_id is not None and (interaction.user.id == bot.owner_id or bot.mafia.test_admin(interaction)):
                return True
            await interaction.response.send_message("마피아 테스트 중 소유자 또는 테스터 역할만 사용할 수 있습니다.", ephemeral=True)
            return False
        if command in ("이벤트삭제", "테스트시작", "테스트종료", "테스터"):
            if interaction.guild_id is not None and interaction.user.id == bot.owner_id:
                return True
            await interaction.response.send_message("도화 소유자만 서버에서 사용할 수 있습니다.", ephemeral=True)
            return False
        if command and command.startswith("마피아 ") and interaction.guild_id is not None:
            if not await bot.mafia.command_check(interaction):
                return False
            if bot.mafia.test_admin(interaction):
                return True
            if command in ("마피아 시간증가", "마피아 시간감축", "마피아 체크리스트", "마피아 현황판", "마피아 불참", "마피아 중참"):
                return True
            if interaction.permissions.manage_guild:
                return True
            await interaction.response.send_message("서버 관리 권한이 필요합니다.", ephemeral=True)
            return False
        if command in ('외활요청', '정보', '인증') and interaction.guild_id is not None:
            return True
        if interaction.user.id == bot.owner_id or bot.has_role_category(interaction, '서버장'):
            return True
        if command in ('외활권 부여', '외활권 회수', '외활확인'):
            if bot.has_role_category(interaction, '총관리자'):
                return True
            message = "서버장, 총관리자 또는 도화 소유자만 사용할 수 있습니다."
        else:
            message = "서버장 또는 도화 소유자만 사용할 수 있습니다."
        await interaction.response.send_message(message, ephemeral=True)
        return False


class DohwaBot(discord.Client):
    def __init__(self):
        intents = discord.Intents.default()
        intents.members = True
        intents.message_content = True
        intents.voice_states = True
        super().__init__(intents=intents)
        self.mafia = None
        self.away = None
        self.events = None
        self.activity_tracker = None
        self.profile_store = None
        self.owner_id = None
        self.syncing_guilds = set()
        self.tree = DohwaCommandTree(self)

    async def setup_hook(self):
        self.activity_tracker = ActivityTracker(self)
        self.profile_store = ProfileStore(self.activity_tracker.store.db)
        info = await self.application_info()
        self.owner_id = info.team.owner_id if info.team else info.owner.id
        self.away = AwayFeature(self)
        self.events = EventFeature(self, self.activity_tracker.store.db)
        await self.mafia.setup()
        await self.tree.sync()

    def has_role_category(self, interaction, *categories):
        if interaction.guild_id is None or self.profile_store is None:
            return False
        roles = getattr(interaction.user, 'roles', ())
        return self.profile_store.has_role_category(interaction.guild_id, roles, categories)

    async def on_voice_state_update(self, member, before, after):
        if self.activity_tracker:
            self.activity_tracker.reconcile()
        if self.mafia:
            await self.mafia.voice_update(member, before, after)

    async def on_message(self, message):
        if self.activity_tracker:
            self.activity_tracker.message(message)
        if self.mafia:
            await self.mafia.message(message)

    async def on_disconnect(self):
        if self.activity_tracker:
            self.activity_tracker.disconnect()

    async def on_resumed(self):
        if self.activity_tracker:
            await self.activity_tracker.ready()

    async def close(self):
        if self.mafia:
            await self.mafia.close()
        if self.events:
            self.events.close()
            self.events = None
        if self.away:
            self.away.close()
            self.away = None
        if self.activity_tracker:
            self.activity_tracker.close()
            self.activity_tracker = None
        self.profile_store = None
        await super().close()

    async def on_guild_channel_delete(self, channel):
        if self.events:
            await self.events.removed(channel.id)

    async def on_raw_thread_delete(self, payload):
        if self.events:
            await self.events.removed(payload.thread_id)

    async def on_raw_message_delete(self, payload):
        if self.events:
            await self.events.removed(payload.channel_id, {payload.message_id})

    async def on_raw_bulk_message_delete(self, payload):
        if self.events:
            await self.events.removed(payload.channel_id, payload.message_ids)

    async def on_ready(self):
        await self.activity_tracker.ready()
        self.away.start()
        self.events.start()
        logging.getLogger("dohwa").info("도화 로그인 완료: %s (%s)", self.user, self.user.id)


load_dotenv(Path(__file__).resolve().with_name(".env"))
bot = DohwaBot()


@bot.tree.command(name="핑", description="·")
async def ping(interaction: discord.Interaction):
    await interaction.response.send_message(
        f"도화가 정상 작동 중입니다. 응답 속도: {round(bot.latency * 1000)}ms",
        ephemeral=True,
    )


TIME_UNITS = [app_commands.Choice(name="시간", value=3600), app_commands.Choice(name="분", value=60)]


@bot.tree.command(name="외활시간추가감소", description="서버장·도화 소유자: 유저의 외활 가능 시간을 조정합니다.")
@app_commands.guild_only()
@app_commands.describe(수치="정수를 입력합니다. 양수는 추가, 음수는 감소.", 단위="시간 또는 분을 선택합니다.")
@app_commands.choices(단위=TIME_UNITS)
async def adjust_away_time(interaction: discord.Interaction, 유저: discord.Member, 수치: int, 단위: app_commands.Choice[int]):
    await interaction.response.defer(ephemeral=True)
    bot.activity_tracker.reconcile()
    try:
        available = bot.away.store.adjust_away_seconds(interaction.guild_id, 유저.id, 수치 * 단위.value)
    except ValueError as error:
        await interaction.followup.send(str(error), ephemeral=True)
        return
    await interaction.followup.send(
        f"{유저.mention} 외활 가능 시간 {수치:+d}{단위.name} 요청. 현재 {format_activity_time(available)}.",
        ephemeral=True,
        allowed_mentions=discord.AllowedMentions.none(),
    )


@bot.tree.command(name="활동시간추가감소", description="서버장·도화 소유자: 유저가 사용 가능한 활동시간을 조정합니다.")
@app_commands.guild_only()
@app_commands.describe(수치="정수를 입력합니다. 양수는 추가, 음수는 감소.", 단위="시간 또는 분을 선택합니다.")
@app_commands.choices(단위=TIME_UNITS)
async def adjust_activity_time(interaction: discord.Interaction, 유저: discord.Member, 수치: int, 단위: app_commands.Choice[int]):
    await interaction.response.defer(ephemeral=True)
    bot.activity_tracker.reconcile()
    try:
        balance = bot.away.store.adjust_activity_seconds(interaction.guild_id, 유저.id, 수치 * 단위.value)
    except ValueError as error:
        await interaction.followup.send(str(error), ephemeral=True)
        return
    usable = format_activity_time(balance.usable_seconds)
    await interaction.followup.send(
        f"{유저.mention} 사용 가능 활동시간 {수치:+d}{단위.name}. 현재 {usable}, 외활 가능 {format_activity_time(balance.available_seconds)}.",
        ephemeral=True,
        allowed_mentions=discord.AllowedMentions.none(),
    )

@bot.tree.command(name="권한동기화", description="모든 방의 개별 권한을 부모 카테고리 권한으로 덮어씁니다.")
@app_commands.guild_only()
async def sync_permissions(interaction: discord.Interaction):
    guild = interaction.guild
    if guild is None:
        await interaction.response.send_message("서버에서 실행해 주세요.", ephemeral=True)
        return
    if guild.id in bot.syncing_guilds:
        await interaction.response.send_message("이 서버의 권한 동기화가 이미 진행 중입니다.", ephemeral=True)
        return
    bot.syncing_guilds.add(guild.id)
    succeeded = unchanged = excluded = 0
    failures = []
    stopped = ""
    try:
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            channels = await guild.fetch_channels()
            async def apply():
                nonlocal succeeded, unchanged, excluded, stopped
                for original in channels:
                    if isinstance(original, discord.CategoryChannel):
                        continue
                    try:
                        channel = await guild.fetch_channel(original.id)
                        if bot.mafia and bot.mafia.protects_channel(guild.id, channel.id):
                            excluded += 1
                            continue
                        if channel.category_id is None:
                            excluded += 1
                            continue
                                                                                         
                        category = await guild.fetch_channel(channel.category_id)
                        if channel.overwrites == category.overwrites:
                            unchanged += 1
                            continue
                        await channel.edit(
                            overwrites=category.overwrites,
                            reason=f"도화 권한동기화: 요청자 {interaction.user.id}",
                        )
                        succeeded += 1
                        await asyncio.sleep(0.5)
                    except discord.NotFound:
                        failures.append((original.id, "채널 또는 카테고리가 삭제됨"))
                    except discord.Forbidden:
                        failures.append((original.id, "권한 부족"))
                    except discord.HTTPException as error:
                        failures.append((original.id, f"HTTP {error.status}"))
                        if error.status == 429:
                            stopped = "요청 제한으로 중단했습니다."
                            break
                                                                        
            await asyncio.wait_for(apply(), timeout=780)
        except asyncio.TimeoutError:
            stopped = "처리 시간 제한으로 중단했습니다. 다시 실행하면 남은 방을 처리합니다."
        except discord.HTTPException as error:
            stopped = f"채널 목록 조회 실패: HTTP {error.status}"
        summary = (
            f"권한 동기화 결과\n"
            f"변경: {succeeded}개 · 이미 동일: {unchanged}개\n"
            f"카테고리 없음: {excluded}개 · 실패: {len(failures)}개"
        )
        if stopped:
            summary += "\n" + stopped
        if failures:
            summary += "\n" + "\n".join(f"<#{cid}>: {reason}" for cid, reason in failures[:15])
            if len(failures) > 15:
                summary += f"\n외 {len(failures) - 15}개 (호스팅 로그 참조)"
            logging.getLogger("dohwa").warning("권한 동기화 실패: %s", failures)
        await interaction.edit_original_response(content=summary, allowed_mentions=discord.AllowedMentions.none())
    finally:
        bot.syncing_guilds.discard(guild.id)


@bot.tree.command(name="아봉", description="선택한 음성 채널에 현재 접속한 멤버 모두를 서버 음소거합니다.")
@app_commands.guild_only()
@app_commands.describe(통방="서버 음소거를 적용할 음성 채널")
async def mute_voice_channel(interaction: discord.Interaction, 통방: discord.VoiceChannel):
    if 통방.guild.id != interaction.guild_id or not 통방.permissions_for(interaction.guild.me).mute_members:
        await interaction.response.send_message("해당 통방에서 봇에게 멤버 음소거 권한이 필요합니다.", ephemeral=True)
        return

    members = [member for member in 통방.members if not member.bot]
    if not members:
        await interaction.response.send_message("해당 통방에 음소거할 사람이 없습니다.", ephemeral=True)
        return

    await interaction.response.defer(ephemeral=True, thinking=True)
    muted = already_muted = left = failed = 0
    reason = f"/아봉 실행자 {interaction.user.id} · 통방 {통방.id}"
    for member in members:
        voice = member.voice
        if not voice or voice.channel != 통방:
            left += 1
        elif voice.mute:
            already_muted += 1
        else:
            try:
                await member.edit(mute=True, reason=reason)
                muted += 1
            except discord.HTTPException as exc:
                if exc.code == 40032:
                    left += 1
                else:
                    failed += 1

    await interaction.edit_original_response(
        content=f"🔇 {통방.mention} 서버 음소거 {muted}명 · 이미 음소거 {already_muted}명 · 이동/퇴장 {left}명 · 실패 {failed}명"
    )


register_away(bot)
register_events(bot)
register_chat_lock(bot)
register_profile(bot)
register_nickname_reset(bot)
register_server_compare(bot)
bot.mafia = register_mafia(bot)


def database():
    path = os.getenv('ACTIVITY_DATABASE_PATH', str(Path(__file__).resolve().with_name('activity.sqlite3')))
    return sqlite3.connect(path)


import settings_panel
settings_panel_feature = settings_panel.install(bot, {'database': database, 'is_suspended': lambda user_id: False})
register_summon_setup(bot, settings_panel_feature.member_logs)


def main():
    token = os.getenv("DISCORD_TOKEN", "").strip()
    if not token or token == "여기에_봇_토큰을_입력하세요":
        raise SystemExit(".env 또는 호스팅 환경 변수의 DISCORD_TOKEN에 도화봇 토큰을 입력해주세요.")
    try:
        bot.run(token)
    except discord.LoginFailure:
        raise SystemExit("도화봇 토큰이 올바르지 않습니다. DISCORD_TOKEN을 확인해주세요.") from None


if __name__ == "__main__":
    main()
