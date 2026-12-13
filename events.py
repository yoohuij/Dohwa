"""Persistent Discord giveaways and winner submissions."""
import asyncio
import hashlib
import logging
import math
import random
import time

import discord
from discord import app_commands
from discord.ext import tasks

LOG = logging.getLogger(__name__)
DRAW_RANDOM = random.SystemRandom()
NO_MENTIONS = discord.AllowedMentions.none()


def entry_embed(opened_at, minutes, entrants):
    remaining = f'{minutes}분' if minutes else '마감'
    invitation = '아래 버튼을 눌러 참가하세요!' if minutes else '참가가 마감됐습니다.'
    return discord.Embed(
        title='추첨을 시작합니다!',
        description=(
            f'{invitation}\n\n'
            f'**남은시간**\n{remaining}\n\n**신청자 수**\n{entrants}명\n\n-# <t:{opened_at}:R>'
        ),
        colour=0xF1C40F,
    )


class EventStore:
    def __init__(self, db):
        self.db = db
        db.executescript('''
            CREATE TABLE IF NOT EXISTS giveaway_events (
                id INTEGER PRIMARY KEY, guild_id INTEGER NOT NULL, channel_id INTEGER NOT NULL,
                lobby_id INTEGER NOT NULL UNIQUE, closes_at REAL NOT NULL, winner_count INTEGER NOT NULL,
                drawn INTEGER NOT NULL DEFAULT 0, result_id INTEGER UNIQUE,
                voice_draw INTEGER NOT NULL DEFAULT 0, notice_id INTEGER, rerolled_from INTEGER);
            CREATE UNIQUE INDEX IF NOT EXISTS giveaway_one_open ON giveaway_events(guild_id, channel_id)
                WHERE drawn=0;
            CREATE TABLE IF NOT EXISTS giveaway_entries (
                event_id INTEGER NOT NULL, user_id INTEGER NOT NULL, won INTEGER NOT NULL DEFAULT 0,
                submission_id INTEGER, PRIMARY KEY(event_id, user_id));
        ''')
        with db:
            db.execute('BEGIN IMMEDIATE')
            columns = {row[1] for row in db.execute('PRAGMA table_info(giveaway_events)')}
            if 'rerolled_from' not in columns:
                db.execute('ALTER TABLE giveaway_events ADD COLUMN rerolled_from INTEGER')
            db.execute('CREATE UNIQUE INDEX IF NOT EXISTS giveaway_reroll_parent ON giveaway_events(rerolled_from)')

    def open_event(self, event_id, guild_id, channel_id, lobby_id, closes_at, winner_count):
        with self.db:
            self.db.execute(
                'INSERT INTO giveaway_events (id,guild_id,channel_id,lobby_id,closes_at,winner_count) VALUES (?,?,?,?,?,?)',
                (event_id, guild_id, channel_id, lobby_id, closes_at, winner_count),
            )

    def open_id(self, guild_id, channel_id):
        row = self.db.execute(
            'SELECT id FROM giveaway_events WHERE guild_id=? AND channel_id=? AND drawn=0',
            (guild_id, channel_id),
        ).fetchone()
        return row[0] if row else None

    def save_voice_winner(self, event_id, guild_id, channel_id, candidates, winner, now):
        with self.db:
            self.db.execute('''
                INSERT INTO giveaway_events
                    (id,guild_id,channel_id,lobby_id,closes_at,winner_count,drawn,voice_draw)
                VALUES (?,?,?,?,?,1,1,1)
            ''', (event_id, guild_id, channel_id, event_id, now))
            self.db.executemany(
                'INSERT INTO giveaway_entries (event_id,user_id,won) VALUES (?,?,?)',
                [(event_id, user_id, user_id == winner) for user_id in candidates],
            )

    def reroll(self, event_id, guild_id, channel_id, now):
        with self.db:
            self.db.execute('BEGIN IMMEDIATE')
            previous = self.db.execute('''
                SELECT id,winner_count,voice_draw,drawn,result_id FROM giveaway_events
                WHERE guild_id=? AND channel_id=? ORDER BY id DESC LIMIT 1
            ''', (guild_id, channel_id)).fetchone()
            if previous is None:
                raise ValueError('이 채널에 다시 추첨할 기록이 없습니다.')
            prior_id, count, voice_draw, drawn, result_id = previous
            if not drawn:
                raise ValueError('아직 참가 접수 중입니다. 즉시 추첨하려면 /이벤트종료를 사용해 주세요.')
            if result_id is None:
                raise ValueError('직전 추첨 결과가 아직 게시되지 않았습니다.')
            entries = self.db.execute(
                'SELECT user_id,won FROM giveaway_entries WHERE event_id=?', (prior_id,),
            ).fetchall()
            eligible = [user_id for user_id, won in entries if not won]
            if not eligible:
                raise ValueError('직전 당첨자를 제외하면 다시 뽑을 참가자가 없습니다.')
            winners = set(DRAW_RANDOM.sample(eligible, min(count, len(eligible))))
            self.db.execute('''
                INSERT INTO giveaway_events
                    (id,guild_id,channel_id,lobby_id,closes_at,winner_count,drawn,voice_draw,rerolled_from)
                VALUES (?,?,?,?,?,?,1,?,?)
            ''', (event_id, guild_id, channel_id, event_id, now, count, voice_draw, prior_id))
            self.db.executemany(
                'INSERT INTO giveaway_entries (event_id,user_id,won) VALUES (?,?,?)',
                [(event_id, user_id, user_id in winners) for user_id, _ in entries],
            )

    def join(self, guild_id, lobby_id, user_id, now):
        with self.db:
            self.db.execute('BEGIN IMMEDIATE')
            row = self.db.execute(
                'SELECT id FROM giveaway_events WHERE guild_id=? AND lobby_id=? AND drawn=0 AND closes_at>?',
                (guild_id, lobby_id, now),
            ).fetchone()
            if row is None:
                return '참가가 마감됐습니다.'
            cursor = self.db.execute(
                'INSERT OR IGNORE INTO giveaway_entries (event_id,user_id) VALUES (?,?)', (row[0], user_id),
            )
            return '참가했습니다!' if cursor.rowcount else '이미 참가했습니다.'

    def draw(self, event_id):
        with self.db:
            self.db.execute('BEGIN IMMEDIATE')
            row = self.db.execute(
                'SELECT winner_count FROM giveaway_events WHERE id=? AND drawn=0', (event_id,),
            ).fetchone()
            if row is None:
                return
            entries = [value[0] for value in self.db.execute(
                'SELECT user_id FROM giveaway_entries WHERE event_id=?', (event_id,),
            )]
            winners = DRAW_RANDOM.sample(entries, min(row[0], len(entries)))
            self.db.executemany(
                'UPDATE giveaway_entries SET won=1 WHERE event_id=? AND user_id=?',
                [(event_id, user_id) for user_id in winners],
            )
            self.db.execute('UPDATE giveaway_events SET drawn=1 WHERE id=?', (event_id,))

    def pending(self, channel_id=None):
        query = """SELECT id, guild_id, channel_id,
                   CASE WHEN voice_draw=0 AND rerolled_from IS NULL THEN lobby_id ELSE notice_id END
                   FROM giveaway_events WHERE result_id IS NULL"""
        if channel_id is None:
            return self.db.execute(query).fetchall()
        return self.db.execute(query + ' AND channel_id=?', (channel_id,)).fetchall()

    def cancel(self, ids):
        with self.db:
            self.db.execute('BEGIN IMMEDIATE')
            for event_id in ids:
                deleted = self.db.execute(
                    'DELETE FROM giveaway_events WHERE id=? AND result_id IS NULL', (event_id,),
                )
                if deleted.rowcount:
                    self.db.execute('DELETE FROM giveaway_entries WHERE event_id=?', (event_id,))

    def ready_events(self, now):
        return [row[0] for row in self.db.execute(
            'SELECT id FROM giveaway_events WHERE result_id IS NULL AND (drawn=1 OR closes_at<=?)', (now,),
        )]

    def open_lobbies(self):
        return self.db.execute(
            'SELECT id,channel_id,lobby_id,closes_at FROM giveaway_events WHERE drawn=0',
        ).fetchall()

    def lobby(self, message_id):
        return self.db.execute(
            'SELECT id,channel_id,lobby_id,closes_at FROM giveaway_events WHERE lobby_id=? AND drawn=0',
            (message_id,),
        ).fetchone()

    def entry_count(self, event_id):
        return self.db.execute(
            'SELECT COUNT(*) FROM giveaway_entries WHERE event_id=?', (event_id,),
        ).fetchone()[0]

    def result(self, event_id):
        return self.db.execute(
            '''SELECT channel_id,lobby_id,voice_draw,notice_id,rerolled_from FROM giveaway_events
               WHERE id=? AND drawn=1 AND result_id IS NULL''',
            (event_id,),
        ).fetchone()

    def winners(self, event_id):
        return [row[0] for row in self.db.execute(
            'SELECT user_id FROM giveaway_entries WHERE event_id=? AND won=1 ORDER BY user_id', (event_id,),
        )]

    def set_result(self, event_id, message_id):
        with self.db:
            self.db.execute('UPDATE giveaway_events SET result_id=? WHERE id=?', (message_id, event_id))

    def set_notice(self, event_id, message_id):
        with self.db:
            self.db.execute('UPDATE giveaway_events SET notice_id=? WHERE id=?', (message_id, event_id))

    def winner_event(self, guild_id, result_id, user_id):
        row = self.db.execute('''
            SELECT e.id,e.channel_id FROM giveaway_events AS e JOIN giveaway_entries AS a ON e.id=a.event_id
            WHERE (e.guild_id=? OR (? IS NULL AND e.voice_draw=1))
                AND e.result_id=? AND a.user_id=? AND a.won=1 AND a.submission_id IS NULL
                AND NOT EXISTS (SELECT 1 FROM giveaway_events AS r WHERE r.rerolled_from=e.id)
        ''', (guild_id, guild_id, result_id, user_id)).fetchone()
        return row

    def set_submission(self, event_id, user_id, message_id):
        with self.db:
            self.db.execute(
                'UPDATE giveaway_entries SET submission_id=? WHERE event_id=? AND user_id=? AND won=1',
                (message_id, event_id, user_id),
            )


