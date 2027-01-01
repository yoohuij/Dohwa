from random import randrange
from dataclasses import dataclass


@dataclass(frozen=True)
class Role:
    id: str
    name: str


ROLES: dict[str, Role] = {
    "mafia": Role(id="mafia", name="마피아"),
    "police": Role(id="police", name="경찰"),
    "doctor": Role(id="doctor", name="의사"),
    "citizen": Role(id="citizen", name="시민"),
    "tester": Role(id="tester", name="테스터"),
}


MIN_PLAYERS = 6


@dataclass(frozen=True)
class GameRules:
    mafia_count: int
    police_count: int
    doctor_count: int
    citizen_count: int
    mafia_kills_per_night: int
    police_team_investigations_per_night: int
    heals_per_doctor_per_night: int = 1


def calculate_game_rules(player_count: int) -> GameRules:
    if player_count < MIN_PLAYERS:
        raise ValueError(f"게임 시작에는 최소 {MIN_PLAYERS}명이 필요합니다.")
    mafia = 1 if player_count < 12 else 2 + (player_count - 12) // 8
    police = 4 if mafia >= 8 else 3 if mafia >= 5 else 2 if mafia >= 3 else 1
    doctors = 3 if mafia >= 5 else 2 if mafia >= 3 else 1
    kills = 3 if mafia >= 5 else 2 if mafia >= 3 else 1
    investigations = 3 if mafia >= 8 else 2 if mafia >= 5 else 1
    return GameRules(
        mafia_count=mafia,
        police_count=police,
        doctor_count=doctors,
        citizen_count=player_count - mafia - police - doctors,
        mafia_kills_per_night=kills,
        police_team_investigations_per_night=investigations,
    )



@dataclass(frozen=True)
class NightResult:
    killed: frozenset[int]
    saved: frozenset[int]
    treated_without_attack: frozenset[int]


@dataclass
class NightActions:
    rules: GameRules
    assignments: dict[int, str]
    alive: set[int]
    mafia_targets: set[int]
    doctor_targets: dict[int, int]

    def set_mafia_targets(self, actor_id: int, targets: list[int]):
        if actor_id not in self.alive or self.assignments.get(actor_id) != "mafia":
            raise ValueError("살아 있는 마피아만 살인 대상을 지정할 수 있습니다.")
        if len(targets) != len(set(targets)):
            raise ValueError("서로 다른 대상을 선택해 주세요.")
        if not 1 <= len(targets) <= self.rules.mafia_kills_per_night:
            raise ValueError("살인 대상 인원수를 확인해 주세요.")
        if not set(targets) <= self.alive:
            raise ValueError("살아 있는 참가자만 선택할 수 있습니다.")
        self.mafia_targets = set(targets)

    def set_doctor_target(self, doctor_id: int, target_id: int):
        if doctor_id not in self.alive or self.assignments.get(doctor_id) != "doctor":
            raise ValueError("살아 있는 의사만 치료 대상을 지정할 수 있습니다.")
        if target_id not in self.alive:
            raise ValueError("살아 있는 참가자만 치료할 수 있습니다.")
        self.doctor_targets[doctor_id] = target_id

    def resolve(self) -> NightResult:
        attacked = self.mafia_targets & self.alive
        treated = {
            target for doctor, target in self.doctor_targets.items()
            if doctor in self.alive and self.assignments.get(doctor) == "doctor"
            and target in self.alive
        }
        return NightResult(
            killed=frozenset(attacked - treated),
            saved=frozenset(attacked & treated),
            treated_without_attack=frozenset(treated - attacked),
        )

import asyncio
import random
import time
import math
import logging
import json
import os
import sqlite3
from pathlib import Path


import discord
from discord import app_commands


BASE_DIR = Path(__file__).resolve().parent
ASSET_DIR = BASE_DIR / "assets" / "mafia"
DB_PATH = BASE_DIR / "mafia_settings.sqlite3"


def save_main_channel(guild_id: int, channel_id: int) -> None:
    with closing(sqlite3.connect(DB_PATH)) as connection, connection:
        connection.execute(
            "CREATE TABLE IF NOT EXISTS server_settings "
            "(guild_id INTEGER PRIMARY KEY, main_channel_id INTEGER NOT NULL)"
        )
        connection.execute(
            "INSERT INTO server_settings VALUES (?, ?) "
            "ON CONFLICT(guild_id) DO UPDATE SET main_channel_id=excluded.main_channel_id",
            (guild_id, channel_id),
        )


def get_main_channel_id(guild_id: int) -> int | None:
    with closing(sqlite3.connect(DB_PATH)) as connection, connection:
        connection.execute(
            "CREATE TABLE IF NOT EXISTS server_settings "
            "(guild_id INTEGER PRIMARY KEY, main_channel_id INTEGER NOT NULL)"
        )
        row = connection.execute(
            "SELECT main_channel_id FROM server_settings WHERE guild_id = ?",
            (guild_id,),
        ).fetchone()
    return row[0] if row else None


async def mafia_admin_check(interaction):
    return interaction.permissions.manage_guild or test_admin(load_night(interaction.guild_id), interaction.user.id)


bot = None
MAFIA_COMMANDS = {}


def mafia_command(name, description):
    def decorate(callback):
        if name in MAFIA_COMMANDS:
            raise RuntimeError(f"명령어 이름 충돌: /{name}")
        command = app_commands.command(name=name, description=f"(마피아 전용) {description}")(callback)
        MAFIA_COMMANDS[name] = command
        return command
    return decorate


ROOM_CATEGORY_NAME = "⌒⌒ ⌒⌒ ｢ 마피아 ｣ ⌒⌒ ⌒⌒"
room_setup_locks: dict[int, asyncio.Lock] = {}


def load_room_ids(guild_id):
    with closing(sqlite3.connect(DB_PATH)) as connection, connection:
        connection.execute(
            "CREATE TABLE IF NOT EXISTS role_rooms "
            "(guild_id INTEGER NOT NULL, kind TEXT NOT NULL, channel_id INTEGER NOT NULL, "
            "PRIMARY KEY (guild_id, kind))"
        )
        return dict(connection.execute(
            "SELECT kind, channel_id FROM role_rooms WHERE guild_id=?", (guild_id,)
        ).fetchall())


def save_room_id(guild_id, kind, channel_id):
    with closing(sqlite3.connect(DB_PATH)) as connection, connection:
        connection.execute(
            "INSERT INTO role_rooms VALUES (?, ?, ?) ON CONFLICT(guild_id, kind) "
            "DO UPDATE SET channel_id=excluded.channel_id",
            (guild_id, kind, channel_id),
        )


WAITING_IMAGE_PATH = (ASSET_DIR / "mafia-waiting-banner-clean.png")

ROLE_IMAGE_PATHS = {
    "police": (ASSET_DIR / "police-role-banner-graffiti.png"),
    "doctor": (ASSET_DIR / "doctor-role-banner-v2.png"),
    "mafia": (ASSET_DIR / "mafia-role-banner.png"),
}


def role_room_embed(kind, rules=None):
    names = {"mafia": "마피아", "police": "경찰", "doctor": "의사"}
    colors = {"mafia": 0xE53935, "police": 0x2979FF, "doctor": 0xA5D6A7}
    embed = discord.Embed(title=f"당신들은 {names[kind]}입니다.", color=colors[kind])
    return embed


async def update_role_room_embed(room, kind, rules=None):
    with closing(sqlite3.connect(DB_PATH)) as connection, connection:
        connection.execute(
            "CREATE TABLE IF NOT EXISTS role_room_messages "
            "(channel_id INTEGER PRIMARY KEY, message_id INTEGER NOT NULL)"
        )
        row = connection.execute(
            "SELECT message_id FROM role_room_messages WHERE channel_id=?", (room.id,)
        ).fetchone()
    embed = role_room_embed(kind, rules)
    image_url = os.environ.get(f"MAFIA_{kind.upper()}_IMAGE_URL", "").strip()
    image_path = ROLE_IMAGE_PATHS.get(kind)
    attachments = []
    if image_url:
        embed.set_image(url=image_url)
    elif image_path is not None and image_path.is_file():
        filename = f"{kind}-role.png"
        embed.set_image(url=f"attachment://{filename}")
        attachments.append(discord.File(image_path, filename=filename))
    message = None
    if row:
        try:
            message = await room.fetch_message(row[0])
        except discord.NotFound:
            pass
    if message is None:
        message = await room.send(embed=embed, files=attachments, view=RoleActionView(kind))
    else:
        await message.edit(embed=embed, attachments=attachments, view=RoleActionView(kind))
    with closing(sqlite3.connect(DB_PATH)) as connection, connection:
        connection.execute(
            "INSERT INTO role_room_messages VALUES (?, ?) ON CONFLICT(channel_id) "
            "DO UPDATE SET message_id=excluded.message_id", (room.id, message.id)
        )
    return message


async def apply_job_room_access(guild: discord.Guild, assignments: dict[int, str]):
    if any(kind not in ROLES for kind in assignments.values()):
        raise ValueError("알 수 없는 직업입니다.")
    members = {}
    for user_id in assignments:
        member = guild.get_member(user_id) or await guild.fetch_member(user_id)
        if member.bot:
            raise ValueError("봇은 참가할 수 없습니다.")
        members[user_id] = member
    category, rooms = await ensure_role_rooms(guild)
    try:
        for user_id, kind in assignments.items():
            if kind in rooms:
                await rooms[kind].set_permissions(
                    members[user_id], view_channel=True, send_messages=True,
                    read_message_history=True, reason="마피아 직업 배정",
                )
    except discord.HTTPException:
        for room in rooms.values():
            await room.edit(overwrites={
                guild.default_role: discord.PermissionOverwrite(view_channel=False),
                guild.me: discord.PermissionOverwrite(
                    view_channel=True, send_messages=True, read_message_history=True,
                    embed_links=True, attach_files=True,
                ),
            })
        raise
    return rooms

async def ensure_role_rooms(guild: discord.Guild):
    lock = room_setup_locks.setdefault(guild.id, asyncio.Lock())
    async with lock:
        saved = load_room_ids(guild.id)
        channels = {channel.id: channel for channel in await guild.fetch_channels()}
        overwrites = {
            guild.default_role: discord.PermissionOverwrite(view_channel=False),
            guild.me: discord.PermissionOverwrite(
                view_channel=True, send_messages=True, read_message_history=True,
                embed_links=True, attach_files=True,
            ),
        }
        category = channels.get(saved.get("category"))
        if not isinstance(category, discord.CategoryChannel):
            category = await guild.create_category(
                ROOM_CATEGORY_NAME, overwrites=overwrites, reason="마피아 게임 세팅"
            )
            save_room_id(guild.id, "category", category.id)
        else:
            await category.edit(name=ROOM_CATEGORY_NAME, overwrites=overwrites)
        rooms = {}
        for kind, name in (("mafia", "마피아방"), ("police", "경찰방"), ("doctor", "의사방"), ("ghost", "귀신방")):
            room = channels.get(saved.get(kind))
            if not isinstance(room, discord.TextChannel):
                room = await guild.create_text_channel(
                    name, category=category, overwrites=overwrites, reason="마피아 직업방 세팅"
                )
                save_room_id(guild.id, kind, room.id)
            else:
                await room.edit(name=name, category=category, overwrites=overwrites)
            if kind == "ghost":
                await post_ghost_intro(room)
            else:
                await update_role_room_embed(room, kind)
            rooms[kind] = room
        return category, rooms

async def ensure_main_text_room(guild, category, voice):
    saved = load_room_ids(guild.id)
    channels = {channel.id: channel for channel in await guild.fetch_channels()}
    room = channels.get(saved.get("main"))
    overwrites = {
        guild.default_role: discord.PermissionOverwrite(view_channel=True, send_messages=False, read_message_history=True),
        guild.me: discord.PermissionOverwrite(view_channel=True, send_messages=True, read_message_history=True,
                                             embed_links=True, attach_files=True),
    }
    if not isinstance(room, discord.TextChannel):
        room = await guild.create_text_channel("마피아-채팅방", category=category, overwrites=overwrites, reason="마피아 메인 채팅방 생성")
        save_room_id(guild.id, "main", room.id)
    else:
        await room.edit(category=category, sync_permissions=False)
    await room.move(beginning=True, category=category, sync_permissions=False, reason="메인 채팅방을 카테고리 맨 위로 배치")
    save_room_id(guild.id, "voice", voice.id)
    save_main_channel(guild.id, room.id)
    return room


@mafia_command(name="세팅", description="게임방을 설정합니다.")
@app_commands.guild_only()
@app_commands.default_permissions(manage_guild=True)
@app_commands.describe(방="마피아 게임에서 사용할 음성 채널")
async def setup_main_channel(interaction: discord.Interaction, 방: discord.VoiceChannel):
    await interaction.response.defer(ephemeral=True, thinking=True)
    async with lobby_locks.setdefault(interaction.guild_id, asyncio.Lock()):
        await configure_main_channel(interaction, 방)


async def configure_main_channel(interaction: discord.Interaction, 방: discord.VoiceChannel):
    if not interaction.permissions.manage_guild:
        await interaction.followup.send("서버 관리 권한이 필요합니다.", ephemeral=True)
        return
    if interaction.guild is None or 방.guild.id != interaction.guild.id:
        await interaction.followup.send("이 서버의 채널을 지정해 주세요.", ephemeral=True)
        return
    current = load_lobby(interaction.guild.id)
    if current and current[2]:
        await interaction.followup.send("참가자 모집 중에는 메인방을 변경할 수 없습니다.", ephemeral=True)
        return
    state = load_night(interaction.guild.id)
    if state and state["phase"] not in ("ended", "idle", "stopped"):
        await interaction.followup.send("게임 진행 중에는 세팅을 변경할 수 없습니다.", ephemeral=True)
        return
    member = interaction.guild.me
    if member is None:
        await interaction.followup.send("봇의 서버 정보를 확인할 수 없습니다.", ephemeral=True)
        return
    if not (member.guild_permissions.manage_channels and member.guild_permissions.manage_roles and member.guild_permissions.manage_messages):
        await interaction.followup.send(
            "게임방 생성·권한 설정·종료 후 정리를 위해 봇의 채널 관리·역할 관리·메시지 관리 권한이 필요합니다.", ephemeral=True
        )
        return
    permissions = 방.permissions_for(member)
    if not permissions.view_channel or not permissions.mute_members:
        await interaction.followup.send(
            "지정한 음성 채널에서 봇의 채널 보기·멤버 음소거 권한이 필요합니다.",
            ephemeral=True,
        )
        return
    try:
        category, rooms = await ensure_role_rooms(interaction.guild)
        main = await ensure_main_text_room(interaction.guild, category, 방)
        await set_game_access(interaction.guild, {"phase": "idle"})
        save_night(interaction.guild.id, {"phase": "idle"})
        game_stop_requested(interaction.guild.id, False)
    except sqlite3.Error:
        await interaction.followup.send("설정을 저장하지 못했습니다. 다시 시도해 주세요.", ephemeral=True)
        return
    except discord.HTTPException:
        await interaction.followup.send(
            "카테고리 또는 직업방을 준비하지 못했습니다. 봇 권한을 확인하고 /세팅을 다시 해 주세요. 이미 만든 방은 재사용합니다.",
            ephemeral=True,
        )
        return
    embed = discord.Embed(
        title="마피아 42",
        description="게임 시작 대기 중",
        color=0x4A0E16,
    )
    waiting_image_url = os.environ.get("MAFIA_WAITING_IMAGE_URL", "").strip()
    waiting_files = []
    if waiting_image_url:
        embed.set_image(url=waiting_image_url)
    elif WAITING_IMAGE_PATH.is_file():
        embed.set_image(url="attachment://waiting-banner.png")
        waiting_files.append(discord.File(WAITING_IMAGE_PATH, filename="waiting-banner.png"))
    try:
        message = await main.send(embed=embed, files=waiting_files, view=StartGameView())
        save_lobby(interaction.guild.id, main.id, message.id, False, [])
    except discord.HTTPException:
        await interaction.followup.send(
            f"메인방은 {main.mention}(으)로 저장했지만 공지를 보내지 못했습니다.", ephemeral=True
        )
        return
    await interaction.followup.send(
        f"통화방: {방.mention}\n메인 채팅방: {main.mention}\n카테고리: {category.name}\n메인 채팅방을 맨 위에 배치했습니다. 마피아방·경찰방·의사방 준비 완료",
        ephemeral=True,
    )



lobby_locks: dict[int, asyncio.Lock] = {}


def initialize_lobbies():
    with closing(sqlite3.connect(DB_PATH)) as connection, connection:
        connection.execute(
            "CREATE TABLE IF NOT EXISTS lobbies (guild_id INTEGER PRIMARY KEY, "
            "channel_id INTEGER NOT NULL, message_id INTEGER NOT NULL, "
            "recruiting INTEGER NOT NULL, participants TEXT NOT NULL)"
        )