class Submission(discord.ui.Modal, title='당첨 내용 입력'):
    content = discord.ui.TextInput(label='내용', style=discord.TextStyle.paragraph, max_length=4000)

    def __init__(self, feature, event_id, result_id, user_id):
        super().__init__(timeout=600)
        self.feature = feature
        self.event_id = event_id
        self.result_id = result_id
        self.user_id = user_id

    async def on_submit(self, interaction):
        await self.feature.submit(interaction, self.event_id, self.result_id, self.user_id, self.content.value)


class EntryView(discord.ui.View):
    def __init__(self, feature):
        super().__init__(timeout=None)
        self.feature = feature

    @discord.ui.button(label='참가', style=discord.ButtonStyle.primary, custom_id='dohwa:giveaway:join:v1')
    async def join(self, interaction, button):
        if interaction.guild_id is None or interaction.user.bot:
            await interaction.response.send_message('서버 멤버만 참가할 수 있습니다.', ephemeral=True)
            return
        notice = self.feature.store.join(interaction.guild_id, interaction.message.id, interaction.user.id, time.time())
        await interaction.response.send_message(notice, ephemeral=True)
        if notice == '참가했습니다!':
            async with self.feature.lock:
                lobby = self.feature.store.lobby(interaction.message.id)
                if lobby:
                    await self.feature.refresh_lobby(lobby, force=True)