def load_lobby(guild_id):
    with closing(sqlite3.connect(DB_PATH)) as connection, connection:
        row = connection.execute(
            "SELECT channel_id, message_id, recruiting, participants FROM lobbies WHERE guild_id=?",
            (guild_id,),
        ).fetchone()
    return (row[0], row[1], bool(row[2]), json.loads(row[3])) if row else None


def save_lobby(guild_id, channel_id, message_id, recruiting, participants):
    with closing(sqlite3.connect(DB_PATH)) as connection, connection:
        connection.execute(
            "INSERT INTO lobbies VALUES (?, ?, ?, ?, ?) ON CONFLICT(guild_id) DO UPDATE SET "
            "channel_id=excluded.channel_id, message_id=excluded.message_id, "
            "recruiting=excluded.recruiting, participants=excluded.participants",
            (guild_id, channel_id, message_id, int(recruiting), json.dumps(participants)),
        )


def recruitment_embed(message, participants):
    embed = message.embeds[0].copy() if message.embeds else discord.Embed(
        title="마피아 42", color=0x4A0E16
    )
    embed.description = f"게임참가 버튼을 눌러 참가해 주세요.\n최소 참가 인원: {MIN_PLAYERS}명"
    embed.clear_fields()
    mentions = "\n".join(f"<@{user_id}>" for user_id in participants)
    if len(mentions) > 1000:
        mentions = "\n".join(mentions[:950].splitlines()[:-1]) + "\n외 참가자"
    embed.add_field(name=f"참가자 ({len(participants)}명)", value=mentions or "아직 참가자가 없습니다.", inline=False)
    if len(participants) < MIN_PLAYERS:
        embed.set_footer(text=f"시작까지 {MIN_PLAYERS - len(participants)}명이 더 필요합니다.")
    else:
        rules = calculate_game_rules(len(participants))
        embed.set_footer(text=(
            f"시작 가능 · 마피아 {rules.mafia_count}명 · 경찰 {rules.police_count}명 · "
            f"의사 {rules.doctor_count}명 · 시민 {rules.citizen_count}명"
        ))
    return embed