class WinnerView(discord.ui.View):
    def __init__(self, feature):
        super().__init__(timeout=None)
        self.feature = feature

    @discord.ui.button(label='당첨 내용 입력', style=discord.ButtonStyle.success, custom_id='dohwa:giveaway:submit:v1')
    async def enter(self, interaction, button):
        user_id = interaction.user.id
        entry = self.feature.store.winner_event(interaction.guild_id, interaction.message.id, user_id)
        if entry is None:
            await interaction.response.send_message('아직 제출하지 않은 당첨자만 입력할 수 있습니다.', ephemeral=True)
            return
        await interaction.response.send_modal(Submission(self.feature, entry[0], interaction.message.id, user_id))


class DeleteEvents(discord.ui.View):
    def __init__(self, feature, rows):
        super().__init__(timeout=60)
        self.feature = feature
        self.ids = {row[0] for row in rows}

    @discord.ui.button(label='모든 서버의 이벤트 삭제', style=discord.ButtonStyle.danger)
    async def confirm(self, interaction, button):
        if interaction.user.id != self.feature.bot.owner_id:
            await interaction.response.send_message('도화 소유자만 삭제할 수 있습니다.', ephemeral=True)
            return
        await interaction.response.defer()
        self.stop()
        count, failed = await self.feature.delete_pending(self.ids)
        text = f'당첨 발표 없이 이벤트 {count}개를 삭제했습니다.'
        if failed:
            text += f' 기존 게시물 {failed}개는 지우지 못했습니다. 참가 버튼은 작동하지 않습니다.'
        await interaction.edit_original_response(content=text, view=None)