class RecruitmentView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(label="게임참가", style=discord.ButtonStyle.success, custom_id="mafia:join")
    async def join_game(self, interaction: discord.Interaction, button: discord.ui.Button):
        if interaction.guild_id is None or interaction.user.bot or interaction.message is None:
            await interaction.response.send_message("서버에서 참가해 주세요.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        lock = lobby_locks.setdefault(interaction.guild_id, asyncio.Lock())
        async with lock:
            try:
                lobby = load_lobby(interaction.guild_id)
                if not lobby or not lobby[2] or lobby[1] != interaction.message.id:
                    await interaction.followup.send("현재 모집 중인 게임이 아닙니다.", ephemeral=True)
                    return
                state = load_night(interaction.guild_id)
                if not state or state["phase"] != "recruiting" or state["deadline"] - time.time() <= 0:
                    await interaction.followup.send("모집 시간이 끝났습니다.", ephemeral=True)
                    return
                if opted_out(interaction.guild_id, interaction.user.id):
                    await interaction.followup.send("영구 불참 상태입니다. /중참으로 해제한 뒤 참가해 주세요.", ephemeral=True)
                    return
                participants = lobby[3]
                if interaction.user.id in participants:
                    await interaction.followup.send("이미 참가했습니다.", ephemeral=True)
                    return
                participants.append(interaction.user.id)
                message = await interaction.channel.fetch_message(lobby[1])
                embed = recruitment_embed(message, participants)
                embed.description += f"\n모집 마감: <t:{int(state['deadline'])}:R>"
                await message.edit(embed=embed, view=self)
                save_lobby(interaction.guild_id, lobby[0], lobby[1], True, participants)
            except (sqlite3.Error, discord.HTTPException):
                await interaction.followup.send("참가 상태를 반영하지 못했습니다. 다시 시도해 주세요.", ephemeral=True)
                return
        await interaction.followup.send("게임 참가가 등록되었습니다.", ephemeral=True)



import sqlite3
from contextlib import closing
from uuid import uuid4

ACTION_LABELS = {"mafia": "살인명부", "doctor": "회복시도", "police": "조사시작"}


def load_night(guild_id):
    with closing(sqlite3.connect(DB_PATH)) as connection:
        connection.execute("CREATE TABLE IF NOT EXISTS night_state (guild_id INTEGER PRIMARY KEY, data TEXT NOT NULL)")
        connection.commit()
        row = connection.execute("SELECT data FROM night_state WHERE guild_id=?", (guild_id,)).fetchone()
    return json.loads(row[0]) if row else None


def save_night(guild_id, state):
    with closing(sqlite3.connect(DB_PATH)) as connection, connection:
        connection.execute("CREATE TABLE IF NOT EXISTS night_state (guild_id INTEGER PRIMARY KEY, data TEXT NOT NULL)")
        connection.execute("INSERT INTO night_state VALUES (?, ?) ON CONFLICT(guild_id) DO UPDATE SET data=excluded.data", (guild_id, json.dumps(state)))


def begin_night(guild_id, assignments, alive, names=None):
    previous = load_night(guild_id)
    if previous and previous["phase"] == "night":
        raise ValueError("이미 밤이 진행 중입니다.")
    if previous and previous["phase"] in ("defense", "defense_preparing"):
        raise ValueError("먼저 최후의 반론을 종료해 주세요.")
    calculate_game_rules(len(assignments))
    state = {"id": uuid4().hex, "phase": "night", "assignments": {str(k): v for k, v in assignments.items()},
             "alive": list(alive), "names": {str(k): v for k, v in (names or {}).items()},
             "mafia": [], "kill_votes": {}, "police": [], "doctors": {}}
    save_night(guild_id, state)
    return state


def validate_action(state, user_id, kind, night_id=None):
    if state and state.get("test_mode"):
        require_test(state, user_id)
    if not state or state["phase"] != "night" or (night_id and state["id"] != night_id):
        raise ValueError("현재 밤의 선택 창이 아닙니다. 밤이 끝나면 변경할 수 없습니다.")
    if not state.get("test_mode") and state.get("deadline", float("inf")) - time.time() <= 0:
        raise ValueError("밤 행동 시간이 끝났습니다.")
    if user_id not in state["alive"] or (state["assignments"].get(str(user_id)) != kind and not test_admin(state, user_id)):
        raise ValueError("살아 있는 해당 직업 참가자만 사용할 수 있습니다.")


def action_limit(state, kind):
    rules = rules_for_state(state)
    return {"mafia": rules.mafia_kills_per_night, "police": rules.police_team_investigations_per_night, "doctor": 1}[kind]


def selected_targets(state, kind, user_id):
    if kind == "mafia" and "kill_votes" in state:
        return state["kill_votes"].get(str(user_id), [])
    if kind == "doctor":
        target = state["doctors"].get(str(user_id))
        return [] if target is None else [target]
    return list(state[kind])




def kill_ballots(state):
    alive = set(state["alive"])
    return {uid: sorted(alive.intersection(state.get("kill_votes", {}).get(str(uid), [])))
            for uid in sorted(alive)
            if state["assignments"].get(str(uid)) == "mafia" or test_admin(state, uid)}


def kill_groups(state):
    counts = {}
    for choices in kill_ballots(state).values():
        for uid in choices:
            counts[uid] = counts.get(uid, 0) + 1
    groups = {}
    for uid, count in counts.items():
        groups.setdefault(count, []).append(uid)
    return [groups[count] for count in sorted(groups, reverse=True)]


def resolve_kills(state):
    if "kill_votes" not in state:
        return set(state["mafia"]) & set(state["alive"])
    remaining = action_limit(state, "mafia")
    chosen = set()
    for group in kill_groups(state):
        if len(group) > remaining:
            chosen.update(random.sample(group, remaining))
            break
        chosen.update(group)
        remaining -= len(group)
        if not remaining:
            break
    return chosen


async def show_kill_votes(interaction, state):
    ballots = kill_ballots(state)
    if len(ballots) < 2:
        return
    room_id = load_room_ids(interaction.guild_id).get("mafia")
    if not room_id or interaction.channel_id != room_id:
        return
    rows = [f"<@{uid}> → " + (", ".join(f"<@{t}>" for t in choices) or "미선택")
            for uid, choices in ballots.items()]
    rows.append("득표순으로 결정하며 동점이면 밤 종료 시 무작위로 선정합니다.")
    card = discord.Embed(title="살인 대상 합의", description="\n".join(rows)[:4096], color=0xB71C1C)
    try:
        if state.get("kill_board"):
            try:
                await interaction.channel.get_partial_message(state["kill_board"]).edit(embed=card)
                return
            except discord.NotFound:
                pass
        message = await interaction.channel.send(embed=card, allowed_mentions=discord.AllowedMentions.none())
        state["kill_board"] = message.id
        save_night(interaction.guild_id, state)
    except discord.HTTPException:
        logging.exception("마피아 합의 표시 실패")


class ActionModal(discord.ui.Modal):
    def __init__(self, state, kind, user_id, page=0):
        super().__init__(title=ACTION_LABELS[kind], timeout=300)
        self.night_id, self.kind, self.owner_id = state["id"], kind, user_id
        if kind == "police" and state.get("police_submitted") and not test_admin(state, user_id):
            raise ValueError("오늘 밤 조사는 이미 확정되었습니다.")
        if kind == "police" and len(state["alive"]) > 125:
            raise ValueError("경찰 조사 팝업은 현재 생존자 125명까지 지원합니다.")
        self.page_ids = sorted(state["alive"]) if kind == "police" else sorted(state["alive"])[page * 25:(page + 1) * 25]
        selected = selected_targets(state, kind, user_id)
        limit = action_limit(state, kind)
        self.selection = discord.ui.Select(
            placeholder="대상을 선택해 주세요", min_values=0, max_values=min(limit, len(self.page_ids)), required=False,
            options=[discord.SelectOption(label=state["names"].get(str(uid), str(uid))[:100], value=str(uid),
                                          description=f"참가자 ID: {uid}", default=uid in selected) for uid in self.page_ids[:25]])
        self.add_item(discord.ui.Label(text=f"대상 선택 · {'팀 전체' if kind == 'police' else '본인'} 최대 {limit}명",
                                      description=("제출 즉시 조사되며 오늘 밤 다시 제출할 수 없습니다." if kind == "police" else "밤 마감 전 다시 제출하면 선택을 변경할 수 있습니다."), component=self.selection))

        self.selections = [self.selection]
        if kind == "police":
            for offset in range(25, len(self.page_ids), 25):
                group = self.page_ids[offset:offset + 25]
                menu = discord.ui.Select(min_values=0, max_values=min(limit, len(group)), required=False,
                    options=[discord.SelectOption(label=state["names"].get(str(uid), str(uid))[:100], value=str(uid)) for uid in group])
                self.selections.append(menu)
                self.add_item(discord.ui.Label(text=f"참가자 {offset + 1}~{offset + len(group)} · 전체 합계 최대 {limit}명", component=menu))

    async def on_submit(self, interaction):
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            if interaction.user.id != self.owner_id:
                raise ValueError("본인의 선택 창만 사용할 수 있습니다.")
            async with lobby_locks.setdefault(interaction.guild_id, asyncio.Lock()):
                state = load_night(interaction.guild_id)
                validate_action(state, self.owner_id, self.kind, self.night_id)
                chosen = {int(value) for menu in self.selections for value in menu.values}
                if not chosen <= set(self.page_ids) & set(state["alive"]):
                    raise ValueError("현재 살아 있는 참가자를 선택해 주세요.")
                if len(chosen) > action_limit(state, self.kind):
                    raise ValueError("선택 가능한 인원을 초과했습니다.")
                if self.kind == "police":
                    if state.get("police_submitted") and not test_admin(state, self.owner_id):
                        raise ValueError("오늘 밤 조사는 이미 확정되었습니다.")
                    if not chosen:
                        raise ValueError("조사 대상을 선택해 주세요.")
                    if interaction.channel_id != load_room_ids(interaction.guild_id).get("police"):
                        raise ValueError("경찰방에서만 조사할 수 있습니다.")
                    state["police"] = sorted(chosen)
                    state["police_submitted"] = True
                    targets = chosen
                    state["latest_investigation"] = {"night_id": state["id"], "entries": [
                        {"user_id": uid, "name": state["names"].get(str(uid), str(uid)),
                         "is_mafia": state["assignments"].get(str(uid)) == "mafia"} for uid in sorted(chosen)]}
                elif self.kind == "doctor":
                    if len(chosen) > 1:
                        raise ValueError("의사는 한 명만 선택할 수 있습니다.")
                    if chosen:
                        state["doctors"][str(self.owner_id)] = next(iter(chosen))
                    else:
                        state["doctors"].pop(str(self.owner_id), None)
                    targets = chosen
                else:
                    targets = (set(selected_targets(state, self.kind, self.owner_id)) - set(self.page_ids)) | chosen
                    if len(targets) > action_limit(state, self.kind):
                        raise ValueError("다른 페이지의 선택을 포함해 팀의 행동 가능 인원을 초과했습니다.")
                    state.setdefault("kill_votes", {})[str(self.owner_id)] = sorted(targets)
                save_night(interaction.guild_id, state)
                if self.kind == "mafia":
                    await show_kill_votes(interaction, state)
            if self.kind == "police":
                entries = [{"user_id": uid, "name": state["names"].get(str(uid), str(uid)),
                            "is_mafia": state["assignments"].get(str(uid)) == "mafia"} for uid in sorted(targets)]
                try:
                    await send_investigation_report(interaction.channel, entries)
                except (discord.HTTPException, OSError, sqlite3.Error):
                    await interaction.followup.send("조사는 확정되었습니다. 관리자에게 /조사결과띄우기로 결과를 다시 보내 달라고 요청해 주세요.", ephemeral=True)
                    return
                await interaction.followup.send("경찰방에 조사 결과를 공개했습니다. 오늘 밤 조사는 확정되었습니다.", ephemeral=True)
                return
            text = ", ".join(f"<@{uid}>" for uid in sorted(targets)) or "선택 없음"
            await interaction.followup.send(f"현재 선택: {text}\n밤 종료 전 변경할 수 있습니다.", ephemeral=True,
                                                    allowed_mentions=discord.AllowedMentions.none())
        except (ValueError, sqlite3.Error) as error:
            await interaction.followup.send(str(error) if isinstance(error, ValueError) else "선택을 저장하지 못했습니다. 다시 시도해 주세요.", ephemeral=True)


class ActionPages(discord.ui.View):
    def __init__(self, kind, owner_id, vote_id=None):
        super().__init__(timeout=300)
        self.vote_id = vote_id
        self.kind, self.owner_id, self.page = kind, owner_id, 0

    async def interaction_check(self, interaction):
        if interaction.user.id == self.owner_id:
            return True
        await interaction.response.send_message("본인만 사용할 수 있습니다.", ephemeral=True)
        return False

    async def move(self, interaction, direction):
        state = load_night(interaction.guild_id)
        try:
            if self.vote_id is not None:
                validate_vote(state, self.owner_id, self.vote_id)
            else:
                validate_action(state, self.owner_id, self.kind)
            count = max(1, (len(state["alive"]) + 24) // 25)
            self.page = (self.page + direction) % count
            await interaction.response.edit_message(content=f"참가자 목록 {self.page + 1}/{count} 페이지 · 선택 창 열기를 눌러 주세요.", view=self)
        except ValueError as error:
            await interaction.response.send_message(str(error), ephemeral=True)

    @discord.ui.button(label="이전")
    async def previous(self, interaction, button):
        await self.move(interaction, -1)

    @discord.ui.button(label="선택 창 열기", style=discord.ButtonStyle.primary)
    async def open_page(self, interaction, button):
        if self.vote_id is not None:
            try:
                state = load_night(interaction.guild_id)
                validate_vote(state, self.owner_id, self.vote_id)
                await interaction.response.send_modal(LiveVoteModal(state, self.owner_id, self.page))
            except ValueError as error:
                await interaction.response.send_message(str(error), ephemeral=True)
            return
        await open_action_modal(interaction, self.kind, self.page)

    @discord.ui.button(label="다음")
    async def next_page(self, interaction, button):
        await self.move(interaction, 1)


async def open_action_modal(interaction, kind, page=None):
    try:
        state = load_night(interaction.guild_id)
        validate_action(state, interaction.user.id, kind)
        if interaction.channel_id != load_room_ids(interaction.guild_id).get(kind):
            raise ValueError("해당 직업방에서 사용해 주세요.")
        if kind != "police" and len(state["alive"]) > 25 and page is None:
            await interaction.response.send_message("참가자가 많습니다. 페이지를 골라 선택 창을 열어 주세요.",
                                                    view=ActionPages(kind, interaction.user.id), ephemeral=True)
            return
        page = min(page or 0, (len(state["alive"]) - 1) // 25)
        await interaction.response.send_modal(ActionModal(state, kind, interaction.user.id, page))
    except (ValueError, sqlite3.Error) as error:
        await interaction.response.send_message(str(error) if isinstance(error, ValueError) else "게임 정보를 불러오지 못했습니다.", ephemeral=True)


class RoleActionView(discord.ui.View):
    def __init__(self, kind):
        super().__init__(timeout=None)
        styles = {"mafia": discord.ButtonStyle.danger, "doctor": discord.ButtonStyle.success, "police": discord.ButtonStyle.primary}
        button = discord.ui.Button(label=ACTION_LABELS[kind], style=styles[kind], custom_id=f"mafia:action:{kind}")
        async def callback(interaction):
            await open_action_modal(interaction, kind)
        button.callback = callback
        self.add_item(button)




def investigation_embed(entries, page):
    entry = entries[page]
    verdict = "마피아였습니다" if entry["is_mafia"] else "마피아가 아니었습니다"
    embed = discord.Embed(title="이 사람은.....", description=f"<@{entry['user_id']}>\n\n**{verdict}**", color=0x2979FF)
    embed.set_footer(text=f"{entry['name']} · {page + 1}/{len(entries)}")
    filename = investigation_filename(entry)
    embed.set_image(url=f"attachment://{filename}")
    return embed


def investigation_filename(entry):
    return "investigation-mafia-scene.png" if entry["is_mafia"] else "investigation-alley-officer-aiming.png"


def investigation_files(entry):
    return [discord.File(WAITING_IMAGE_PATH.parent / investigation_filename(entry))]


def report_connection():
    connection = sqlite3.connect(DB_PATH)
    connection.execute("CREATE TABLE IF NOT EXISTS investigation_reports (message_id INTEGER PRIMARY KEY, guild_id INTEGER, channel_id INTEGER, entries TEXT, page INTEGER)")
    connection.commit()
    return connection


async def send_investigation_report(channel, entries):
    if not entries:
        raise ValueError("조사 결과가 없습니다.")
    message = await channel.send(embed=investigation_embed(entries, 0), files=investigation_files(entries[0]),
        view=InvestigationResultView() if len(entries) > 1 else None,
        allowed_mentions=discord.AllowedMentions.none())
    with closing(report_connection()) as connection, connection:
        connection.execute("INSERT INTO investigation_reports VALUES (?, ?, ?, ?, ?)",
            (message.id, channel.guild.id, channel.id, json.dumps(entries), 0))
    return message


class InvestigationResultView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)

    async def turn_page(self, interaction, direction):
        if interaction.guild_id is None or interaction.message is None:
            await interaction.response.send_message("경찰방에서 사용해 주세요.", ephemeral=True)
            return
        await interaction.response.defer()
        async with lobby_locks.setdefault(interaction.guild_id, asyncio.Lock()):
            with closing(report_connection()) as connection:
                row = connection.execute("SELECT guild_id, channel_id, entries, page FROM investigation_reports WHERE message_id=?", (interaction.message.id,)).fetchone()
            if not row or row[0] != interaction.guild_id or row[1] != interaction.channel_id:
                await interaction.followup.send("조사 결과를 찾을 수 없습니다.", ephemeral=True)
                return
            if interaction.channel_id != load_room_ids(interaction.guild_id).get("police"):
                await interaction.followup.send("경찰방에서만 볼 수 있습니다.", ephemeral=True)
                return
            entries = json.loads(row[2])
            page = (row[3] + direction) % len(entries)
            await interaction.edit_original_response(embed=investigation_embed(entries, page), attachments=investigation_files(entries[page]), view=self)
            with closing(report_connection()) as connection, connection:
                connection.execute("UPDATE investigation_reports SET page=? WHERE message_id=?", (page, interaction.message.id))

    @discord.ui.button(label="◀", style=discord.ButtonStyle.secondary, custom_id="mafia:result:previous")
    async def previous(self, interaction, button):
        await self.turn_page(interaction, -1)

    @discord.ui.button(label="▶", style=discord.ButtonStyle.secondary, custom_id="mafia:result:next")
    async def next(self, interaction, button):
        await self.turn_page(interaction, 1)


SURVIVAL_IMAGES = ("survival-hospital-awakening.png", "survival-hospital-parody-v2.png")

EVENT_CARDS = {
    "밤": ("밤이 되었습니다", "event-night.png", 0x283456),
    "투표 사망": ("{target}이 투표로 사망했습니다", None, 0x751C25),
    "생존": ("{target} 님이 살아남았습니다", None, 0xA5D6A7),
    "사망": ("{target} 님이 사망하였습니다", "event-death.png", 0x751C25),
    "투표": ("투표를 지정해주세요", "event-vote-hands.png", 0xAF803E),
    "최후의 반론": ("최후의 반론", "event-final-defense-standing.png", 0x827380),
    "투표 종료": ("투표가 종료되었습니다", "event-night.png", 0x283456),
    "아침": ("아침이 밝았습니다", "event-morning.png", 0xE3B758),
}


def event_card(kind, target):
    title, filename, color = EVENT_CARDS[kind]
    embed = discord.Embed(color=color)
    if kind == "생존":
        filename = SURVIVAL_IMAGES[1] if randrange(100) < 3 else SURVIVAL_IMAGES[0]
    if kind in ("사망", "생존", "투표 사망"):
        embed.description = "**" + title.replace("{target}", target) + "**"
    else:
        embed.title = title
    files = []
    if filename:
        files.append(discord.File(WAITING_IMAGE_PATH.parent / filename, filename=filename))
        embed.set_image(url=f"attachment://{filename}")
    return embed, files


class BallotPreview(discord.ui.Modal, title="투표"):
    def __init__(self):
        super().__init__()
        self.pick = discord.ui.Select(options=[discord.SelectOption(label=f"예시 참가자 {i}", value=str(i)) for i in range(1, 4)])
        self.add_item(discord.ui.Label(text="투표할 참가자", component=self.pick))

    async def on_submit(self, interaction):
        await interaction.response.send_message(f"미리보기 · 예시 참가자 {self.pick.values[0]} 선택", ephemeral=True)


class BallotPreviewButton(discord.ui.View):
    @discord.ui.button(label="투표", style=discord.ButtonStyle.secondary)
    async def vote(self, interaction, button):
        await interaction.response.send_modal(BallotPreview())


@mafia_command(name="공지미리보기", description="게임 공지를 미리 봅니다.")
@app_commands.guild_only()
@app_commands.choices(종류=[app_commands.Choice(name=k, value=k) for k in EVENT_CARDS])
async def preview_event(interaction: discord.Interaction, 종류: str):
    embed, files = event_card(종류, interaction.user.mention)
    await interaction.response.send_message(embed=embed, files=files, ephemeral=True,
        view=BallotPreviewButton() if 종류 == "투표" else discord.utils.MISSING,
        allowed_mentions=discord.AllowedMentions.none())


CHAT_FLAGS = ("send_messages", "send_messages_in_threads", "create_public_threads", "create_private_threads")


def vote_leaders(state):
    counts = {}
    for voter, target in state.get("votes", {}).items():
        if int(voter) in state["alive"] and target in state["alive"]:
            counts[target] = counts.get(target, 0) + 1
    maximum = max(counts.values(), default=0)
    return sorted(uid for uid, count in counts.items() if count == maximum)


async def main_room(guild_id):
    channel_id = get_main_channel_id(guild_id)
    if channel_id is None:
        raise ValueError("먼저 메인방을 설정해 주세요.")
    channel = bot.get_channel(channel_id) or await bot.fetch_channel(channel_id)
    if not isinstance(channel, discord.TextChannel):
        raise ValueError("메인방을 찾지 못했습니다.")
    return channel


async def send_event(channel, kind, target="", *, day=None, **kwargs):
    embed, files = event_card(kind, target)
    if kind in ("아침", "밤"):
        prefix = f"{day}일차 " if kind == "아침" and day is not None else ""
        kwargs["content"] = f"# {prefix}{embed.title}"
        embed.title = None
    elif day is not None and kind in ("사망", "생존"):
        kwargs["content"] = f"# {day}일차"
    if kind == "최후의 반론":
        embed.description = f"{target}님의 최후의 반론입니다.\n이 시간에는 해당 참가자만 발언할 수 있습니다."
    try:
        return await channel.send(embed=embed, files=files, allowed_mentions=discord.AllowedMentions.none(), **kwargs)
    finally:
        for file in files:
            file.close()






def validate_vote(state, voter, vote_id=None):
    if state and state.get("test_mode"):
        require_test(state, voter)
    if not state or state["phase"] != "voting" or (vote_id and vote_id != state["vote_id"]):
        raise ValueError("현재 진행 중인 투표가 아닙니다.")
    if not state.get("test_mode") and state.get("deadline", float("inf")) - time.time() <= 0:
        raise ValueError("투표 시간이 끝났습니다.")
    if voter not in state["alive"]:
        raise ValueError("생존 참가자만 투표할 수 있습니다.")


class LiveVoteModal(discord.ui.Modal, title="투표"):
    def __init__(self, state, owner, page=0):
        super().__init__()
        self.owner, self.vote_id = owner, state["vote_id"]
        self.candidates = sorted(state["alive"])[page * 25:(page + 1) * 25]
        if not self.candidates:
            raise ValueError("생존자 명단이 변경되었습니다. 투표창을 다시 열어 주세요.")
        self.pick = discord.ui.Select(options=[
            discord.SelectOption(label=state["names"].get(str(uid), str(uid))[:100],
                                 value=str(uid), description=f"참가자 ID: {uid}",
                                 default=state["votes"].get(str(owner)) == uid)
            for uid in self.candidates
        ])
        self.add_item(discord.ui.Label(text="생존 참가자 한 명을 선택하세요", component=self.pick))

    async def on_submit(self, interaction):
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            async with lobby_locks.setdefault(interaction.guild_id, asyncio.Lock()):
                state = load_night(interaction.guild_id)
                validate_vote(state, interaction.user.id, self.vote_id)
                if interaction.user.id != self.owner:
                    raise ValueError("본인의 투표창만 사용할 수 있습니다.")
                target = int(self.pick.values[0])
                if target not in self.candidates or target not in state["alive"]:
                    raise ValueError("생존 참가자를 선택해 주세요.")
                state["votes"][str(self.owner)] = target
                save_night(interaction.guild_id, state)
            await interaction.followup.send(f"<@{target}>에게 투표했습니다. 종료 전에는 변경할 수 있습니다.", ephemeral=True, allowed_mentions=discord.AllowedMentions.none())
        except ValueError as error:
            await interaction.followup.send(str(error), ephemeral=True)


class LiveVoteView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(label="투표", style=discord.ButtonStyle.secondary, custom_id="mafia:live_vote")
    async def vote(self, interaction, button):
        try:
            state = load_night(interaction.guild_id)
            validate_vote(state, interaction.user.id)
            if interaction.channel_id != get_main_channel_id(interaction.guild_id) or interaction.message.id != state["vote_message_id"]:
                raise ValueError("현재 메인방의 투표 버튼을 사용해 주세요.")
            if len(state["alive"]) > 25:
                pages = math.ceil(len(state["alive"]) / 25)
                await interaction.response.send_message(
                    f"생존자 목록 1/{pages} 페이지 · 선택 창 열기를 눌러 주세요.",
                    view=ActionPages("vote", interaction.user.id, state["vote_id"]), ephemeral=True)
                return
            await interaction.response.send_modal(LiveVoteModal(state, interaction.user.id))
        except ValueError as error:
            await interaction.response.send_message(str(error), ephemeral=True)


async def restore_defense(channel, state):
    overwrites = channel.overwrites
    for item in state["defense_backup"]:
        target = channel.guild.get_role(item["id"]) if item["role"] else channel.guild.get_member(item["id"])
        if target is None and not item["role"]:
            try:
                target = await channel.guild.fetch_member(item["id"])
            except discord.NotFound:
                continue
        if target is None:
            continue
        overwrite = overwrites.get(target, discord.PermissionOverwrite())
        overwrite.update(**item["flags"])
        if overwrite.is_empty() and not item["existed"]:
            overwrites.pop(target, None)
        else:
            overwrites[target] = overwrite
    await channel.edit(overwrites=overwrites, reason="최후의 반론 종료: 채팅 권한 복구")








async def adjust_meeting(interaction, seconds):
    await interaction.response.defer(ephemeral=True)
    try:
        async with lobby_locks.setdefault(interaction.guild_id, asyncio.Lock()):
            state = load_night(interaction.guild_id)
            if not state or state["phase"] != "meeting":
                raise ValueError("회의 중에만 시간을 조절할 수 있습니다.")
            if interaction.channel_id != get_main_channel_id(interaction.guild_id) or interaction.user.id not in state["alive"]:
                raise ValueError("생존 참가자가 메인방에서 사용해 주세요.")
            now = time.time()
            if state["meeting_deadline"] - now <= 0:
                await start_vote_locked(interaction.guild_id, state)
                message = "회의 시간이 끝나 투표를 시작했습니다."
            else:
                state["meeting_deadline"] += seconds
                save_night(interaction.guild_id, state)
                remaining = state["meeting_deadline"] - time.time()
                if remaining <= 0:
                    await start_vote_locked(interaction.guild_id, state)
                    message = "회의 시간이 끝나 투표를 시작했습니다."
                else:
                    message = f"회의 시간을 {seconds:+d}초 조절했습니다. 남은 시간: {math.ceil(remaining)}초"
                    await interaction.channel.send(message)
        await interaction.followup.send(message, ephemeral=True)
    except (ValueError, discord.HTTPException) as error:
        await interaction.followup.send(str(error) if isinstance(error, ValueError) else "처리하지 못했습니다. 봇 권한을 확인해 주세요.", ephemeral=True)


@mafia_command(name="시간증가", description="회의를 30초 연장합니다.")
@app_commands.guild_only()
async def increase_time(interaction: discord.Interaction):
    await adjust_meeting(interaction, 30)


@mafia_command(name="시간감축", description="회의를 30초 단축합니다.")
@app_commands.guild_only()
async def decrease_time(interaction: discord.Interaction):
    await adjust_meeting(interaction, -30)


async def host_phase_action(interaction, action):
    await interaction.response.defer(ephemeral=True)
    try:
        await action(interaction.guild_id)
        async with lobby_locks.setdefault(interaction.guild_id, asyncio.Lock()):
            state = load_night(interaction.guild_id)
            if state and state.get("test_mode"):
                await refresh_test_panel(interaction.guild, state)
        await interaction.followup.send("처리했습니다.", ephemeral=True)
    except (ValueError, discord.HTTPException) as error:
        await interaction.followup.send(str(error) if isinstance(error, ValueError) else "처리하지 못했습니다. 봇 권한을 확인해 주세요.", ephemeral=True)


@mafia_command(name="투표종료", description="지목 투표를 마감합니다.")
@app_commands.guild_only()
@app_commands.check(mafia_admin_check)
async def close_vote(interaction: discord.Interaction):
    await host_phase_action(interaction, finish_vote)


@mafia_command(name="반론종료", description="최후의 반론을 마칩니다.")
@app_commands.guild_only()
@app_commands.check(mafia_admin_check)
async def close_defense(interaction: discord.Interaction):
    await host_phase_action(interaction, finish_defense)


def execution_verdict(state):
    votes = [choice for uid, choice in state.get("execution_votes", {}).items() if int(uid) in state["alive"]]
    return votes.count("yes") > votes.count("no")


async def start_execution_vote(channel, state):
    embed, files = event_card("투표", "")
    embed.title = "처형 찬반 투표"
    embed.description = f"<@{state['speaker_id']}>님의 처형에 찬성하시나요?\n찬성이 반대보다 많으면 처형됩니다."
    try:
        message = await channel.send(embed=embed, files=files, view=ExecutionVoteView(), allowed_mentions=discord.AllowedMentions.none())
    finally:
        for file in files:
            file.close()
    state.update(phase="execution_vote", execution_votes={}, execution_message_id=message.id)
    await set_game_access(channel.guild, state)
    state["deadline"] = time.time() + phase_seconds(state, "execution")
    save_night(channel.guild.id, state)


class ExecutionVoteView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)

    async def cast(self, interaction, choice):
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            async with lobby_locks.setdefault(interaction.guild_id, asyncio.Lock()):
                state = load_night(interaction.guild_id)
                if not state or state["phase"] != "execution_vote":
                    raise ValueError("처형 찬반 투표 시간이 아닙니다.")
                if state.get("test_mode"):
                    require_test(state, interaction.user.id)
                if not state.get("test_mode") and state.get("deadline", float("inf")) - time.time() <= 0:
                    raise ValueError("찬반 투표 시간이 끝났습니다.")
                if interaction.channel_id != get_main_channel_id(interaction.guild_id) or interaction.message.id != state["execution_message_id"]:
                    raise ValueError("현재 진행 중인 찬반 투표를 사용해 주세요.")
                if interaction.user.id not in state["alive"]:
                    raise ValueError("생존 참가자만 투표할 수 있습니다.")
                state["execution_votes"][str(interaction.user.id)] = choice
                save_night(interaction.guild_id, state)
            label = "찬성" if choice == "yes" else "반대"
            await interaction.followup.send(f"{label}으로 투표했습니다. 종료 전까지 변경할 수 있습니다.", ephemeral=True)
        except ValueError as error:
            await interaction.followup.send(str(error), ephemeral=True)

    @discord.ui.button(label="찬성", style=discord.ButtonStyle.danger, custom_id="mafia:execution:yes")
    async def yes(self, interaction, button):
        await self.cast(interaction, "yes")

    @discord.ui.button(label="반대", style=discord.ButtonStyle.secondary, custom_id="mafia:execution:no")
    async def no(self, interaction, button):
        await self.cast(interaction, "no")




@mafia_command(name="처형투표종료", description="처형 찬반 투표를 마감합니다.")
@app_commands.guild_only()
@app_commands.check(mafia_admin_check)
async def close_execution_vote(interaction: discord.Interaction):
    await host_phase_action(interaction, finish_execution_vote)


RECRUIT_SECONDS = 60
NIGHT_SECONDS = 90
MEETING_SECONDS = 180
VOTE_SECONDS = 60
DEFENSE_SECONDS = 30
EXECUTION_SECONDS = 30
RESULT_SECONDS = 30
MAFIA_TIMERS = {
    "recruit": ("참가자 모집", RECRUIT_SECONDS, 10),
    "night": ("밤", NIGHT_SECONDS, 10),
    "meeting": ("아침 토론", MEETING_SECONDS, 30),
    "vote": ("지목 투표", VOTE_SECONDS, 10),
    "defense": ("최후의 반론", DEFENSE_SECONDS, 5),
    "execution": ("찬반 투표", EXECUTION_SECONDS, 5),
}


def configured_timers(guild_id):
    read = getattr(bot, "mafia_timers", None)
    return read(guild_id) if read else {}


def phase_seconds(state, key):
    return state.get("timers", {}).get(key, MAFIA_TIMERS[key][1])


def timer_summary(timers):
    return " · ".join(f"{label} {timers.get(key, default)}초" for key, (label, default, _) in MAFIA_TIMERS.items())


def winner_of(state):
    if state.get("test_mode"):
        return None
    mafia = sum(state["assignments"].get(str(uid)) == "mafia" for uid in state["alive"])
    citizens = len(state["alive"]) - mafia
    if mafia == 0:
        return "시민"
    if mafia >= citizens:
        return "마피아"
    return None


def random_assignments(participants):
    players = list(dict.fromkeys(participants))
    rules = calculate_game_rules(len(players))
    random.SystemRandom().shuffle(players)
    roles = (["mafia"] * rules.mafia_count + ["police"] * rules.police_count
             + ["doctor"] * rules.doctor_count + ["citizen"] * rules.citizen_count)
    return {str(uid): role for uid, role in zip(players, roles)}


async def game_channels(guild):
    saved = load_room_ids(guild.id)
    channels = {channel.id: channel for channel in await guild.fetch_channels()}
    result = {}
    for kind in ("main", "mafia", "police", "doctor", "ghost"):
        channel = channels.get(saved.get(kind))
        if not isinstance(channel, discord.TextChannel):
            raise ValueError("게임방이 없어 진행할 수 없습니다. /세팅을 확인해 주세요.")
        result[kind] = channel
    return result


async def set_game_access(guild, state):
    if state.get("test_mode"):
        await set_test_access(guild, state)
        return
    rooms = await game_channels(guild)
    members = {}
    ghosts = {}
    active = state["phase"] not in ("idle", "ended", "resetting", "finished", "recruiting")
    if active:
        for uid in state.get("alive", []):
            try:
                members[uid] = guild.get_member(uid) or await guild.fetch_member(uid)
            except discord.NotFound:
                continue
        with closing(spectator_connection()) as connection:
            excluded = {row[0] for row in connection.execute("SELECT user_id FROM spectator_preferences WHERE guild_id=? AND opted_out=1", (guild.id,))}
        ghost_ids = {int(uid) for uid in state.get("ghosts", {})} | excluded
        for uid in ghost_ids - set(members):
            try:
                ghosts[uid] = guild.get_member(uid) or await guild.fetch_member(uid)
            except discord.NotFound:
                continue
    for kind, room in rooms.items():
        overwrites = {
            guild.default_role: discord.PermissionOverwrite(view_channel=kind == "main", send_messages=False,
                send_messages_in_threads=False, create_public_threads=False, create_private_threads=False,
                read_message_history=kind == "main"),
            guild.me: discord.PermissionOverwrite(view_channel=True, send_messages=True, read_message_history=True,
                embed_links=True, attach_files=True, manage_messages=True),
        }
        for uid, member in members.items():
            if kind == "main":
                can_talk = state["phase"] in ("meeting", "voting", "execution_vote") or (
                    state["phase"] == "defense" and uid == state.get("speaker_id"))
                overwrites[member] = discord.PermissionOverwrite(view_channel=True, send_messages=can_talk, read_message_history=True)
            elif state["assignments"].get(str(uid)) == kind:
                overwrites[member] = discord.PermissionOverwrite(view_channel=True, send_messages=True, read_message_history=True)
        for member in ghosts.values():
            overwrites[member] = discord.PermissionOverwrite(view_channel=kind in ("main", "ghost"),
                send_messages=kind == "ghost", read_message_history=kind in ("main", "ghost"),
                send_messages_in_threads=False, create_public_threads=False, create_private_threads=False)
        await room.edit(overwrites=overwrites, reason="마피아 게임 단계별 권한 갱신")
    await sync_game_voice(guild, state)


async def post_waiting(channel, note="게임 시작 대기 중"):
    embed = discord.Embed(title="마피아 42", description=note, color=0x4A0E16)
    files = []
    url = os.environ.get("MAFIA_WAITING_IMAGE_URL", "").strip()
    if url:
        embed.set_image(url=url)
    elif WAITING_IMAGE_PATH.is_file():
        embed.set_image(url="attachment://waiting-banner.png")
        files = [discord.File(WAITING_IMAGE_PATH, filename="waiting-banner.png")]
    try:
        message = await channel.send(embed=embed, files=files, view=StartGameView())
    finally:
        for file in files:
            file.close()
    save_lobby(channel.guild.id, channel.id, message.id, False, [])
    return message


class StartGameView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(label="게임시작", style=discord.ButtonStyle.success, custom_id="mafia:start")
    async def start(self, interaction, button):
        await start_game(interaction)


class MyRoleView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(label="내 직업 확인", style=discord.ButtonStyle.secondary, custom_id="mafia:my_role")
    async def show_role(self, interaction, button):
        state = load_night(interaction.guild_id)
        if state and state["phase"] not in INACTIVE_PHASES and (str(interaction.user.id) in state.get("ghosts", {}) or opted_out(interaction.guild_id, interaction.user.id)):
            await interaction.response.send_message("당신은 귀신(관전자)입니다.", ephemeral=True)
            return
        role = state.get("assignments", {}).get(str(interaction.user.id)) if state else None
        if not role or state["phase"] in ("idle", "ended", "resetting", "recruiting"):
            await interaction.response.send_message("진행 중인 게임의 참가자가 아닙니다.", ephemeral=True)
            return
        await interaction.response.send_message(f"당신은 **{ROLES[role].name}**입니다.", ephemeral=True)


async def start_game(interaction):
    if interaction.guild is None or not interaction.user.guild_permissions.manage_guild:
        await interaction.response.send_message("서버 관리 권한이 있는 관리자만 시작할 수 있습니다.", ephemeral=True)
        return
    await interaction.response.defer(ephemeral=True, thinking=True)
    async with lobby_locks.setdefault(interaction.guild_id, asyncio.Lock()):
        try:
            if game_stop_requested(interaction.guild_id):
                raise ValueError("강제종료 정리가 필요합니다. /강제종료 또는 /세팅을 먼저 완료해 주세요.")
            lobby = load_lobby(interaction.guild_id)
            state = load_night(interaction.guild_id)
            if state and state["phase"] not in ("idle", "ended"):
                raise ValueError("이미 모집 또는 게임이 진행 중입니다.")
            if not lobby or lobby[2] or interaction.message is None or interaction.message.id != lobby[1] or interaction.channel_id != lobby[0]:
                raise ValueError("최신 대기 임베드의 게임시작 버튼을 사용해 주세요.")
            rooms = await game_channels(interaction.guild)
            voice = interaction.guild.get_channel(load_room_ids(interaction.guild_id).get("voice"))
            if not isinstance(voice, discord.VoiceChannel) or not voice.permissions_for(interaction.guild.me).mute_members:
                raise ValueError("세팅한 음성방과 봇의 멤버 음소거 권한을 확인해 주세요.")
            for room in rooms.values():
                permissions = room.permissions_for(interaction.guild.me)
                if not all(getattr(permissions, name) for name in ("view_channel", "send_messages", "read_message_history", "embed_links", "attach_files", "manage_messages", "manage_roles")):
                    raise ValueError("봇의 채널 권한과 메시지 관리·역할 관리 권한을 확인해 주세요.")
            timers = configured_timers(interaction.guild_id)
            duration = timers.get("recruit", RECRUIT_SECONDS)
            deadline = time.time() + duration
            embed = recruitment_embed(interaction.message, [])
            embed.description += f"\n모집 마감: <t:{int(deadline)}:R>"
            await interaction.message.edit(embed=embed, view=RecruitmentView())
            save_lobby(interaction.guild_id, lobby[0], lobby[1], True, [])
            save_night(interaction.guild_id, {"phase": "recruiting", "deadline": deadline, "timers": timers, "id": uuid4().hex, "game_id": uuid4().hex})
            await interaction.followup.send(f"{duration}초 동안 참가자를 모집합니다. 마감 때 6명 이상이면 즉시 시작합니다.", ephemeral=True)
        except (ValueError, discord.HTTPException, sqlite3.Error) as error:
            await interaction.followup.send(str(error) if isinstance(error, ValueError) else "모집을 시작하지 못했습니다. 봇 권한을 확인해 주세요.", ephemeral=True)


async def finish_recruitment(guild_id):
    async with lobby_locks.setdefault(guild_id, asyncio.Lock()):
        state = load_night(guild_id)
        if not state or state["phase"] not in ("recruiting", "starting"):
            return
        channel = await main_room(guild_id)
        guild = channel.guild
        if state["phase"] == "recruiting":
            lobby = load_lobby(guild_id)
            participants, names, avatars, roster = [], {}, {}, {}
            for uid in lobby[3]:
                try:
                    member = guild.get_member(uid) or await guild.fetch_member(uid)
                except discord.NotFound:
                    continue
                if not member.bot and not opted_out(guild_id, uid):
                    participants.append(uid)
                    names[str(uid)] = member.display_name
                    avatars[str(uid)] = str(member.display_avatar.url)
                    roster[uid] = member
            save_lobby(guild_id, lobby[0], lobby[1], False, participants)
            try:
                message = await channel.fetch_message(lobby[1])
                await message.edit(view=None)
            except discord.NotFound:
                pass
            if len(participants) < MIN_PLAYERS:
                await post_waiting(channel, f"모집이 종료되었습니다. 참가자 {len(participants)}명으로 최소 6명이 되지 않아 시작하지 않았습니다.\n관리자는 다시 모집할 수 있습니다.")
                save_night(guild_id, {"phase": "idle"})
                return
            state.update(phase="starting", assignments=random_assignments(participants), alive=participants, names=names, avatars=avatars, ghosts={})
            await cache_board_avatars(guild_id, state["game_id"], roster)
            voice = channel.guild.get_channel(load_room_ids(guild_id).get("voice"))
            if isinstance(voice, discord.VoiceChannel):
                for member in voice.members:
                    if not member.bot and member.id not in participants:
                        state["ghosts"][str(member.id)] = "관전"
            save_night(guild_id, state)
        await start_night_locked(guild_id, state)


async def start_night_locked(guild_id, state, announcement=None):
    state.update(phase="night_preparing", id=uuid4().hex, mafia=[], kill_votes={}, kill_board=None, police=[], doctors={}, police_submitted=False, morning_results_posted=False)
    state.pop("defense_backup", None)
    state["night_announcement"] = announcement
    save_night(guild_id, state)
    await complete_night_start_locked(guild_id, state)


async def complete_night_start_locked(guild_id, state):
    channel = await main_room(guild_id)
    await set_game_access(channel.guild, state)
    notice = state.get("night_announcement")
    if notice:
        if notice[0] == "투표 사망":
            notice_message = await send_event(channel, "투표 사망", f"<@{notice[1]}>")
        else:
            await channel.send(notice[1])
            notice_message = await send_event(channel, "밤")
    else:
        notice_message = await send_event(channel, "밤", view=MyRoleView())
    state["night_message_id"] = notice_message.id
    state["night_heading"] = "" if notice and notice[0] == "투표 사망" else "# 밤이 되었습니다"
    state.update(phase="night", deadline=time.time() + phase_seconds(state, "night"))
    save_night(guild_id, state)


async def finish_night(guild_id):
    async with lobby_locks.setdefault(guild_id, asyncio.Lock()):
        state = load_night(guild_id)
        if not state or state["phase"] not in ("night", "dawn"):
            return
        if state["phase"] == "night":
            actions = NightActions(rules_for_state(state),
                {int(k): v for k, v in state["assignments"].items()}, set(state["alive"]), resolve_kills(state),
                {int(k): v for k, v in state["doctors"].items()})
            result = actions.resolve()
            state["treatment_targets"] = sorted(result.saved | result.treated_without_attack)
            state["result"] = {"killed": sorted(result.killed), "saved": sorted(result.saved), "treated_without_attack": sorted(result.treated_without_attack)}
            for uid in result.killed:
                mark_ghost(state, uid, "밤 사망")
            state.update(phase="dawn", announced=[], day=state.get("day", 1) + 1)
            save_night(guild_id, state)
        channel = await main_room(guild_id)
        await set_game_access(channel.guild, state)
        events = [("사망", uid) for uid in state["result"]["killed"]] + [("생존", uid) for uid in state["result"]["saved"]]
        if not events:
            events.append(("아침", 0))
        for kind, uid in events:
            key = f"{kind}:{uid}"
            if key not in state["announced"]:
                await send_event(channel, kind, f"<@{uid}>", day=state.get("day", 2) if not state["announced"] else None)
                state["announced"].append(key)
                save_night(guild_id, state)
        state["morning_results_posted"] = True
        save_night(guild_id, state)
        winner = winner_of(state)
        if winner:
            await end_game_locked(guild_id, state, winner)
        else:
            await start_meeting_locked(guild_id, state)


async def start_meeting_locked(guild_id, state):
    channel = await main_room(guild_id)
    state["phase"] = "meeting_preparing"
    save_night(guild_id, state)
    if not state.get("morning_results_posted"):
        await send_event(channel, "아침", day=state.get("day", 2))
        state["morning_results_posted"] = True
        save_night(guild_id, state)
    state["phase"] = "meeting"
    await set_game_access(channel.guild, state)
    state["meeting_deadline"] = time.time() + phase_seconds(state, "meeting")
    save_night(guild_id, state)
    message = await channel.send(phase_status(state))
    state["meeting_message_id"] = message.id
    save_night(guild_id, state)


async def start_meeting(guild_id):
    async with lobby_locks.setdefault(guild_id, asyncio.Lock()):
        state = load_night(guild_id)
        if not state or state["phase"] != "day":
            raise ValueError("아침에만 회의를 시작할 수 있습니다.")
        await start_meeting_locked(guild_id, state)


async def start_vote_locked(guild_id, state):
    channel = await main_room(guild_id)
    state["phase"] = "vote_preparing"
    save_night(guild_id, state)
    message = await send_event(channel, "투표", view=LiveVoteView())
    state.update(phase="voting", votes={}, vote_id=uuid4().hex, vote_message_id=message.id)
    await set_game_access(channel.guild, state)
    state["deadline"] = time.time() + phase_seconds(state, "vote")
    save_night(guild_id, state)


async def finish_vote(guild_id):
    async with lobby_locks.setdefault(guild_id, asyncio.Lock()):
        state = load_night(guild_id)
        if not state or state["phase"] not in ("voting", "defense_preparing"):
            return
        channel = await main_room(guild_id)
        if state["phase"] == "voting":
            leaders = vote_leaders(state)
            if len(leaders) != 1:
                await start_night_locked(guild_id, state, ("동률", "동률 또는 유효한 투표가 없어 처형 없이 밤으로 넘어갑니다."))
                return
            state.update(phase="defense_preparing", speaker_id=leaders[0])
            save_night(guild_id, state)
        message = await send_event(channel, "최후의 반론", f"<@{state['speaker_id']}>")
        state["defense_message_id"] = message.id
        state["phase"] = "defense"
        await set_game_access(channel.guild, state)
        state["deadline"] = time.time() + phase_seconds(state, "defense")
        save_night(guild_id, state)


async def finish_defense(guild_id):
    async with lobby_locks.setdefault(guild_id, asyncio.Lock()):
        state = load_night(guild_id)
        if not state or state["phase"] not in ("defense", "execution_preparing"):
            return
        channel = await main_room(guild_id)
        state["phase"] = "execution_preparing"
        save_night(guild_id, state)
        await start_execution_vote(channel, state)


async def finish_execution_vote(guild_id):
    async with lobby_locks.setdefault(guild_id, asyncio.Lock()):
        state = load_night(guild_id)
        if not state or state["phase"] not in ("execution_vote", "execution_result"):
            return
        channel = await main_room(guild_id)
        if state["phase"] == "execution_vote":
            state["executed"] = execution_verdict(state)
            if state["executed"]:
                mark_ghost(state, state["speaker_id"], "투표 사망")
            state["phase"] = "execution_result"
            save_night(guild_id, state)
        winner = winner_of(state)
        if winner:
            if state["executed"]:
                await send_event(channel, "투표 사망", f"<@{state['speaker_id']}>")
            await end_game_locked(guild_id, state, winner)
        elif state["executed"]:
            await start_night_locked(guild_id, state, ("투표 사망", state["speaker_id"]))
        else:
            await start_night_locked(guild_id, state, ("부결", "처형이 부결되어 밤으로 넘어갑니다."))


RESULT_ICONS = {"mafia": "🔫", "police": "🚓", "doctor": "💉", "citizen": "👤"}


def result_cards(state, winner):
    players = sorted(state["assignments"].items(), key=lambda item: list(ROLES).index(item[1]))
    lines = [f"<@{uid}> ─ {RESULT_ICONS.get(role, '❔')} | **{ROLES[role].name}**"
             for uid, role in players]
    pages = max(1, math.ceil(len(lines) / 25))
    for page in range(pages):
        card = discord.Embed(
            title=f"🏆 {winner} 승리!",
            description="\n".join(lines[page * 25:(page + 1) * 25]),
            color=0xB71C1C if winner == "마피아" else 0x3498DB,
        )
        footer = f"참가자 {len(lines)}명  ·  {RESULT_SECONDS}초 후 대기 화면으로 돌아갑니다"
        if pages > 1:
            footer = f"{page + 1}/{pages}  ·  {footer}"
        card.set_footer(text=footer)
        yield card


def victory_rows(guild_id, state):
    players = sorted(state["assignments"].items(), key=lambda item: list(ROLES).index(item[1]))
    with closing(checklist_connection()) as connection:
        photos = dict(connection.execute("SELECT uid, photo FROM mafia_portraits WHERE guild_id=? AND game_id=?",
                                         (guild_id, state.get("game_id"))))
    return [(role, ROLES[role].name, state.get("names", {}).get(uid, uid), photos.get(int(uid))) for uid, role in players]


async def send_victory(channel, guild_id, state, winner):
    try:
        from mafia_board import render_victory
        rows = victory_rows(guild_id, state)
        pages = math.ceil(len(rows) / 9)
        for page in range(state.get("result_pages_sent", 0), pages):
            group = rows[page*9:page*9+9]
            image = await asyncio.to_thread(render_victory, winner, group, page, pages)
            summary = " · ".join(f"{name} - {label}" for _, label, name, _ in group)
            with closing(discord.File(image, filename=f"victory-{page+1}.png", description=f"{winner} 승리! {summary}"[:1024])) as file:
                await channel.send(file=file)
            state["result_pages_sent"] = page + 1
            save_night(guild_id, state)
    except (ImportError, OSError, ValueError, sqlite3.Error, discord.HTTPException):
        logging.exception("승리 이미지 전송 실패, 결과표로 대체합니다.")
        for card in result_cards(state, winner):
            await channel.send(embed=card, allowed_mentions=discord.AllowedMentions.none())


async def end_game_locked(guild_id, state, winner):
    channel = await main_room(guild_id)
    state.update(phase="ending", winner=winner)
    save_night(guild_id, state)
    await set_game_access(channel.guild, {"phase": "finished"})
    await send_victory(channel, guild_id, state, winner)
    state.update(phase="finished", deadline=time.time() + RESULT_SECONDS)
    save_night(guild_id, state)


async def reset_game_locked(guild_id, state):
    state["phase"] = "resetting"
    save_night(guild_id, state)
    channel = await main_room(guild_id)
    await set_game_access(channel.guild, state)
    rooms = await game_channels(channel.guild)
    for room in rooms.values():
        await room.purge(limit=None, reason="마피아 게임 종료 후 대화 초기화")
    for kind in ("mafia", "police", "doctor"):
        await update_role_room_embed(rooms[kind], kind)
    await post_ghost_intro(rooms["ghost"])
    await post_waiting(rooms["main"])
    with closing(report_connection()) as connection, connection:
        connection.execute("DELETE FROM investigation_reports WHERE guild_id=?", (guild_id,))
    clear_checklists(guild_id)
    save_night(guild_id, {"phase": "idle"})


async def tick_game(guild_id):
    if game_stop_requested(guild_id):
        return
    state = load_night(guild_id)
    if not state:
        return
    if state.get("test_mode"):
        if state.get("test_access_pending") and not state.get("test_ending"):
            async with lobby_locks.setdefault(guild_id, asyncio.Lock()):
                state = load_night(guild_id)
                if state and state.get("test_mode") and not state.get("test_ending"):
                    channel = await main_room(guild_id)
                    await set_test_access(channel.guild, state)
        return
    if state.get("ghost_access_pending") and state["phase"] not in INACTIVE_PHASES:
        async with lobby_locks.setdefault(guild_id, asyncio.Lock()):
            state = load_night(guild_id)
            if state and state.get("ghost_access_pending") and state["phase"] not in INACTIVE_PHASES:
                await reconcile_ghosts_locked(guild_id, state)
        state = load_night(guild_id)
    phase = state["phase"]
    if phase in ("idle", "ended"):
        return
    deadline = state.get("meeting_deadline") if phase == "meeting" else state.get("deadline")
    timed = {"recruiting", "night", "meeting", "voting", "defense", "execution_vote", "finished"}
    if phase in timed and deadline is not None and deadline - time.time() > 0:
        return
    if phase in ("recruiting", "starting"):
        await finish_recruitment(guild_id)
    elif phase in ("night", "dawn"):
        await finish_night(guild_id)
    elif phase in ("voting", "defense_preparing"):
        await finish_vote(guild_id)
    elif phase in ("defense", "execution_preparing"):
        await finish_defense(guild_id)
    elif phase in ("execution_vote", "execution_result"):
        await finish_execution_vote(guild_id)
    else:
        async with lobby_locks.setdefault(guild_id, asyncio.Lock()):
            state = load_night(guild_id)
            if not state or state["phase"] != phase:
                return
            if phase in ("meeting", "vote_preparing"):
                if phase == "meeting" and state["meeting_deadline"] - time.time() > 0:
                    return
                await start_vote_locked(guild_id, state)
            elif phase == "night_preparing":
                await complete_night_start_locked(guild_id, state)
            elif phase == "meeting_preparing":
                await start_meeting_locked(guild_id, state)
            elif phase == "ending":
                await end_game_locked(guild_id, state, state["winner"])
            elif phase in ("finished", "resetting"):
                await reset_game_locked(guild_id, state)


STATUS_PHASES = {
    "night": ("밤", "night_message_id"),
    "meeting": ("회의", "meeting_message_id"),
    "voting": ("지목 투표", "vote_message_id"),
    "defense": ("최후의 반론", "defense_message_id"),
    "execution_vote": ("처형 찬반", "execution_message_id"),
}


def phase_status(state):
    phase = state["phase"]
    label = STATUS_PHASES[phase][0]
    alive = set(state["alive"])
    rows = []
    if phase in ("voting", "execution_vote"):
        execution = phase == "execution_vote"
        counts = {"yes": 0, "no": 0} if execution else {}
        for voter, choice in state.get("execution_votes" if execution else "votes", {}).items():
            if int(voter) in alive and choice in (counts if execution else alive):
                counts[choice] = counts.get(choice, 0) + 1
        total = sum(counts.values())
        label += f" · {total}/{len(alive)}명 참여"
        if execution:
            yes = round(10 * counts["yes"] / total) if total else 0
            bars = [("찬성", counts["yes"], yes), ("반대", counts["no"], 10 - yes if total else 0)]
        else:
            bars = [(f"<@{uid}>", count, max(1, round(10 * count / len(alive))))
                    for uid, count in sorted(counts.items(), key=lambda item: (-item[1], item[0]))]
        for name, count, filled in bars[:30]:
            rows.append(f"{name}  `{'█' * filled}{'░' * (10 - filled)}` {count}표")
        if len(bars) > 30:
            rows.append(f"외 {len(bars) - 30}명")
    line = f"**{label}**"
    if not state.get("test_mode"):
        end = math.ceil(state["meeting_deadline" if phase == "meeting" else "deadline"])
        line += f"  ⏱ <t:{end}:R> 종료 · <t:{end}:T>"
    if phase == "night" and state.get("night_heading"):
        line = state["night_heading"] + "\n" + line
    return "\n".join([line, *rows])


async def status_clock(guild_id):
    previous = None
    while not bot.is_closed():
        try:
            state = load_night(guild_id) or {}
            phase = state.get("phase")
            if phase in STATUS_PHASES and not state.get("test_ending") and not game_stop_requested(guild_id):
                mid = state.get(STATUS_PHASES[phase][1])
                if mid and (not state.get("test_mode") or phase in ("voting", "execution_vote")):
                    content = phase_status(state)
                    if previous != (mid, content):
                        channel = await main_room(guild_id)
                        try:
                            await channel.get_partial_message(mid).edit(content=content, allowed_mentions=discord.AllowedMentions.none())
                        except (discord.NotFound, discord.Forbidden):
                            pass
                        previous = (mid, content)
        except Exception:
            logging.exception("마피아 진행 표시 갱신 실패: %s", guild_id)
            await asyncio.sleep(4)
        await asyncio.sleep(1)


async def guild_clock(guild_id):
    display = asyncio.create_task(status_clock(guild_id))
    try:
        await run_game_clock(guild_id)
    finally:
        display.cancel()
        await asyncio.gather(display, return_exceptions=True)


async def run_game_clock(guild_id):
    while not bot.is_closed():
        try:
            await tick_game(guild_id)
        except Exception:
            logging.exception("마피아 자동 진행 실패: %s", guild_id)
        await asyncio.sleep(1)


async def meeting_clock():
    await bot.wait_until_ready()
    tasks = {}
    bot.game_tasks = tasks
    try:
        while not bot.is_closed():
            for guild in bot.guilds:
                if game_stop_requested(guild.id):
                    continue
                if guild.id not in tasks or tasks[guild.id].done():
                    tasks[guild.id] = asyncio.create_task(guild_clock(guild.id))
            for guild_id in set(tasks) - {guild.id for guild in bot.guilds}:
                tasks.pop(guild_id).cancel()
            await asyncio.sleep(1)
    finally:
        for task in tasks.values():
            task.cancel()


CHECKLIST_ROLES = {"mafia": "마피아", "police": "경찰", "doctor": "의사"}
CHECKLIST_PAGE_SIZE = 4
CHECKLIST_ICONS = {"mafia": "🔫", "police": "🚓", "doctor": "💉"}


def checklist_connection():
    connection = sqlite3.connect(DB_PATH)
    connection.execute("CREATE TABLE IF NOT EXISTS mafia_portraits (guild_id INTEGER, game_id TEXT, uid INTEGER, photo BLOB, PRIMARY KEY(guild_id,game_id,uid))")
    connection.execute("CREATE TABLE IF NOT EXISTS personal_checklists (guild_id INTEGER NOT NULL, game_id TEXT NOT NULL, owner_id INTEGER NOT NULL, target_id INTEGER NOT NULL, suspicion TEXT NOT NULL, PRIMARY KEY (guild_id, game_id, owner_id, target_id))")
    connection.commit()
    return connection


def checklist_state(guild_id, owner_id, game_id=None):
    state = load_night(guild_id)
    if not state or state["phase"] in ("idle", "ended", "recruiting", "finished", "ending", "resetting") or str(owner_id) not in state.get("assignments", {}):
        raise ValueError("진행 중인 게임의 참가자만 체크리스트를 사용할 수 있습니다.")
    if game_id is not None and state.get("game_id") != game_id:
        raise ValueError("이전 게임의 체크리스트입니다. /체크리스트로 다시 열어 주세요.")
    if not state.get("game_id"):
        state["game_id"] = uuid4().hex
        save_night(guild_id, state)
    return state


def read_checklist(guild_id, game_id, owner_id):
    with closing(checklist_connection()) as connection:
        return dict(connection.execute("SELECT target_id, suspicion FROM personal_checklists WHERE guild_id=? AND game_id=? AND owner_id=?", (guild_id, game_id, owner_id)).fetchall())


def write_checklist(guild_id, game_id, owner_id, target_id, suspicion):
    if suspicion not in (*CHECKLIST_ROLES, "clear"):
        raise ValueError("선택할 수 없는 직업입니다.")
    with closing(checklist_connection()) as connection, connection:
        if suspicion == "clear":
            connection.execute("DELETE FROM personal_checklists WHERE guild_id=? AND game_id=? AND owner_id=? AND target_id=?", (guild_id, game_id, owner_id, target_id))
        else:
            connection.execute("INSERT INTO personal_checklists VALUES (?, ?, ?, ?, ?) ON CONFLICT(guild_id, game_id, owner_id, target_id) DO UPDATE SET suspicion=excluded.suspicion", (guild_id, game_id, owner_id, target_id, suspicion))


def clear_checklists(guild_id):
    with closing(checklist_connection()) as connection, connection:
        connection.execute("DELETE FROM mafia_portraits WHERE guild_id=?", (guild_id,))
        connection.execute("DELETE FROM personal_checklists WHERE guild_id=?", (guild_id,))


async def cache_board_avatars(guild_id, game_id, members):
    members = {uid: m for uid, m in members.items() if isinstance(m.display_avatar, discord.Asset)}
    if not members:
        return
    limit = asyncio.Semaphore(8)
    async def read(uid, member):
        async with limit:
            try:
                asset = member.display_avatar.with_static_format("png").with_size(256)
                return uid, await asyncio.wait_for(asset.read(), timeout=4)
            except (discord.HTTPException, OSError, asyncio.TimeoutError):
                pass
            return uid, None
    portraits = await asyncio.gather(*(read(uid, member) for uid, member in members.items()))
    with closing(checklist_connection()) as connection, connection:
        connection.executemany("INSERT OR REPLACE INTO mafia_portraits VALUES (?,?,?,?)",
                               [(guild_id, game_id, uid, data) for uid, data in portraits if data])


def board_rows(guild_id, owner_id, state, page):
    game_id = state["game_id"]
    players = sorted(int(uid) for uid in state["assignments"])
    pages = max(1, math.ceil(len(players) / 9))
    page = min(max(page, 0), pages - 1)
    choices = read_checklist(guild_id, game_id, owner_id)
    rows = []
    with closing(checklist_connection()) as connection:
        for uid in players[page*9:page*9+9]:
            photo = connection.execute("SELECT photo FROM mafia_portraits WHERE guild_id=? AND game_id=? AND uid=?",
                                       (guild_id, game_id, uid)).fetchone()
            reason = None if uid in state["alive"] else state.get("ghosts", {}).get(str(uid), "귀신")
            rows.append((state["names"].get(str(uid), str(uid)), photo[0] if photo else None, choices.get(uid), reason))
    return rows, page, pages


class BoardView(discord.ui.View):
    def __init__(self, owner, game_id, page, pages):
        super().__init__(timeout=900)
        for label, target in (("◀", page-1), (f"{page+1}/{pages}", page), ("▶", page+1)):
            button = discord.ui.Button(label=label, style=discord.ButtonStyle.secondary, disabled=not 0 <= target < pages)
            async def turn(interaction, selected=target):
                if interaction.user.id != owner:
                    return await interaction.response.send_message("본인의 현황판을 열어 주세요.", ephemeral=True)
                await show_board(interaction, game_id, selected, True)
            button.callback = turn
            self.add_item(button)


async def show_board(interaction, game_id=None, page=0, editing=False):
    await interaction.response.defer(ephemeral=True, thinking=not editing)
    guild_id, owner = interaction.guild_id, interaction.user.id
    try:
        from mafia_board import render_board
        state = checklist_state(guild_id, owner, game_id)
        rows, page, pages = board_rows(guild_id, owner, state, page)
        image = await asyncio.to_thread(render_board, rows)
        checklist_state(guild_id, owner, state["game_id"])
        view = BoardView(owner, state["game_id"], page, pages)
        with closing(discord.File(image, filename="survivors.png")) as file:
            await interaction.edit_original_response(attachments=[file], view=view)
    except (ValueError, sqlite3.Error, OSError, discord.HTTPException) as error:
        await interaction.followup.send(str(error) if isinstance(error, ValueError) else "현황판을 열지 못했습니다. 다시 시도해 주세요.", ephemeral=True)


@mafia_command(name="생존자현황", description="내 체크리스트가 반영된 현황을 봅니다.")
@app_commands.guild_only()
async def open_board(interaction: discord.Interaction):
    await show_board(interaction)


class ChecklistModal(discord.ui.Modal):
    def __init__(self, guild_id, owner_id, state, page=0):
        players = sorted(int(uid) for uid in state["assignments"])
        self.pages = max(1, (len(players) + 4) // 5)
        self.page = min(max(page, 0), self.pages - 1)
        super().__init__(title=f"체크리스트 · {self.page + 1}/{self.pages}", timeout=900)
        self.guild_id, self.owner_id, self.game_id = guild_id, owner_id, state["game_id"]
        self.selections = {}
        records = read_checklist(guild_id, self.game_id, owner_id)
        for uid in players[self.page * 5:(self.page + 1) * 5]:
            current = records.get(uid, "clear")
            options = [discord.SelectOption(label=label, value=value, emoji=CHECKLIST_ICONS.get(value, "❓"), default=current == value)
                       for value, label in (("clear", "미지정"), *CHECKLIST_ROLES.items())]
            select = discord.ui.Select(options=options, min_values=1, max_values=1)
            name = state.get("names", {}).get(str(uid), str(uid))
            status = " · 사망" if uid not in state["alive"] else ""
            self.add_item(discord.ui.Label(text=f"{name[:35]}{status}", component=select))
            self.selections[uid] = select

    async def on_submit(self, interaction):
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            if interaction.guild_id != self.guild_id or interaction.user.id != self.owner_id:
                raise ValueError("본인의 체크리스트만 저장할 수 있습니다.")
            async with lobby_locks.setdefault(self.guild_id, asyncio.Lock()):
                state = checklist_state(self.guild_id, self.owner_id, self.game_id)
                choices = {}
                for uid, select in self.selections.items():
                    if str(uid) not in state["assignments"] or len(select.values) != 1 or select.values[0] not in (*CHECKLIST_ROLES, "clear"):
                        raise ValueError("선택 내용을 확인해 주세요.")
                    choices[uid] = select.values[0]
                with closing(checklist_connection()) as connection, connection:
                    for uid, choice in choices.items():
                        if choice == "clear":
                            connection.execute("DELETE FROM personal_checklists WHERE guild_id=? AND game_id=? AND owner_id=? AND target_id=?", (self.guild_id, self.game_id, self.owner_id, uid))
                        else:
                            connection.execute("INSERT INTO personal_checklists VALUES (?, ?, ?, ?, ?) ON CONFLICT(guild_id, game_id, owner_id, target_id) DO UPDATE SET suspicion=excluded.suspicion", (self.guild_id, self.game_id, self.owner_id, uid, choice))
                await interaction.followup.send("체크리스트를 저장했습니다.", ephemeral=True,
                    view=ChecklistPages(self.guild_id, self.owner_id, self.game_id, self.page, self.pages))
        except (ValueError, sqlite3.Error) as error:
            await interaction.followup.send(str(error) if isinstance(error, ValueError) else "저장하지 못했습니다. 다시 시도해 주세요.", ephemeral=True)


class ChecklistPages(discord.ui.View):
    @discord.ui.button(label="생존자 현황", style=discord.ButtonStyle.primary)
    async def board(self, interaction, button):
        if interaction.user.id != self.owner_id or interaction.guild_id != self.guild_id:
            return await interaction.response.send_message("본인의 현황판을 열어 주세요.", ephemeral=True)
        await show_board(interaction, self.game_id, self.page * 5 // 9)

    def __init__(self, guild_id, owner_id, game_id, page, pages):
        super().__init__(timeout=900)
        self.guild_id, self.owner_id, self.game_id = guild_id, owner_id, game_id
        for label, target in (("◀", page - 1), ("다시 열기", page), ("▶", page + 1)):
            button = discord.ui.Button(label=label, style=discord.ButtonStyle.secondary, disabled=not 0 <= target < pages)
            async def open_page(interaction, selected=target):
                try:
                    if interaction.guild_id != self.guild_id or interaction.user.id != self.owner_id:
                        raise ValueError("본인의 체크리스트만 열 수 있습니다.")
                    state = checklist_state(self.guild_id, self.owner_id, self.game_id)
                    await interaction.response.send_modal(ChecklistModal(self.guild_id, self.owner_id, state, selected))
                except ValueError as error:
                    await interaction.response.send_message(str(error), ephemeral=True)
            button.callback = open_page
            self.add_item(button)


async def send_mafia_guide(interaction: discord.Interaction, filename: str, description: str, content=None):
    with closing(discord.File(ASSET_DIR / filename, description=description)) as guide:
        await interaction.response.send_message(content=content, file=guide, ephemeral=True)


@mafia_command(name="규칙설명", description="게임 진행과 승리 조건을 확인합니다.")
@app_commands.guild_only()
async def show_mafia_rules(interaction: discord.Interaction):
    state = load_night(interaction.guild_id) or {}
    active = state.get("phase", "idle") not in ("idle", "finished") and not state.get("test_mode")
    timers = state.get("timers", {}) if active else configured_timers(interaction.guild_id)
    title = "이번 게임" if active else "다음 게임"
    await send_mafia_guide(
        interaction, "guide-rules.jpg",
        "60초간 6명 이상 모집 후 직업을 무작위로 배정합니다. 밤 90초, 토론 3분, 지목 투표 60초. "
        "최다 득표자가 한 명이면 반론 30초 후 찬반 투표 30초 동안 찬성이 더 많을 때만 처형합니다. "
        "마피아가 전멸하면 시민 팀이, 마피아가 나머지 생존자 수 이상이면 마피아가 승리합니다.",
        content=f"**{title} 시간 설정** (그림은 기본값)\n{timer_summary(timers)}" if timers else None,
    )


ROLE_GUIDES = (
    ("mafia", "마피아는 밤마다 살해할 대상을 고릅니다."),
    ("police", "경찰은 밤마다 마피아 여부를 조사합니다."),
    ("doctor", "의사는 매일 밤 한 명을 보호합니다."),
    ("citizen", "시민은 토론과 투표로 마피아를 찾습니다."),
)
GUIDE_SLOTS = 4


def render_role_guide(page):
    from io import BytesIO
    from PIL import Image

    with Image.open(ASSET_DIR / "guide-roles.jpg") as base:
        board = base.convert("RGB")
    descriptions = []
    for slot in range(GUIDE_SLOTS):
        index = page * GUIDE_SLOTS + slot
        if index < len(ROLE_GUIDES):
            key, description = ROLE_GUIDES[index]
            descriptions.append(description)
        else:
            key = "unknown-right" if slot % 2 else "unknown-left"
        with Image.open(ASSET_DIR / "guide" / f"{key}.png") as card:
            board.paste(card, (78, 226 + slot * 283), card)
    output = BytesIO()
    board.save(output, "JPEG", quality=94, subsampling=0)
    output.seek(0)
    return output, " ".join(descriptions) or "아직 공개된 직업이 없습니다."


class RoleGuidePages(discord.ui.View):
    def __init__(self, page):
        super().__init__(timeout=900)
        pages = max(2, (len(ROLE_GUIDES) + GUIDE_SLOTS - 1) // GUIDE_SLOTS)
        self.page = page
        self.previous_page.disabled = page == 0
        self.counter.label = f"{page + 1} / {pages}"
        self.next_page.disabled = page == pages - 1
        for arrow in (self.previous_page, self.next_page):
            arrow.style = discord.ButtonStyle.secondary if arrow.disabled else discord.ButtonStyle.primary

    @discord.ui.button(emoji="◀", style=discord.ButtonStyle.secondary)
    async def previous_page(self, interaction, button):
        await send_role_guide(interaction, self.page - 1)

    @discord.ui.button(label="페이지", disabled=True, style=discord.ButtonStyle.secondary)
    async def counter(self, interaction, button):
        pass

    @discord.ui.button(emoji="▶", style=discord.ButtonStyle.secondary)
    async def next_page(self, interaction, button):
        await send_role_guide(interaction, self.page + 1)


async def send_role_guide(interaction, page):
    await interaction.response.defer(ephemeral=True, thinking=interaction.type == discord.InteractionType.application_command)
    try:
        image, description = await asyncio.to_thread(render_role_guide, page)
        with closing(discord.File(image, filename=f"roles-{page + 1}.jpg", description=description)) as file:
            await interaction.edit_original_response(attachments=[file], view=RoleGuidePages(page))
    except OSError:
        await interaction.followup.send("직업판을 불러오지 못했습니다.", ephemeral=True)


@mafia_command(name="직업설명", description="직업별 능력을 확인합니다.")
@app_commands.guild_only()
async def show_mafia_roles(interaction: discord.Interaction):
    await send_role_guide(interaction, 0)


@mafia_command(name="체크리스트", description="참가자별 의심 직업을 기록합니다.")
@app_commands.guild_only()
@app_commands.describe(페이지="참가자 5명씩 표시합니다. 기본값은 1페이지입니다.")
async def open_checklist(interaction: discord.Interaction, 페이지: app_commands.Range[int, 1] = 1):
    try:
        state = checklist_state(interaction.guild_id, interaction.user.id)
        await interaction.response.send_modal(ChecklistModal(interaction.guild_id, interaction.user.id, state, 페이지 - 1))
    except (ValueError, sqlite3.Error) as error:
        await interaction.response.send_message(str(error) if isinstance(error, ValueError) else "체크리스트를 열지 못했습니다.", ephemeral=True)


def game_stop_requested(guild_id, value=None):
    with closing(sqlite3.connect(DB_PATH)) as connection, connection:
        connection.execute("CREATE TABLE IF NOT EXISTS emergency_stops (guild_id INTEGER PRIMARY KEY)")
        if value is True:
            connection.execute("INSERT OR IGNORE INTO emergency_stops VALUES (?)", (guild_id,))
        elif value is False:
            connection.execute("DELETE FROM emergency_stops WHERE guild_id=?", (guild_id,))
        return connection.execute("SELECT 1 FROM emergency_stops WHERE guild_id=?", (guild_id,)).fetchone() is not None


@mafia_command(name="조사결과띄우기", description="최근 조사 결과를 경찰방에 다시 올립니다.")
@app_commands.guild_only()
@app_commands.check(mafia_admin_check)
async def repost_investigation(interaction: discord.Interaction):
    await interaction.response.defer(ephemeral=True, thinking=True)
    try:
        async with lobby_locks.setdefault(interaction.guild_id, asyncio.Lock()):
            state = load_night(interaction.guild_id)
            if not state or state["phase"] in ("idle", "ended", "recruiting", "resetting", "stopped", "finished", "ending") or game_stop_requested(interaction.guild_id):
                raise ValueError("진행 중인 게임의 조사 결과가 없습니다.")
            entries = state.get("latest_investigation", {}).get("entries")
            if not entries and state.get("police_submitted") and state.get("police"):
                entries = [{"user_id": uid, "name": state["names"].get(str(uid), str(uid)), "is_mafia": state["assignments"].get(str(uid)) == "mafia"} for uid in state["police"]]
            if not entries:
                raise ValueError("아직 확정된 조사 결과가 없습니다.")
            channel_id = load_room_ids(interaction.guild_id).get("police")
            if channel_id is None:
                raise ValueError("경찰방이 설정되지 않았습니다.")
            channel = interaction.guild.get_channel(channel_id) or await interaction.guild.fetch_channel(channel_id)
            if not isinstance(channel, discord.TextChannel):
                raise ValueError("경찰방을 찾을 수 없습니다.")
            await send_investigation_report(channel, entries)
        await interaction.followup.send("확정된 조사 결과를 경찰방에 다시 띄웠습니다.", ephemeral=True)
    except (ValueError, discord.HTTPException, sqlite3.Error, OSError) as error:
        await interaction.followup.send(str(error) if isinstance(error, ValueError) else "결과를 보내지 못했습니다. 경찰방 권한과 이미지 파일을 확인한 뒤 다시 실행해 주세요.", ephemeral=True)


@mafia_command(name="강제종료", description="게임을 중단하고 방을 초기화합니다.")
@app_commands.guild_only()
@app_commands.check(mafia_admin_check)
async def force_end_game(interaction: discord.Interaction):
    await interaction.response.defer(ephemeral=True, thinking=True)
    guild_id = interaction.guild_id
    if (load_night(guild_id) or {}).get("test_mode"):
        if interaction.user.id != bot.owner_id:
            await interaction.followup.send("임시 테스트는 도화 소유자만 종료할 수 있습니다.", ephemeral=True)
            return
        await stop_test_response(interaction)
        return
    try:
        game_stop_requested(guild_id, True)
        task = getattr(bot, "game_tasks", {}).get(guild_id)
        if task and not task.done():
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
        async with lobby_locks.setdefault(guild_id, asyncio.Lock()):
            save_night(guild_id, {"phase": "stopped"})
            lobby = load_lobby(guild_id)
            if lobby:
                save_lobby(guild_id, lobby[0], lobby[1], False, [])
            channels = {channel.id: channel for channel in await interaction.guild.fetch_channels()}
            saved = load_room_ids(guild_id)
            errors = []
            for kind in ("main", "mafia", "police", "doctor", "ghost"):
                room = channels.get(saved.get(kind))
                if not isinstance(room, discord.TextChannel):
                    continue
                try:
                    await room.edit(overwrites={
                        interaction.guild.default_role: discord.PermissionOverwrite(view_channel=kind == "main", send_messages=False,
                            send_messages_in_threads=False, create_public_threads=False, create_private_threads=False),
                        interaction.guild.me: discord.PermissionOverwrite(view_channel=True, send_messages=True, read_message_history=True,
                            embed_links=True, attach_files=True, manage_messages=True),
                    }, reason="관리자 강제종료")
                    await room.purge(limit=None, reason="관리자 강제종료 후 초기화")
                    if kind == "main":
                        await post_waiting(room, "관리자가 게임을 종료했습니다. 게임 시작 대기 중")
                    elif kind == "ghost":
                        await post_ghost_intro(room)
                    else:
                        await update_role_room_embed(room, kind)
                except (discord.HTTPException, OSError, sqlite3.Error):
                    errors.append(kind)
                    logging.exception("강제종료 정리 실패: %s / %s", guild_id, kind)
            clear_checklists(guild_id)
            await restore_ghost_mutes(interaction.guild)
            with closing(report_connection()) as connection, connection:
                connection.execute("DELETE FROM investigation_reports WHERE guild_id=?", (guild_id,))
            if errors:
                await interaction.followup.send("게임은 중단했습니다. 일부 방을 정리하지 못해 중단 상태를 유지합니다. 봇 권한을 확인한 뒤 /강제종료를 다시 실행해 주세요.", ephemeral=True)
                return
            save_night(guild_id, {"phase": "idle"})
            game_stop_requested(guild_id, False)
        await interaction.followup.send("게임을 강제종료하고 남아 있는 게임방을 초기화했습니다. 삭제된 방이 있다면 /세팅으로 다시 준비해 주세요.", ephemeral=True)
    except (discord.HTTPException, sqlite3.Error, OSError):
        logging.exception("강제종료 중 오류: %s", guild_id)
        await interaction.followup.send("강제종료 처리 중 오류가 발생했습니다. 권한을 확인한 뒤 다시 실행해 주세요. 저장된 중단 요청은 자동 진행을 차단합니다.", ephemeral=True)


SPECTATOR_SUFFIX = " (관전자)"
INACTIVE_PHASES = {"idle", "ended", "recruiting", "ending", "finished", "resetting", "stopped"}


def spectator_connection():
    connection = sqlite3.connect(DB_PATH)
    connection.execute("CREATE TABLE IF NOT EXISTS spectator_preferences (guild_id INTEGER NOT NULL, user_id INTEGER NOT NULL, opted_out INTEGER NOT NULL, original_nick TEXT, applied_nick TEXT, PRIMARY KEY (guild_id, user_id))")
    connection.commit()
    return connection


def spectator_preference(guild_id, user_id):
    with closing(spectator_connection()) as connection:
        return connection.execute("SELECT opted_out, original_nick, applied_nick FROM spectator_preferences WHERE guild_id=? AND user_id=?", (guild_id, user_id)).fetchone()


def opted_out(guild_id, user_id):
    preference = spectator_preference(guild_id, user_id)
    return bool(preference and preference[0])


def save_spectator_choice(member, enabled):
    previous = spectator_preference(member.guild.id, member.id)
    original = previous[1] if previous and (previous[0] or previous[2]) else member.nick
    if enabled:
        base = member.nick or member.global_name or member.name
        if base.endswith(SPECTATOR_SUFFIX):
            base = base[:-len(SPECTATOR_SUFFIX)]
        applied = base[:32 - len(SPECTATOR_SUFFIX)] + SPECTATOR_SUFFIX
    else:
        applied = previous[2] if previous else None
    with closing(spectator_connection()) as connection, connection:
        connection.execute("INSERT INTO spectator_preferences VALUES (?, ?, ?, ?, ?) ON CONFLICT(guild_id, user_id) DO UPDATE SET opted_out=excluded.opted_out, original_nick=excluded.original_nick, applied_nick=excluded.applied_nick", (member.guild.id, member.id, int(enabled), original, applied))


async def sync_spectator_nickname(member):
    preference = spectator_preference(member.guild.id, member.id)
    if not preference:
        return True
    enabled, original, applied = preference
    if enabled:
        target = applied
    elif applied and member.nick == applied:
        target = original
    elif member.nick and member.nick.endswith(SPECTATOR_SUFFIX):
        target = member.nick[:-len(SPECTATOR_SUFFIX)] or None
    else:
        target = member.nick
    try:
        if member.nick != target:
            await member.edit(nick=target, reason="마피아 불참 설정 변경")
    except discord.HTTPException:
        return False
    if not enabled:
        with closing(spectator_connection()) as connection, connection:
            connection.execute("UPDATE spectator_preferences SET original_nick=NULL, applied_nick=NULL WHERE guild_id=? AND user_id=?", (member.guild.id, member.id))
    return True


def mark_ghost(state, user_id, reason):
    ghosts = state.setdefault("ghosts", {})
    ghosts.setdefault(str(user_id), reason)
    state["alive"] = [uid for uid in state.get("alive", []) if uid != user_id]
    state["mafia"] = [uid for uid in state.get("mafia", []) if uid != user_id]
    if "kill_votes" in state:
        state["kill_votes"].pop(str(user_id), None)
        for choices in state["kill_votes"].values():
            if user_id in choices:
                choices.remove(user_id)
    state["doctors"] = {uid: target for uid, target in state.get("doctors", {}).items() if int(uid) != user_id and target != user_id}
    state["votes"] = {uid: target for uid, target in state.get("votes", {}).items() if int(uid) != user_id and target != user_id}
    state.get("execution_votes", {}).pop(str(user_id), None)


async def reconcile_ghosts_locked(guild_id, state):
    channel = await main_room(guild_id)
    await set_game_access(channel.guild, state)
    winner = winner_of(state)
    if winner:
        await end_game_locked(guild_id, state, winner)
    elif state["phase"] in ("defense", "defense_preparing", "execution_vote", "execution_preparing") and state.get("speaker_id") not in state["alive"]:
        await start_night_locked(guild_id, state, ("귀신", "최후의 반론 대상자가 귀신이 되어 처형 없이 밤으로 넘어갑니다."))
    state["ghost_access_pending"] = False
    save_night(guild_id, state)


async def make_member_ghost_locked(member, state, reason):
    mark_ghost(state, member.id, reason)
    state.setdefault("names", {})[str(member.id)] = member.display_name
    state["ghost_access_pending"] = True
    save_night(member.guild.id, state)
    await reconcile_ghosts_locked(member.guild.id, state)


async def remove_recruit_locked(guild_id, user_id):
    lobby = load_lobby(guild_id)
    if not lobby or not lobby[2] or user_id not in lobby[3]:
        return
    participants = [uid for uid in lobby[3] if uid != user_id]
    save_lobby(guild_id, lobby[0], lobby[1], True, participants)
    channel = await main_room(guild_id)
    message = await channel.fetch_message(lobby[1])
    state = load_night(guild_id)
    embed = recruitment_embed(message, participants)
    if state and state.get("deadline"):
        embed.description += f"\n모집 마감: <t:{int(state['deadline'])}:R>"
    await message.edit(embed=embed, view=RecruitmentView())


async def change_spectator_choice(interaction, enabled):
    await interaction.response.defer(ephemeral=True, thinking=True)
    guild_id = interaction.guild_id
    try:
        async with lobby_locks.setdefault(guild_id, asyncio.Lock()):
            test_state = load_night(guild_id)
            if test_state and test_state.get("test_mode"):
                require_test(test_state, interaction.user.id)
                uid = interaction.user.id
                if enabled:
                    mark_ghost(test_state, uid, "테스트 불참")
                else:
                    if uid not in test_state["alive"]:
                        test_state["alive"].append(uid)
                    test_state["ghosts"].pop(str(uid), None)
                test_state["test_access_pending"] = True
                save_night(guild_id, test_state)
                await set_test_access(interaction.guild, test_state)
                await interaction.followup.send("이번 테스트의 참가 상태를 변경했습니다. 영구 불참 설정과 실제 닉네임은 바꾸지 않습니다.", ephemeral=True)
                return
            save_spectator_choice(interaction.user, enabled)
            state = load_night(guild_id)
            nickname_ok = await sync_spectator_nickname(interaction.user)
            active = state and state["phase"] not in INACTIVE_PHASES and not game_stop_requested(guild_id)
            if enabled:
                await remove_recruit_locked(guild_id, interaction.user.id)
            if active and (enabled or interaction.user.id not in state.get("alive", [])):
                await make_member_ghost_locked(interaction.user, state, "불참" if enabled else "중도참여")
            if enabled:
                message = "불참을 설정했습니다. /중참을 사용하기 전까지 다음 게임에서도 관전자로 유지됩니다."
            elif active and interaction.user.id not in state.get("alive", []):
                message = "영구 불참을 해제했습니다. 이번 판은 귀신으로 관전하고 다음 판부터 참가할 수 있습니다."
            else:
                message = "불참을 해제했습니다. 모집 중에는 게임참가 버튼으로 신청해 주세요."
            if not nickname_ok:
                message += "\n참가 설정은 저장했지만 닉네임을 바꾸지 못했습니다. 봇의 닉네임 관리 권한과 역할 순서를 확인해 주세요. 서버 소유자의 닉네임은 봇이 변경할 수 없습니다."
        await interaction.followup.send(message, ephemeral=True)
    except (discord.HTTPException, sqlite3.Error, OSError, ValueError):
        logging.exception("관전자 설정 처리 실패: %s", guild_id)
        await interaction.followup.send("설정 처리 중 오류가 발생했습니다. 저장된 불참 여부는 유지됩니다. 닉네임·채널 권한을 확인하고 다시 시도해 주세요.", ephemeral=True)


@mafia_command(name="불참", description="계속 관전자로 참여합니다.")
@app_commands.guild_only()
async def opt_out_game(interaction: discord.Interaction):
    await change_spectator_choice(interaction, True)


@mafia_command(name="중참", description="불참을 해제하고 이번 판은 관전합니다.")
@app_commands.guild_only()
async def opt_in_game(interaction: discord.Interaction):
    await change_spectator_choice(interaction, False)


async def on_voice_state_update(member, before, after):
    if member.bot:
        return
    voice_id = load_room_ids(member.guild.id).get("voice")
    before_id = before.channel.id if before.channel else None
    after_id = after.channel.id if after.channel else None
    if voice_id is None or voice_id not in (before_id, after_id):
        if after_id is not None:
            try:
                await set_owned_mute(member, False)
            except discord.HTTPException:
                logging.exception("게임 음소거 복구 실패: %s", member.id)
        return
    if before_id == after_id and (before.mute == after.mute or after.mute):
        return
    snapshot = load_night(member.guild.id)
    if snapshot and snapshot.get("test_mode"):
        if member.id in snapshot.get("test_members", []):
            async with lobby_locks.setdefault(member.guild.id, asyncio.Lock()):
                await sync_member_voice(member, load_night(member.guild.id))
        return
    game_id = snapshot.get("game_id") if snapshot else None
    try:
        async with lobby_locks.setdefault(member.guild.id, asyncio.Lock()):
            if after_id == voice_id:
                await sync_spectator_nickname(member)
            state = load_night(member.guild.id)
            if not state or state["phase"] in INACTIVE_PHASES or game_stop_requested(member.guild.id):
                await restore_ghost_mutes(member.guild, member)
                return
            if state.get("game_id") != game_id:
                return
            if before_id == voice_id and after_id != voice_id and member.id in state.get("alive", []):
                await make_member_ghost_locked(member, state, "음성방 이탈")
            elif after_id == voice_id and (member.id not in state.get("alive", []) or opted_out(member.guild.id, member.id)):
                await make_member_ghost_locked(member, state, "불참" if opted_out(member.guild.id, member.id) else "중도참여")
            await sync_member_voice(member, state)
    except (discord.HTTPException, sqlite3.Error, OSError, ValueError):
        logging.exception("음성방 귀신 전환 처리 실패: %s / %s", member.guild.id, member.id)


async def post_ghost_intro(room):
    await room.send(embed=discord.Embed(title="귀신방", description="직업방의 대화 기록이 표시됩니다.", color=0x777777))


def voice_mute_connection():
    connection = sqlite3.connect(DB_PATH)
    connection.execute("CREATE TABLE IF NOT EXISTS game_voice_mutes (guild_id INTEGER NOT NULL, user_id INTEGER NOT NULL, PRIMARY KEY (guild_id, user_id))")
    connection.commit()
    return connection


async def set_owned_mute(member, muted):
    voice = member.voice
    if voice is None or voice.channel is None:
        return
    with closing(voice_mute_connection()) as connection:
        owned = connection.execute("SELECT 1 FROM game_voice_mutes WHERE guild_id=? AND user_id=?", (member.guild.id, member.id)).fetchone()
    if muted:
        if not voice.mute:
            with closing(voice_mute_connection()) as connection, connection:
                connection.execute("INSERT OR IGNORE INTO game_voice_mutes VALUES (?, ?)", (member.guild.id, member.id))
            await member.edit(mute=True, reason="마피아 게임 발언 제한")
    elif owned:
        if voice.mute:
            await member.edit(mute=False, reason="마피아 게임 발언 제한 해제")
        with closing(voice_mute_connection()) as connection, connection:
            connection.execute("DELETE FROM game_voice_mutes WHERE guild_id=? AND user_id=?", (member.guild.id, member.id))


async def restore_ghost_mutes(guild, member=None):
    if member is not None:
        await set_owned_mute(member, False)
        return
    with closing(voice_mute_connection()) as connection:
        user_ids = [row[0] for row in connection.execute("SELECT user_id FROM game_voice_mutes WHERE guild_id=?", (guild.id,))]
    for uid in user_ids:
        target = guild.get_member(uid)
        if target is not None:
            await set_owned_mute(target, False)


async def sync_member_voice(member, state):
    voice_id = load_room_ids(member.guild.id).get("voice")
    if not member.voice or not member.voice.channel:
        return
    if state and state.get("test_mode"):
        if member.id in state.get("test_members", []):
            await set_owned_mute(member, False)
        return
    active = state and state["phase"] not in INACTIVE_PHASES and not game_stop_requested(member.guild.id)
    muted = False
    if active and member.voice.channel.id == voice_id and not member.bot:
        phase = state["phase"]
        muted = member.id not in state.get("alive", []) or opted_out(member.guild.id, member.id)
        muted = muted or phase in ("starting", "night_preparing", "night", "dawn", "defense_preparing", "execution_preparing")
        muted = muted or (phase == "defense" and member.id != state.get("speaker_id"))
    await set_owned_mute(member, muted)


async def sync_game_voice(guild, state):
    voice = guild.get_channel(load_room_ids(guild.id).get("voice"))
    if isinstance(voice, discord.VoiceChannel):
        for member in voice.members:
            await sync_member_voice(member, state)
    if state["phase"] in INACTIVE_PHASES:
        await restore_ghost_mutes(guild)


async def on_message(message):
    if message.guild is None or message.author.bot or message.webhook_id:
        return
    guild_id = message.guild.id
    saved = load_room_ids(guild_id)
    kind = next((kind for kind in ("mafia", "police", "doctor") if saved.get(kind) == message.channel.id), None)
    if kind is None:
        return
    snapshot = load_night(guild_id)
    if not snapshot or snapshot["phase"] in INACTIVE_PHASES:
        return
    async with lobby_locks.setdefault(guild_id, asyncio.Lock()):
        state = load_night(guild_id)
        if not state or state.get("game_id") != snapshot.get("game_id") or state["phase"] in INACTIVE_PHASES or game_stop_requested(guild_id):
            return
        room = message.guild.get_channel(saved.get("ghost"))
        if not isinstance(room, discord.TextChannel):
            return
        colors = {"mafia": 0xE53935, "police": 0x3498DB, "doctor": 0x66BB6A}
        content = message.content
        if message.attachments:
            content += "\n" + "\n".join(attachment.url for attachment in message.attachments)
        content = content or "(텍스트 없는 메시지)"
        try:
            for start in range(0, len(content), 3800):
                embed = discord.Embed(description=f"<@{message.author.id}>\n{content[start:start + 3800]}", color=colors[kind], timestamp=message.created_at)
                embed.set_author(name=message.author.display_name, icon_url=message.author.display_avatar.url)
                embed.set_footer(text=f"{ROLES[kind].name}방")
                await room.send(embed=embed, allowed_mentions=discord.AllowedMentions.none())
        except discord.HTTPException:
            logging.exception("귀신방 대화 전달 실패: %s / %s", guild_id, message.id)


class MafiaFeature:
    def __init__(self, client):
        self.client = client
        self.task = None

    async def setup(self):
        initialize_lobbies()
        for view in (StartGameView(), MyRoleView(), ExecutionVoteView(), LiveVoteView(), RecruitmentView(), InvestigationResultView(), TestControlView()):
            self.client.add_view(view)
        for kind in ("mafia", "police", "doctor"):
            self.client.add_view(RoleActionView(kind))
        if self.task is None or self.task.done():
            self.task = asyncio.create_task(meeting_clock())

    async def close(self):
        tasks = list(getattr(self.client, "game_tasks", {}).values())
        if self.task is not None:
            tasks.append(self.task)
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self.task = None

    async def voice_update(self, member, before, after):
        await on_voice_state_update(member, before, after)

    async def message(self, message):
        await on_message(message)

    def protects_channel(self, guild_id, channel_id):
        rooms = load_room_ids(guild_id)
        kinds = ("main", "mafia", "police", "doctor", "ghost")
        if (load_night(guild_id) or {}).get("test_mode"):
            kinds += ("category", "voice")
        return channel_id in {rooms.get(kind) for kind in kinds}

    def test_admin(self, interaction):
        return test_admin(load_night(interaction.guild_id), interaction.user.id) if interaction.guild_id else False

    async def command_check(self, interaction):
        state = load_night(interaction.guild_id) if interaction.guild_id else None
        if state and state.get("test_mode") and interaction.user.id not in state.get("test_members", []):
            await interaction.response.send_message("임시 테스트 중입니다. 등록된 테스터만 사용할 수 있습니다.", ephemeral=True)
            return False
        return True


def register(client):
    global bot
    if bot is not None and bot is not client:
        raise RuntimeError("마피아 기능은 하나의 도화 클라이언트에만 등록할 수 있습니다.")
    bot = client
    for command in MAFIA_COMMANDS.values():
        existing = client.tree.get_command(command.name)
        if existing is not None and existing is not command:
            raise RuntimeError(f"명령어 이름 충돌: /{command.name}")
        if existing is None:
            client.tree.add_command(command)
    return MafiaFeature(client)



def test_admin(state, user_id):
    return bool(state and state.get("test_mode") and not state.get("test_ending") and user_id in state.get("test_members", []) and state.get("assignments", {}).get(str(user_id)) == "tester")


def rules_for_state(state):
    count = len(state["assignments"])
    return calculate_game_rules(max(MIN_PLAYERS, count) if state.get("test_mode") else count)


def tester_ids(guild_id, user_id=None, add=None):
    with closing(sqlite3.connect(DB_PATH)) as connection, connection:
        connection.execute("CREATE TABLE IF NOT EXISTS mafia_testers (guild_id INTEGER, user_id INTEGER, PRIMARY KEY(guild_id,user_id))")
        if user_id is not None:
            if add:
                connection.execute("INSERT OR IGNORE INTO mafia_testers VALUES (?,?)", (guild_id,user_id))
            else:
                connection.execute("DELETE FROM mafia_testers WHERE guild_id=? AND user_id=?", (guild_id,user_id))
        return {row[0] for row in connection.execute("SELECT user_id FROM mafia_testers WHERE guild_id=?", (guild_id,))}


def require_test(state, user_id, session=None, control=False):
    if not state or not state.get("test_mode") or state.get("test_ending") or (session and state.get("game_id") != session):
        raise ValueError("현재 임시 테스트의 패널을 사용해 주세요.")
    if user_id not in state.get("test_members", []):
        raise ValueError("등록된 테스터만 사용할 수 있습니다.")
    if control and user_id != bot.owner_id and not test_admin(state,user_id):
        raise ValueError("도화 소유자 또는 테스터 역할만 시점을 변경할 수 있습니다.")


async def test_channels(guild):
    rooms = await game_channels(guild)
    saved = load_room_ids(guild.id)
    for kind in ("category", "voice"):
        if saved.get(kind) is None:
            raise ValueError("먼저 /세팅으로 게임방과 음성방을 지정해 주세요.")
        channel = guild.get_channel(saved.get(kind)) or await guild.fetch_channel(saved[kind])
        rooms[kind] = channel
    return rooms


def snapshot_overwrites(rooms):
    return {str(room.id): [{"id": target.id, "role": isinstance(target, discord.Role),
        "allow": overwrite.pair()[0].value, "deny": overwrite.pair()[1].value}
        for target, overwrite in room.overwrites.items()] for room in rooms.values()}


async def set_test_access(guild, state):
    rooms = await test_channels(guild)
    members = {}
    for uid in state["test_members"]:
        try:
            members[uid] = guild.get_member(uid) or await guild.fetch_member(uid)
        except discord.NotFound:
            continue
    for kind, room in rooms.items():
        overwrites = {
            guild.default_role: discord.PermissionOverwrite(view_channel=False, connect=False if kind == "voice" else None),
            guild.me: discord.PermissionOverwrite(view_channel=True, send_messages=True, read_message_history=True,
                connect=True, mute_members=True, manage_messages=True, embed_links=True, attach_files=True),
        }
        for uid, member in members.items():
            role = state["assignments"].get(str(uid), "tester")
            alive = uid in state["alive"]
            visible = kind in ("main", "category", "voice") or role == "tester" or (alive and kind == role) or (not alive and kind == "ghost")
            talk = visible and (kind != "main" or role == "tester" or (alive and (state["phase"] in ("meeting", "voting", "execution_vote") or (state["phase"] == "defense" and uid == state.get("speaker_id")))))
            overwrites[member] = discord.PermissionOverwrite(view_channel=visible, read_message_history=visible,
                send_messages=talk, connect=visible if kind == "voice" else None,
                create_public_threads=False, create_private_threads=False, send_messages_in_threads=False)
        await room.edit(overwrites=overwrites, reason="마피아 임시 테스트 전용 접근")
    await sync_game_voice(guild, state)
    state["test_access_pending"] = False
    save_night(guild.id, state)


async def refresh_test_panel(guild, state):
    channel = await main_room(guild.id)
    names = {"meeting":"아침", "night":"밤", "voting":"투표", "defense":"최후의 발언", "execution_vote":"찬반 투표"}
    embed = discord.Embed(title="임시테스트중", description=f"현재 시점: **{names.get(state['phase'], state['phase'])}**\n참가자: {len(state['test_members'])}명 · 자동 진행과 승리 판정 중지", color=0xF1C40F)
    embed.set_footer(text="역할에서 테스터를 선택하면 모든 게임방과 테스트 기능을 사용할 수 있습니다.")
    message_id = state.get("test_panel_id")
    if not message_id:
        lobby = load_lobby(guild.id)
        message_id = lobby[1] if lobby else None
    try:
        message = await channel.fetch_message(message_id) if message_id else None
    except discord.NotFound:
        message = None
    if message:
        if message.embeds and message.embeds[0].image.url:
            embed.set_image(url=message.embeds[0].image.url)
        await message.edit(embed=embed, view=TestControlView())
    else:
        message = await channel.send(embed=embed, view=TestControlView())
    state["test_panel_id"] = message.id
    save_night(guild.id,state)


async def owner_only(interaction):
    if interaction.guild_id is not None and interaction.user.id == bot.owner_id:
        return True
    await interaction.response.send_message("도화 소유자만 서버에서 사용할 수 있습니다.", ephemeral=True)
    return False


@mafia_command(name="테스트시작", description="소유자가 테스트를 시작합니다.")
@app_commands.guild_only()
async def start_test(interaction: discord.Interaction):
    if not await owner_only(interaction):
        return
    await interaction.response.defer(ephemeral=True, thinking=True)
    try:
        async with lobby_locks.setdefault(interaction.guild_id, asyncio.Lock()):
            current = load_night(interaction.guild_id)
            if current and (current.get("test_mode") or current["phase"] not in ("idle", "ended")):
                raise ValueError("진행 중인 게임 또는 테스트를 먼저 종료해 주세요.")
            if game_stop_requested(interaction.guild_id):
                raise ValueError("중단된 게임의 정리를 먼저 완료해 주세요.")
            rooms = await test_channels(interaction.guild)
            members = {interaction.user.id:interaction.user}
            for uid in tester_ids(interaction.guild_id):
                try:
                    member = interaction.guild.get_member(uid) or await interaction.guild.fetch_member(uid)
                    if not member.bot:
                        members[uid] = member
                except discord.NotFound:
                    continue
            state = {"test_mode":True, "test_members":list(members), "test_access_pending":True,
                "test_overwrites":snapshot_overwrites(rooms), "phase":"meeting", "game_id":uuid4().hex,
                "id":uuid4().hex, "assignments":{str(uid):"tester" for uid in members}, "alive":list(members),
                "names":{str(uid):m.display_name for uid,m in members.items()}, "ghosts":{}, "mafia":[], "police":[], "doctors":{},
                "votes":{}, "execution_votes":{}, "meeting_deadline":time.time()+MEETING_SECONDS}
            save_night(interaction.guild_id,state)
            await cache_board_avatars(interaction.guild_id, state["game_id"], members)
            await set_test_access(interaction.guild,state)
            await refresh_test_panel(interaction.guild,state)
        await interaction.followup.send("임시 테스트를 시작했습니다. 메인 패널에서 시점과 역할을 선택하세요. 종료: /테스트종료", ephemeral=True)
    except (ValueError, discord.HTTPException, sqlite3.Error, OSError) as error:
        await interaction.followup.send(str(error) if isinstance(error,ValueError) else "테스트 준비에 실패했습니다. 봇 권한을 확인하세요. 저장된 테스트는 /테스트종료로 정리할 수 있습니다.", ephemeral=True)


async def stop_test_locked(guild, state):
    state["test_ending"] = True
    save_night(guild.id,state)
    channels = {c.id:c for c in await guild.fetch_channels()}
    saved = load_room_ids(guild.id)
    for kind in ("main","mafia","police","doctor","ghost"):
        room = channels.get(saved.get(kind))
        if room:
            await room.purge(limit=None, reason="마피아 임시 테스트 종료")
            if kind == "main":
                await post_waiting(room)
            elif kind == "ghost":
                await post_ghost_intro(room)
            else:
                await update_role_room_embed(room,kind)
    await restore_ghost_mutes(guild)
    for cid, entries in state["test_overwrites"].items():
        room = channels.get(int(cid))
        if room is None:
            continue
        overwrites = {}
        for entry in entries:
            target = guild.get_role(entry["id"]) if entry["role"] else guild.get_member(entry["id"])
            if target is None and not entry["role"]:
                try:
                    target = await guild.fetch_member(entry["id"])
                except discord.NotFound:
                    continue
            if target is not None:
                overwrites[target] = discord.PermissionOverwrite.from_pair(discord.Permissions(entry["allow"]),discord.Permissions(entry["deny"]))
        await room.edit(overwrites=overwrites,reason="임시 테스트 전 채널 권한 복원")
    clear_checklists(guild.id)
    with closing(report_connection()) as connection, connection:
        connection.execute("DELETE FROM investigation_reports WHERE guild_id=?", (guild.id,))
    save_night(guild.id,{"phase":"idle"})


async def stop_test_response(interaction):
    try:
        async with lobby_locks.setdefault(interaction.guild_id,asyncio.Lock()):
            state = load_night(interaction.guild_id)
            if not state or not state.get("test_mode"):
                raise ValueError("진행 중인 임시 테스트가 없습니다.")
            await stop_test_locked(interaction.guild,state)
        await interaction.followup.send("테스트를 종료하고 대화·음소거·채널 권한을 정리했습니다.",ephemeral=True)
    except (ValueError, discord.HTTPException, sqlite3.Error, OSError) as error:
        await interaction.followup.send(str(error) if isinstance(error,ValueError) else "정리를 완료하지 못했습니다. 권한을 확인한 뒤 /테스트종료를 다시 실행하세요.",ephemeral=True)


@mafia_command(name="테스트종료", description="소유자가 테스트를 종료합니다.")
@app_commands.guild_only()
async def stop_test(interaction: discord.Interaction):
    if not await owner_only(interaction):
        return
    await interaction.response.defer(ephemeral=True,thinking=True)
    await stop_test_response(interaction)


@mafia_command(name="부활", description="테스트 참가자를 부활시킵니다.")
@app_commands.guild_only()
@app_commands.describe(유저="부활시킬 테스트 참가자")
async def revive_test_player(interaction: discord.Interaction, 유저: discord.Member):
    await interaction.response.defer(ephemeral=True, thinking=True)
    try:
        async with lobby_locks.setdefault(interaction.guild_id, asyncio.Lock()):
            state = load_night(interaction.guild_id)
            require_test(state, interaction.user.id)
            if interaction.user.id != bot.owner_id and not test_admin(state, interaction.user.id):
                raise ValueError("도화 소유자 또는 테스터 역할만 부활시킬 수 있습니다.")
            uid = 유저.id
            if 유저.bot or uid not in state["test_members"] or str(uid) not in state["assignments"]:
                raise ValueError("현재 테스트에 참가 중인 유저를 선택해 주세요.")
            was_alive = uid in state["alive"]
            if not was_alive:
                state["alive"].append(uid)
            state.setdefault("ghosts", {}).pop(str(uid), None)
            state["test_access_pending"] = True
            save_night(interaction.guild_id, state)
            await set_test_access(interaction.guild, state)
        message = "이미 생존 중입니다. 현재 시점에 맞게 권한을 갱신했습니다." if was_alive else "부활했습니다. 기존 직업과 현재 시점에 맞게 권한을 복구했습니다."
        await interaction.followup.send(f"{유저.mention}님은 {message}", ephemeral=True, allowed_mentions=discord.AllowedMentions.none())
    except (ValueError, discord.HTTPException, sqlite3.Error) as error:
        await interaction.followup.send(str(error) if isinstance(error, ValueError) else "부활 또는 권한 갱신에 실패했습니다. /부활로 다시 시도해 주세요.", ephemeral=True)


@mafia_command(name="테스터", description="소유자가 테스터 명단을 관리합니다.")
@app_commands.guild_only()
@app_commands.choices(동작=[app_commands.Choice(name=n,value=n) for n in ("추가","삭제","목록")])
async def manage_testers(interaction: discord.Interaction, 동작:str, 유저:discord.Member=None):
    if not await owner_only(interaction):
        return
    await interaction.response.defer(ephemeral=True,thinking=True)
    try:
        async with lobby_locks.setdefault(interaction.guild_id,asyncio.Lock()):
            if 동작 not in ("추가","삭제","목록"):
                raise ValueError("추가·삭제·목록 중 하나를 선택하세요.")
            if 동작 != "목록" and (유저 is None or 유저.bot):
                raise ValueError("테스터로 지정할 사용자를 선택하세요. 봇은 지정할 수 없습니다.")
            if 동작 == "삭제" and 유저.id == bot.owner_id:
                raise ValueError("소유자는 테스트에서 제외할 수 없습니다.")
            ids = tester_ids(interaction.guild_id, 유저.id if 동작 != "목록" else None, 동작 == "추가")
            state = load_night(interaction.guild_id)
            if state and state.get("test_mode") and not state.get("test_ending") and 동작 != "목록":
                uid = 유저.id
                if 동작 == "추가":
                    if uid not in state["test_members"]:
                        state["test_members"].append(uid)
                        state["assignments"][str(uid)] = "tester"
                        state["alive"].append(uid)
                        state["names"][str(uid)] = 유저.display_name
                        await cache_board_avatars(interaction.guild_id, state["game_id"], {uid: 유저})
                else:
                    state["test_members"] = [i for i in state["test_members"] if i != uid]
                    mark_ghost(state,uid,"테스터 제외")
                    state["assignments"].pop(str(uid),None)
                state.update(id=uuid4().hex,test_access_pending=True)
                save_night(interaction.guild_id,state)
                await set_test_access(interaction.guild,state)
                if 동작 == "삭제":
                    await set_owned_mute(유저,False)
                await refresh_test_panel(interaction.guild,state)
        names = ", ".join(f"<@{uid}>" for uid in sorted(ids | {bot.owner_id}))
        await interaction.followup.send(f"테스터 {동작} 완료\n{names}"[:1900],ephemeral=True,allowed_mentions=discord.AllowedMentions.none())
    except (ValueError,discord.HTTPException,sqlite3.Error) as error:
        await interaction.followup.send(str(error) if isinstance(error,ValueError) else "명단 또는 권한 갱신에 실패했습니다. 다시 시도해 주세요.",ephemeral=True)


async def test_phase(interaction, target):
    await interaction.response.defer(ephemeral=True,thinking=True)
    try:
        async with lobby_locks.setdefault(interaction.guild_id,asyncio.Lock()):
            state = load_night(interaction.guild_id)
            require_test(state,interaction.user.id,control=True)
            if interaction.message.id != state.get("test_panel_id"):
                raise ValueError("현재 테스트 패널을 사용해 주세요.")
            state.update(id=uuid4().hex,test_access_pending=True)
            if target == "meeting" and state["phase"] == "night":
                state["day"] = state.get("day", 1) + 1
                assignments = {int(uid):("doctor" if role == "tester" and uid in state["doctors"] else role) for uid,role in state["assignments"].items()}
                result = NightActions(rules_for_state(state),assignments,set(state["alive"]),resolve_kills(state),{int(k):v for k,v in state["doctors"].items()}).resolve()
                state["test_last_result"] = {"killed":sorted(result.killed),"saved":sorted(result.saved)}
                for uid in result.killed:
                    mark_ghost(state,uid,"밤 사망")
            else:
                state["alive"] = list(state["test_members"])
                state["ghosts"] = {}
            state["phase"] = target
            if target == "night":
                state.update(mafia=[],kill_votes={},kill_board=None,police=[],doctors={},police_submitted=False)
            if target == "meeting":
                state["meeting_deadline"] = time.time()+MEETING_SECONDS
            if target == "voting":
                state.pop("vote_message_id", None)
                state.update(votes={},vote_id=uuid4().hex)
            if target == "defense":
                leaders = vote_leaders(state)
                state["speaker_id"] = leaders[0] if len(leaders)==1 else interaction.user.id
            save_night(interaction.guild_id,state)
            await set_test_access(interaction.guild,state)
            channel = await main_room(interaction.guild_id)
            if target == "voting":
                message = await send_event(channel,"투표",view=LiveVoteView())
                state["vote_message_id"] = message.id
            elif target == "defense":
                await send_event(channel,"최후의 반론",f"<@{state['speaker_id']}>")
            elif target == "meeting":
                result = state.pop("test_last_result",{})
                day = state.get("day", 1)
                for kind,key in (("사망","killed"),("생존","saved")):
                    for uid in result.get(key,[]):
                        await send_event(channel, kind, f"<@{uid}>", day=day)
                        day = None
                if not any(result.values()):
                    await send_event(channel, "아침", day=day)
            else:
                await send_event(channel,"밤")
            await refresh_test_panel(interaction.guild,state)
        await interaction.followup.send("테스트 시점을 변경했습니다.",ephemeral=True)
    except (ValueError,discord.HTTPException,sqlite3.Error,OSError) as error:
        await interaction.followup.send(str(error) if isinstance(error,ValueError) else "시점 변경에 실패했습니다. 권한을 확인하고 다시 시도해 주세요.",ephemeral=True)


class TestRoleModal(discord.ui.Modal, title="테스트 역할 선택"):
    def __init__(self,state,user_id):
        super().__init__(timeout=300)
        self.session,self.owner = state["game_id"],user_id
        self.pick = discord.ui.Select(options=[discord.SelectOption(label=ROLES[k].name,value=k,default=state["assignments"].get(str(user_id))==k) for k in ("tester","mafia","police","doctor","citizen")])
        self.add_item(discord.ui.Label(text="체험할 역할",component=self.pick))

    async def on_submit(self,interaction):
        await interaction.response.defer(ephemeral=True,thinking=True)
        try:
            async with lobby_locks.setdefault(interaction.guild_id,asyncio.Lock()):
                state=load_night(interaction.guild_id)
                require_test(state,interaction.user.id,self.session)
                if interaction.user.id != self.owner:
                    raise ValueError("본인의 역할만 선택할 수 있습니다.")
                role=self.pick.values[0]
                if role not in ROLES:
                    raise ValueError("올바른 역할을 선택하세요.")
                state["assignments"][str(self.owner)]=role
                if self.owner not in state["alive"]:
                    state["alive"].append(self.owner)
                state["ghosts"].pop(str(self.owner),None)
                state.update(id=uuid4().hex,mafia=[],kill_votes={},kill_board=None,police=[],doctors={},police_submitted=False,test_access_pending=True)
                save_night(interaction.guild_id,state)
                await set_test_access(interaction.guild,state)
            await interaction.followup.send(f"{ROLES[role].name} 역할로 변경했습니다. 밤 행동 선택은 초기화됩니다.",ephemeral=True)
        except (ValueError,discord.HTTPException,sqlite3.Error) as error:
            await interaction.followup.send(str(error) if isinstance(error,ValueError) else "역할 권한을 적용하지 못했습니다. 다시 시도해 주세요.",ephemeral=True)


class TestControlView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)
        for label,target in (("아침","meeting"),("밤","night"),("투표","voting"),("최후의발언","defense")):
            button=discord.ui.Button(label=label,style=discord.ButtonStyle.secondary,custom_id=f"mafia:test:{target}")
            async def callback(interaction,phase=target):
                await test_phase(interaction,phase)
            button.callback=callback
            self.add_item(button)

    @discord.ui.button(label="역할",style=discord.ButtonStyle.primary,custom_id="mafia:test:role",row=1)
    async def role(self,interaction,button):
        try:
            state=load_night(interaction.guild_id)
            require_test(state,interaction.user.id)
            if interaction.message.id != state.get("test_panel_id"):
                raise ValueError("현재 테스트 패널을 사용해 주세요.")
            await interaction.response.send_modal(TestRoleModal(state,interaction.user.id))
        except ValueError as error:
            await interaction.response.send_message(str(error),ephemeral=True)