class EventFeature:
    def __init__(self, bot, db):
        self.bot = bot
        self.store = EventStore(db)
        self.lock = asyncio.Lock()
        self.lobby_minutes = {}
        bot.add_view(EntryView(self))
        bot.add_view(WinnerView(self))

    def cancel(self, ids):
        if not ids:
            return
        self.store.cancel(ids)
        for event_id in ids:
            self.lobby_minutes.pop(event_id, None)

    async def removed(self, channel_id, messages=None):
        async with self.lock:
            self.cancel([event_id for event_id, _, _, message_id in self.store.pending(channel_id)
                         if messages is None or message_id in messages])

    async def delete_pending(self, ids):
        async with self.lock:
            rows = [row for row in self.store.pending() if row[0] in ids]
            self.cancel([row[0] for row in rows])
        failed = 0
        for _, _, channel_id, message_id in rows:
            if message_id is None:
                continue
            try:
                channel = self.bot.get_channel(channel_id) or await self.bot.fetch_channel(channel_id)
                await channel.get_partial_message(message_id).delete()
            except discord.NotFound:
                continue
            except discord.HTTPException:
                failed += 1
        return len(rows), failed

    def missing(self, event_id, error):
        if isinstance(error, discord.NotFound) and error.code in (10003, 10008):
            self.cancel([event_id])
            LOG.info('Deleted channel or message, cancelled giveaway %s', event_id)
            return True
        return False

    async def open(self, interaction, count, minutes):
        await interaction.response.defer(ephemeral=True, thinking=True)
        async with self.lock:
            if self.store.open_id(interaction.guild_id, interaction.channel_id) is not None:
                await interaction.followup.send('이 채널에서 이미 추첨이 진행 중입니다.', ephemeral=True)
                return
            closes_at = time.time() + minutes * 60
            opened_at = int(interaction.created_at.timestamp())
            embed = entry_embed(opened_at, minutes, 0)
            try:
                message = await interaction.channel.send(embed=embed, view=EntryView(self), allowed_mentions=NO_MENTIONS)
            except discord.HTTPException:
                await interaction.followup.send('이 채널에 추첨 공지를 보낼 수 없습니다. 봇의 채널 권한을 확인해 주세요.',
                                                ephemeral=True)
                return
            self.store.open_event(interaction.id, interaction.guild_id, interaction.channel_id, message.id, closes_at, count)
            self.lobby_minutes[interaction.id] = minutes
        await interaction.followup.send('이 채널에 추첨을 열었습니다.', ephemeral=True)

    async def finish(self, interaction):
        await interaction.response.defer(ephemeral=True, thinking=True)
        async with self.lock:
            event_id = self.store.open_id(interaction.guild_id, interaction.channel_id)
            if event_id is None:
                await interaction.followup.send('이 채널에 진행 중인 추첨이 없습니다.', ephemeral=True)
                return
            self.store.draw(event_id)
            announced = await self.announce(event_id)
        if announced is None:
            await interaction.followup.send('채널 또는 메시지가 삭제되어 추첨을 취소했습니다.', ephemeral=True)
            return
        notice = '참가를 마감하고 추첨했습니다.' if announced else '추첨했습니다. 결과 공지는 잠시 후 다시 시도합니다.'
        await interaction.followup.send(notice, ephemeral=True)

    async def draw_voice(self, interaction, voice_channel):
        members = [member.id for member in voice_channel.members if not member.bot]
        if not members:
            await interaction.response.send_message('통화방에 추첨할 멤버가 없습니다.', ephemeral=True)
            return
        winner = DRAW_RANDOM.choice(members)
        await interaction.response.defer(ephemeral=True, thinking=True)
        async with self.lock:
            self.store.save_voice_winner(
                interaction.id, interaction.guild_id, interaction.channel_id, members, winner, time.time(),
            )
            announced = await self.announce(interaction.id)
        if announced is None:
            await interaction.followup.send('채널 또는 메시지가 삭제되어 추첨을 취소했습니다.', ephemeral=True)
            return
        notice = '통화방 추첨을 완료했습니다.' if announced else '추첨했습니다. 결과 안내는 잠시 후 다시 시도합니다.'
        await interaction.followup.send(notice, ephemeral=True)

    async def reroll(self, interaction):
        await interaction.response.defer(ephemeral=True, thinking=True)
        async with self.lock:
            try:
                self.store.reroll(interaction.id, interaction.guild_id, interaction.channel_id, time.time())
            except ValueError as error:
                await interaction.followup.send(str(error), ephemeral=True)
                return
            announced = await self.announce(interaction.id)
        if announced is None:
            await interaction.followup.send('채널 또는 메시지가 삭제되어 추첨을 취소했습니다.', ephemeral=True)
            return
        notice = '다시 추첨했습니다.' if announced else '다시 추첨했습니다. 결과 공지는 잠시 후 다시 시도합니다.'
        await interaction.followup.send(notice, ephemeral=True)

    async def announce_voice(self, event_id, channel_id, notice_id, user_id, *, reroll):
        channel = self.bot.get_channel(channel_id) or await self.bot.fetch_channel(channel_id)
        result_text = f'<@{user_id}>가 당첨되었습니다!'
        if reroll:
            result_text = '리롤 결과\n' + result_text
        if notice_id is None:
            notice = await channel.send(
                result_text,
                allowed_mentions=discord.AllowedMentions(users=[discord.Object(id=user_id)],
                                                         everyone=False, roles=False, replied_user=False),
                nonce=str(event_id),
            )
            notice_id = notice.id
            self.store.set_notice(event_id, notice_id)
        else:
            await channel.fetch_message(notice_id)
        try:
            user = self.bot.get_user(user_id) or await self.bot.fetch_user(user_id)
            message = await user.send(
                '아래 버튼을 눌러 내용을 작성하세요!', view=WinnerView(self),
                allowed_mentions=NO_MENTIONS, nonce=f'dm{event_id}',
            )
            result_id = message.id
        except (discord.Forbidden, discord.NotFound):
            await channel.get_partial_message(notice_id).edit(
                content=f'{result_text}\nDM을 보낼 수 없어 아래 버튼으로 내용을 작성할 수 있습니다.',
                view=WinnerView(self), allowed_mentions=NO_MENTIONS,
            )
            result_id = notice_id
        self.store.set_result(event_id, result_id)

    async def announce(self, event_id):
        result = self.store.result(event_id)
        if result is None:
            return True
        channel_id, lobby_id, voice_draw, notice_id, previous_id = result
        reroll = previous_id is not None
        winners = self.store.winners(event_id)
        if voice_draw:
            try:
                await self.announce_voice(event_id, channel_id, notice_id, winners[0], reroll=reroll)
            except discord.HTTPException as error:
                if self.missing(event_id, error):
                    return None
                LOG.warning('Could not announce voice draw %s', event_id, exc_info=True)
                return False
            return True
        mentions = ' '.join(f'<@{user_id}>' for user_id in winners)
        description = '당첨자는 아래 버튼을 눌러 내용을 입력하세요.' if winners else '참가자가 없습니다.'
        embed = discord.Embed(title='리롤 결과' if reroll else '추첨 결과', description=description,
                              colour=0x2ECC71 if winners else 0x95A5A6)
        try:
            channel = self.bot.get_channel(channel_id) or await self.bot.fetch_channel(channel_id)
            if not reroll:
                opened_at = int(discord.utils.snowflake_time(event_id).timestamp())
                closed = entry_embed(opened_at, 0, self.store.entry_count(event_id))
                await channel.get_partial_message(lobby_id).edit(embed=closed, view=None)
            message = await channel.send(
                content=mentions or None, embed=embed, view=WinnerView(self) if winners else None,
                allowed_mentions=discord.AllowedMentions(users=[discord.Object(id=user_id) for user_id in winners],
                                                         everyone=False, roles=False, replied_user=False),
                nonce=str(event_id),
            )
        except discord.HTTPException as error:
            if self.missing(event_id, error):
                return None
            LOG.warning('Could not announce giveaway %s', event_id, exc_info=True)
            return False
        self.store.set_result(event_id, message.id)
        self.lobby_minutes.pop(event_id, None)
        return True

    async def refresh_lobby(self, lobby, *, force=False):
        event_id, channel_id, lobby_id, closes_at = lobby
        minutes = math.ceil((closes_at - time.time()) / 60)
        if minutes <= 0 or (not force and self.lobby_minutes.get(event_id) == minutes):
            return
        try:
            channel = self.bot.get_channel(channel_id) or await self.bot.fetch_channel(channel_id)
            opened_at = int(discord.utils.snowflake_time(event_id).timestamp())
            embed = entry_embed(opened_at, minutes, self.store.entry_count(event_id))
            await channel.get_partial_message(lobby_id).edit(embed=embed)
        except discord.HTTPException as error:
            if self.missing(event_id, error):
                return None
            LOG.warning('Could not refresh giveaway %s', event_id, exc_info=True)
        self.lobby_minutes[event_id] = minutes

    async def submit(self, interaction, event_id, result_id, user_id, content):
        if not content.strip():
            await interaction.response.send_message('내용을 입력해 주세요.', ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        async with self.lock:
            entry = self.store.winner_event(interaction.guild_id, result_id, user_id)
            if interaction.user.id != user_id or entry is None or entry[0] != event_id:
                await interaction.followup.send('이미 제출했거나 당첨자가 아닙니다.', ephemeral=True)
                return
            embed = discord.Embed(description=f'<@{user_id}>\n{content}', colour=0x2ECC71)
            nonce = hashlib.sha256(f'giveaway:{event_id}:{user_id}'.encode()).hexdigest()[:24]
            try:
                channel_id = entry[1]
                channel = self.bot.get_channel(channel_id) or await self.bot.fetch_channel(channel_id)
                message = await channel.send(embed=embed, allowed_mentions=NO_MENTIONS, nonce=nonce)
            except discord.HTTPException:
                await interaction.followup.send('내용을 보내지 못했습니다. 다시 시도해 주세요.', ephemeral=True)
                return
            self.store.set_submission(event_id, user_id, message.id)
        await interaction.followup.send('이벤트를 열었던 채널에 내용을 보냈습니다.', ephemeral=True)

    @tasks.loop(seconds=5)
    async def worker(self):
        for event_id in self.store.ready_events(time.time()):
            async with self.lock:
                self.store.draw(event_id)
                await self.announce(event_id)
        async with self.lock:
            for lobby in self.store.open_lobbies():
                await self.refresh_lobby(lobby)

    def start(self):
        if not self.worker.is_running():
            self.worker.start()

    def close(self):
        self.worker.cancel()


def register(bot):
    @bot.tree.command(name='이벤트오픈', description='이 채널에서 참가자를 모집하고 무작위로 추첨합니다.')
    @app_commands.guild_only()
    @app_commands.describe(인원수='당첨 인원수', 분='참가를 받는 시간(분)')
    async def open_event(interaction: discord.Interaction, 인원수: app_commands.Range[int, 1, 50],
                         분: app_commands.Range[int, 1, 10080]):
        await bot.events.open(interaction, 인원수, 분)

    @bot.tree.command(name='이벤트삭제', description='도화 소유자가 모든 서버의 진행 중인 이벤트를 추첨 없이 삭제합니다.')
    @app_commands.guild_only()
    async def delete_events(interaction: discord.Interaction):
        rows = bot.events.store.pending()
        if not rows:
            await interaction.response.send_message('진행 중인 이벤트가 없습니다.', ephemeral=True)
            return
        servers = len({row[1] for row in rows})
        await interaction.response.send_message(
            f'전체 {servers}개 서버에서 접수 중이거나 발표 대기 중인 이벤트 {len(rows)}개와 참가 기록을 삭제할까요? '
            '당첨자를 발표하지 않습니다. 60초 안에 확인해 주세요.',
            view=DeleteEvents(bot.events, rows), ephemeral=True,
        )

    @bot.tree.command(name='이벤트종료', description='이 채널의 이벤트 참가를 마감하고 지금 추첨합니다.')
    @app_commands.guild_only()
    async def close_event(interaction: discord.Interaction):
        await bot.events.finish(interaction)

    @bot.tree.command(name='인원추첨', description='선택한 통화방에 있는 멤버 중 한 명을 추첨합니다.')
    @app_commands.guild_only()
    @app_commands.describe(통화방='추첨 대상 통화방')
    async def draw_voice(interaction: discord.Interaction, 통화방: discord.VoiceChannel):
        await bot.events.draw_voice(interaction, 통화방)

    @bot.tree.command(name='리롤', description='이 채널의 최신 추첨에서 직전 당첨자를 제외하고 다시 뽑습니다.')
    @app_commands.guild_only()
    async def reroll(interaction: discord.Interaction):
        await bot.events.reroll(interaction)
