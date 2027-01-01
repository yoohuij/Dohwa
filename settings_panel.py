import asyncio
import copy
import logging
import sqlite3
from contextlib import AsyncExitStack, closing
from dataclasses import dataclass

import discord
from discord import app_commands
from mafia import MAFIA_TIMERS


LOG = logging.getLogger(__name__)
BACKUP_BRANCH = 'backup/settings-panel-before-2026-12-05'
REPLACED = (
    '회의방등록', '로그방등록', '공지방등록', '사유방등록', '회의채팅방지정',
    '후원공지방등록', '후원랭킹방등록', '후원기록공지등록', '후원랭킹메시지',
    '후원역할', '후원자역할', '랭크역할', '역할카테고리설정', '역할카테고리목록',
    '특수카테고리설정', '특수카테고리목록', '마지막특수카테고리',
    '관리자', '업자', '예외설정', '예외설정역할', '예외목록',
    '역할예외설정', '역할예외제거', '예외역할목록', '경고역할', '무법지대지정',
)
CATEGORIES = ('역할', '외활', '인증', '마피아')
TIERS = ()
PAGE_SIZE = 6


@dataclass(frozen=True)
class Field:
    label: str
    table: str
    column: str
    kind: str
    permission: str = 'owner'
    multiple: bool = False
    scope: str = 'server'
    where: tuple = ()
    assignable: bool = False
    limit: int = 1800


from profile_card import CATEGORIES as ROLE_CATEGORIES
FIELDS = {f'profile_{index}': Field(name, 'profile_roles', 'role_id', 'role', where=('category', name)) for index, name in enumerate(ROLE_CATEGORIES)}
FIELDS['away_channel'] = Field('외활 요청방', 'away_settings', 'channel_id', 'text')
for key, label in (('member', '서버원'), ('family', '팸원'), ('adult', '성인'), ('minor', '미성년자'), ('male', '남자'), ('female', '여자'), ('newface', '뉴페이스')):
    FIELDS[f'verify_{key}'] = Field(label, 'verification_settings', f'{key}_role', 'role', assignable=True)
FIELDS['welcome'] = Field('환영 메시지', 'verification_settings', 'welcome', 'message')
FIELDS['welcome_channel'] = Field('메인채팅방', 'verification_settings', 'welcome_channel', 'text')
for timer, (label, default, step) in MAFIA_TIMERS.items():
    FIELDS[f'mafia_{timer}'] = Field(label, 'mafia_timers', 'seconds', 'timer', where=('phase', timer), limit=4)
PAGES = {
    '마피아': [('시간 설정', [f'mafia_{key}' for key in MAFIA_TIMERS])],
    '역할': [('권한·프로필 역할', [f'profile_{i}' for i in range(len(ROLE_CATEGORIES))])],
    '외활': [('외활 요청', ['away_channel'])],
    '인증': [('인증 역할·환영 메시지', [key for key in FIELDS if key.startswith('verify_')] + ['welcome_channel', 'welcome'])],
}
REPLACED = ('역할부여', '외활요청방')



def ensure_verification(database):
    with closing(database()) as db, db:
        db.execute('CREATE TABLE IF NOT EXISTS verification_settings (guild_id INTEGER PRIMARY KEY, member_role INTEGER, family_role INTEGER, adult_role INTEGER, minor_role INTEGER, male_role INTEGER, female_role INTEGER, welcome TEXT)')
        columns = {row[1] for row in db.execute('PRAGMA table_info(verification_settings)')}
        if 'newface_role' not in columns:
            db.execute('ALTER TABLE verification_settings ADD COLUMN newface_role INTEGER')
        if 'welcome_channel' not in columns:
            db.execute('ALTER TABLE verification_settings ADD COLUMN welcome_channel INTEGER')


def render_verification_welcome(template, user_id):
    return (template or '').replace('{user}', f'<@{int(user_id)}>')


def condition(field, guild_id):
    parts, values = [], []
    if field.scope == 'server':
        parts.append('guild_id=?')
        values.append(guild_id)
    if field.where:
        parts.append(f'{field.where[0]}=?')
        values.append(field.where[1])
    return (' WHERE ' + ' AND '.join(parts) if parts else ''), values


class Store:
    def __init__(self, database):
        self.database = database

    def read(self, guild_id, db=None):
        if db is None:
            with closing(self.database()) as connection:
                return self.read(guild_id, connection)
        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        result = {}
        for key, field in FIELDS.items():
            rows = []
            if field.table in tables:
                clause, values = condition(field, guild_id)
                rows = db.execute(f'SELECT {field.column} FROM {field.table}' + clause, values).fetchall()
            result[key] = sorted({r[0] for r in rows}) if field.multiple else (bool(rows) if field.kind == 'toggle' else (rows[0][0] if rows else None))
        result['_legacy_tiers'] = db.execute('SELECT amount,role_id FROM donation_tiers WHERE guild_id=? AND amount NOT IN (200000,400000,600000,1000000,3000000) ORDER BY amount', (guild_id,)).fetchall() if 'donation_tiers' in tables else []
        return result

    def commit(self, guild_id, base, draft):
        changed = {k for k in FIELDS if base[k] != draft[k]}
        if not changed:
            return changed
        with closing(self.database()) as db, db:
            db.execute('BEGIN IMMEDIATE')
            current = self.read(guild_id, db)
            protected = set(changed)
            groups = (
                {key for key in FIELDS if key.startswith('profile_')},
                {'categories', 'special', 'end', 'exempt_roles'},
                {'meeting', 'chat', 'notice', 'reason', 'log', 'lawless_channel'},
                {'supporter', 'first', 'second', 'third', *(f'tier_{n}' for n in TIERS)},
                {'lawless_channel', 'lawless_notice', 'lawless_target'},
                {k for k, field in FIELDS.items() if field.table == 'verification_settings'},
            )
            for group in groups:
                if group & changed:
                    protected.update(group & FIELDS.keys())
            if any(current[k] != base[k] for k in protected):
                raise ValueError('다른 설정 변경이 먼저 저장됐습니다. 덮어쓰지 않았습니다. 패널을 새로 열어 주세요.')
            tier_keys = {f'tier_{n}' for n in TIERS}
            if changed & tier_keys:
                if current['_legacy_tiers'] != base['_legacy_tiers']:
                    raise ValueError('기존 금액별 역할 설정이 변경됐습니다. 패널을 새로 열어 주세요.')
                db.execute('DELETE FROM donation_tiers WHERE guild_id=?', (guild_id,))
                for amount in TIERS:
                    role_id = draft[f'tier_{amount}']
                    if role_id is not None:
                        db.execute('INSERT INTO donation_tiers VALUES (?,?,?)', (guild_id, amount * 10000, role_id))
            for key in changed:
                field = FIELDS[key]
                if field.table == 'profile_roles':
                    db.execute('DELETE FROM profile_roles WHERE guild_id=? AND category=?', (guild_id, field.where[1]))
            grouped = {}
            for key in sorted(changed):
                if key in tier_keys:
                    continue
                field = FIELDS[key]
                clause, values = condition(field, guild_id)
                value = draft[key]
                if field.multiple or field.where or field.kind == 'toggle' or field.table in ('away_settings', 'meeting_chat', 'warning_settings', 'special_category_end', 'donation_supporter_role'):
                    db.execute(f'DELETE FROM {field.table}' + clause, values)
                    items = value if field.multiple else ([guild_id] if field.kind == 'toggle' and value else ([] if value is None or field.kind == 'toggle' else [value]))
                    for item in items:
                        row = {'guild_id': guild_id} if field.scope == 'server' else {}
                        if field.where:
                            row[field.where[0]] = field.where[1]
                        row[field.column] = item
                        names = list(row)
                        db.execute(f"INSERT INTO {field.table} ({','.join(names)}) VALUES ({','.join('?' for _ in names)})", list(row.values()))
                else:
                    grouped.setdefault(field.table, {})[field.column] = value
            for table, updates in grouped.items():
                cursor = db.execute(f'SELECT * FROM {table} WHERE guild_id=?', (guild_id,))
                names = [c[0] for c in cursor.description]
                old = cursor.fetchone()
                row = dict(zip(names, old)) if old else {'guild_id': guild_id}
                if table == 'lawless_settings':
                    if not old:
                        row.update(notice='', target_template='', notice_id=None, is_open=0)
                    if 'channel_id' in updates and updates['channel_id'] != row.get('channel_id'):
                        row.update(notice_id=None, is_open=0)
                if table == 'donation_settings' and 'ranking_channel' in updates and updates['ranking_channel'] != row.get('ranking_channel'):
                    row['ranking_message'] = None
                row.update(updates)
                if table == 'lawless_settings' and row.get('channel_id') is None:
                    db.execute('DELETE FROM lawless_settings WHERE guild_id=?', (guild_id,))
                    continue
                columns = list(row)
                db.execute(f"INSERT INTO {table} ({','.join(columns)}) VALUES ({','.join('?' for _ in columns)}) ON CONFLICT(guild_id) DO UPDATE SET " + ','.join(f'{c}=excluded.{c}' for c in columns if c != 'guild_id'), list(row.values()))
            if 'chat' in changed:
                db.execute('DELETE FROM meeting_chat_rotation WHERE guild_id=?', (guild_id,))
        return changed


class PanelFeature:
    def __init__(self, bot, ns):
        self.bot, self.ns = bot, ns
        self.store = Store(ns['database'])
        self.lock = asyncio.Lock()
        ensure_verification(ns['database'])
        from member_logs import ensure_settings
        ensure_settings(ns['database'])
        with closing(ns['database']()) as db, db:
            db.execute('CREATE TABLE IF NOT EXISTS mafia_timers (guild_id INTEGER NOT NULL, phase TEXT NOT NULL, seconds INTEGER NOT NULL CHECK(seconds > 0), PRIMARY KEY(guild_id,phase))')

    def mafia_timers(self, guild_id):
        with closing(self.ns['database']()) as db:
            return dict(db.execute('SELECT phase, seconds FROM mafia_timers WHERE guild_id=?', (guild_id,)))

    def initialize(self):
        with closing(self.ns['database']()) as db, db:
            db.execute('CREATE TABLE IF NOT EXISTS away_settings (guild_id INTEGER PRIMARY KEY, channel_id INTEGER NOT NULL)')
            db.execute('CREATE TABLE IF NOT EXISTS profile_roles (guild_id INTEGER NOT NULL, category TEXT NOT NULL, role_id INTEGER NOT NULL, PRIMARY KEY(guild_id,category), UNIQUE(guild_id,role_id))')

    def allowed(self, interaction, permission):
        return interaction.guild is not None and (interaction.user.id == self.bot.owner_id or self.bot.has_role_category(interaction, '서버장'))

    async def validate(self, panel, interaction):
        if not self.allowed(interaction, 'owner'):
            raise ValueError('도화 소유자 또는 지정된 서버장만 설정할 수 있습니다.')
        for key in panel.changed():
            field, value = FIELDS[key], panel.draft[key]
            if value is None or field.kind == 'message':
                continue
            if field.kind == 'role':
                role = interaction.guild.get_role(value)
                if role is None or role.is_default():
                    raise ValueError('현재 서버의 일반 역할을 지정해 주세요.')
                if field.assignable and (role.managed or not interaction.guild.me.guild_permissions.manage_roles or role >= interaction.guild.me.top_role):
                    raise ValueError('인증 역할은 봇이 관리할 수 있는 하위 역할이어야 합니다.')
            if field.kind == 'text':
                channel = interaction.guild.get_channel(value)
                if not isinstance(channel, discord.TextChannel):
                    raise ValueError('현재 서버의 텍스트 채널을 지정해 주세요.')
                permissions = channel.permissions_for(interaction.guild.me)
                if not (permissions.view_channel and permissions.send_messages and permissions.embed_links):
                    raise ValueError('봇의 채널 보기·메시지 보내기·링크 첨부 권한이 필요합니다.')
        for prefix in ('profile_', 'verify_'):
            roles = [value for key, value in panel.draft.items() if key.startswith(prefix) and value is not None]
            if len(roles) != len(set(roles)):
                raise ValueError('같은 종류의 역할 설정에는 서로 다른 역할을 지정해 주세요.')

    async def apply(self, panel, interaction):
        async with self.lock:
            await self.validate(panel, interaction)
            return self.store.commit(interaction.guild.id, panel.base, panel.draft)

    async def refresh(self, guild, changed):
        return []


class TextModal(discord.ui.Modal):
    def __init__(self, panel, key):
        field = FIELDS[key]
        super().__init__(title=field.label[:45], timeout=600)
        self.panel, self.key, self.revision = panel, key, panel.revision
        if field.kind == 'timer':
            _, default, step = MAFIA_TIMERS[field.where[1]]
            self.input = discord.ui.TextInput(label=f'{step}~3600초 · {step}초 단위 · 비우면 기본값', default=str(panel.draft[key] or default), required=False, max_length=field.limit)
        else:
            self.input = discord.ui.TextInput(label=field.label[:45], style=discord.TextStyle.paragraph, default=panel.draft[key] or '', required=False, max_length=field.limit)
        if key == 'welcome':
            self.input.placeholder = '{user}님, 인증을 완료하셨습니다. 환영합니다!'
        self.add_item(self.input)

    async def on_submit(self, interaction):
        async with self.panel.operation_lock:
            await self.submit(interaction)

    async def submit(self, interaction):
        panel = self.panel
        if not await panel.authorize(interaction) or panel.revision != self.revision:
            if not interaction.response.is_done():
                await interaction.response.send_message('화면이 변경됐습니다. 입력창을 다시 열어 주세요.', ephemeral=True)
            return
        if not panel.feature.allowed(interaction, FIELDS[self.key].permission):
            await interaction.response.send_message('설정 변경 권한이 없습니다.', ephemeral=True)
            return
        value = self.input.value.strip() or None
        field = FIELDS[self.key]
        if field.kind == 'timer' and value:
            _, default, step = MAFIA_TIMERS[field.where[1]]
            if not value.isdecimal() or not step <= int(value) <= 3600 or int(value) % step:
                await interaction.response.send_message(f'{step}초부터 3600초까지 {step}초 단위로 입력해 주세요.', ephemeral=True)
                return
            value = int(value) if int(value) != default else None
        panel.draft[self.key] = value
        panel.revision += 1
        await panel.redraw(interaction)

    async def on_error(self, interaction, error):
        LOG.error('설정 입력창 오류', exc_info=error)
        if not interaction.response.is_done():
            await interaction.response.send_message('입력 내용을 반영하지 못했습니다. 패널을 다시 열어 주세요.', ephemeral=True)


class Panel(discord.ui.LayoutView):
    def __init__(self, feature, interaction):
        super().__init__(timeout=900)
        self.feature, self.guild = feature, interaction.guild
        self.user_id = interaction.user.id
        self.access = {k: feature.allowed(interaction, f.permission) for k, f in FIELDS.items()}
        self.base = feature.store.read(self.guild.id)
        self.draft = copy.deepcopy(self.base)
        self.category = None
        self.tab = self.page = self.revision = 0
        self.closed = self.busy = False
        self.message = None
        self.operation_lock = asyncio.Lock()
        self.status = ''
        self.pending_refresh = set()
        self.build()

    def changed(self):
        return {k for k in FIELDS if self.base[k] != self.draft[k]}

    async def authorize(self, interaction):
        if interaction.user.id != self.user_id or interaction.guild_id != self.guild.id or not self.feature.allowed(interaction, 'manager'):
            await interaction.response.send_message('이 패널을 사용할 권한이 없습니다.', ephemeral=True)
            return False
        if self.closed or self.busy:
            await interaction.response.send_message('닫혔거나 적용 중인 패널입니다. /설정패널로 다시 열어 주세요.', ephemeral=True)
            return False
        return True

    async def interaction_check(self, interaction):
        if self.closed and self.pending_refresh and (interaction.data or {}).get('custom_id') == 'settings-panel:retry':
            return await self.retry_authorized(interaction)
        return await self.authorize(interaction)

    async def retry_authorized(self, interaction):
        if self.busy or interaction.user.id != self.user_id or interaction.guild_id != self.guild.id or any(not self.feature.allowed(interaction, FIELDS[k].permission) for k in self.pending_refresh):
            await interaction.response.send_message('적용 중이거나 재시도 권한이 없습니다.', ephemeral=True)
            return False
        return True

    def button(self, label, callback, *, style=discord.ButtonStyle.secondary, disabled=False):
        item = discord.ui.Button(label=label, style=style, disabled=disabled)
        revision = self.revision
        async def run(interaction):
            async with self.operation_lock:
                if not await self.authorize(interaction):
                    return
                if revision != self.revision:
                    await interaction.response.send_message('화면이 갱신됐습니다. 현재 버튼을 다시 눌러 주세요.', ephemeral=True)
                    return
                await callback(interaction)
        item.callback = run
        return item

    def menu(self, item, callback):
        revision = self.revision
        async def run(interaction):
            async with self.operation_lock:
                if not await self.authorize(interaction):
                    return
                if revision != self.revision:
                    await interaction.response.send_message('화면이 갱신됐습니다. 다시 선택해 주세요.', ephemeral=True)
                    return
                await callback(interaction, item)
        item.callback = run
        return discord.ui.ActionRow(item)

    async def redraw(self, interaction):
        self.build()
        await interaction.response.edit_message(view=self, allowed_mentions=discord.AllowedMentions.none())

    def available_pages(self):
        return [(label, keys) for label, keys in PAGES[self.category] if any(self.access[k] for k in keys)]

    def display(self, key, value):
        field = FIELDS[key]
        if field.kind == 'timer':
            _, default, step = MAFIA_TIMERS[field.where[1]]
            return f'{value or default}초 · 기본 {default}초 · {step}초 단위'
        if value is None:
            return '없음'
        if field.kind == 'role':
            role = self.guild.get_role(value)
            return role.mention if role else f'삭제되었거나 확인 불가한 역할 · {value}'
        if field.kind == 'user':
            user = self.guild.get_member(value) or self.feature.bot.get_user(value)
            name = discord.utils.escape_markdown(user.display_name[:70]) if user else '서버 밖 또는 확인되지 않은 유저'
            return f'<@{value}> · {name}'
        if field.kind in ('text', 'voice'):
            return f'<#{value}>' if self.guild.get_channel(value) else f'삭제되었거나 확인 불가한 채널 · {value}'
        if field.kind == 'toggle':
            return '켜짐' if value else '꺼짐'
        return discord.utils.escape_mentions(str(value))[:650] or '없음'

    def reference_picker(self, key, adding=False):
        field = FIELDS[key]
        defaults = []
        value = self.draft[key]
        if not adding and value:
            obj = self.guild.get_role(value) if field.kind == 'role' else self.guild.get_channel(value)
            if obj:
                defaults = [obj]
        opts = dict(placeholder=('추가할 ' if adding else '') + field.label + ' 선택', min_values=0, max_values=25 if adding else 1, disabled=not self.access[key])
        if field.kind == 'role':
            item = discord.ui.RoleSelect(default_values=defaults, **opts)
        elif field.kind == 'user':
            item = discord.ui.UserSelect(**opts)
        else:
            kinds = [discord.ChannelType.text, discord.ChannelType.news] if field.kind == 'text' else [discord.ChannelType.voice, discord.ChannelType.stage_voice]
            item = discord.ui.ChannelSelect(channel_types=kinds, default_values=defaults, **opts)
        async def selected(interaction, select):
            if not self.feature.allowed(interaction, field.permission):
                await interaction.response.send_message('변경 권한이 없습니다.', ephemeral=True)
                return
            values = [v.id for v in select.values]
            try:
                for obj in select.values:
                    if field.kind == 'user' and obj.bot:
                        raise ValueError('봇 계정은 등록할 수 없습니다.')
                    self.feature.validate_reference(self.guild, key, obj.id)
            except ValueError as exc:
                await interaction.response.send_message(str(exc), ephemeral=True)
                return
            if adding:
                self.draft[key] = sorted(set(self.draft[key]) | set(values))
            else:
                self.draft[key] = values[0] if values else None
            self.revision += 1
            await self.redraw(interaction)
        return self.menu(item, selected)

    def build(self):
        self.clear_items()
        box = discord.ui.Container(accent_colour=discord.Colour.blurple())
        box.add_item(discord.ui.TextDisplay('## 고죠봇 설정'))
        if self.closed:
            box.add_item(discord.ui.TextDisplay(self.status or '종료된 패널입니다.'))
            if self.pending_refresh:
                retry = discord.ui.Button(label='자동 반영 재시도', custom_id='settings-panel:retry', style=discord.ButtonStyle.primary, disabled=self.busy)
                retry.callback = self.retry_refresh
                box.add_item(discord.ui.ActionRow(retry))
            self.add_item(box)
            return
        options = [discord.SelectOption(label=c, value=c, default=c == self.category) for c in CATEGORIES if any(self.access[k] for _, keys in PAGES[c] for k in keys)]
        menu = discord.ui.Select(placeholder='선택하세요', options=options)
        async def category_changed(interaction, item):
            self.category, self.tab, self.page = item.values[0], 0, 0
            self.revision += 1
            await self.redraw(interaction)
        box.add_item(self.menu(menu, category_changed))
        if self.category is None:
            box.add_item(discord.ui.TextDisplay('없음'))
        else:
            pages = self.available_pages()
            self.tab = min(self.tab, len(pages) - 1)
            if len(pages) > 1:
                tabs = discord.ui.Select(placeholder='세부 설정', options=[discord.SelectOption(label=label, value=str(n), default=n == self.tab) for n, (label, _) in enumerate(pages)])
                async def tab_changed(interaction, item):
                    self.tab, self.page = int(item.values[0]), 0
                    self.revision += 1
                    await self.redraw(interaction)
                box.add_item(self.menu(tabs, tab_changed))
            _, keys = pages[self.tab]
            if self.category == '마피아':
                box.add_item(discord.ui.TextDisplay('### 시간 설정\n다음 모집부터 서버 전체에 적용됩니다. 입력란을 비우면 기본 시간으로 돌아갑니다.'))
            for key in keys:
                if not self.access[key]:
                    continue
                field, value = FIELDS[key], self.draft[key]
                suffix = ' · 변경 예정' if key in self.changed() else ''
                scope = ' · 봇 전체 공통' if field.scope == 'global' else ''
                box.add_item(discord.ui.TextDisplay(f'**{field.label}{scope}{suffix}**'))
                if field.multiple:
                    ids = list(value)
                    if field.kind == 'role':
                        ids.sort(key=lambda uid: getattr(self.guild.get_role(uid), 'position', -1), reverse=True)
                    total = max(1, (len(ids) + PAGE_SIZE - 1) // PAGE_SIZE)
                    self.page = min(self.page, total - 1)
                    for index, uid in enumerate(ids[self.page * PAGE_SIZE:(self.page + 1) * PAGE_SIZE], self.page * PAGE_SIZE + 1):
                        async def remove(interaction, k=key, target=uid):
                            if not self.feature.allowed(interaction, FIELDS[k].permission):
                                await interaction.response.send_message('변경 권한이 없습니다.', ephemeral=True)
                                return
                            self.draft[k] = [v for v in self.draft[k] if v != target]
                            self.revision += 1
                            await self.redraw(interaction)
                        box.add_item(discord.ui.Section(discord.ui.TextDisplay(f'{index}. {self.display(key, uid)}'), accessory=self.button('✕', remove)))
                    if not ids:
                        box.add_item(discord.ui.TextDisplay('없음'))
                    async def previous(interaction):
                        self.page -= 1
                        self.revision += 1
                        await self.redraw(interaction)
                    async def following(interaction):
                        self.page += 1
                        self.revision += 1
                        await self.redraw(interaction)
                    box.add_item(discord.ui.ActionRow(self.button('◀ 이전', previous, disabled=self.page == 0), self.button(f'{self.page + 1}/{total}', previous, disabled=True), self.button('다음 ▶', following, disabled=self.page + 1 == total)))
                    box.add_item(self.reference_picker(key, adding=True))
                elif field.kind in ('message', 'timer'):
                    async def edit(interaction, k=key):
                        if not self.feature.allowed(interaction, FIELDS[k].permission):
                            await interaction.response.send_message('변경 권한이 없습니다.', ephemeral=True)
                            return
                        await interaction.response.send_modal(TextModal(self, k))
                    box.add_item(discord.ui.Section(discord.ui.TextDisplay(self.display(key, value)), accessory=self.button('수정', edit)))
                    if key == 'welcome' and value:
                        preview = render_verification_welcome(value, self.user_id)
                        box.add_item(discord.ui.TextDisplay('**미리보기 · 본인 기준**\n' + preview[:650]))
                elif field.kind == 'toggle':
                    async def toggle(interaction, k=key):
                        self.draft[k] = not self.draft[k]
                        self.revision += 1
                        await self.redraw(interaction)
                    box.add_item(discord.ui.Section(discord.ui.TextDisplay(self.display(key, value)), accessory=self.button('켜기 / 끄기', toggle)))
                else:
                    if value and ('확인 불가' in self.display(key, value)):
                        box.add_item(discord.ui.TextDisplay(self.display(key, value)))
                    box.add_item(self.reference_picker(key))
            if self.category == '기타' and keys == ['raid_log']:
                box.add_item(discord.ui.TextDisplay(self.feature.info(self.guild.id)))
            if self.category == '인증':
                box.add_item(discord.ui.TextDisplay('/인증에서 나이·성별을 선택하고 전송하면 공통 역할 3개와 선택 역할 2개를 지급합니다.\n환영 메시지의 {user}는 인증한 유저 멘션이며, 지정한 메인채팅방에 전송됩니다.'))
            if self.category == '후원역할' and self.tab == 0 and self.base['_legacy_tiers']:
                old = '\n'.join(f'{amount:,}원: <@&{role}>' for amount, role in self.base['_legacy_tiers'])
                box.add_item(discord.ui.TextDisplay('**기존 다른 금액 단계**\n' + old[:700] + '\n금액별 역할을 변경·적용하면 기존 단계 전체를 위 5개 금액 설정으로 교체합니다.'))
        if self.status:
            box.add_item(discord.ui.TextDisplay(self.status[:900]))
        count = len(self.changed())
        if self.category in ('후원', '후원역할'):
            async def reapply(interaction):
                await self.apply_changes(interaction, refresh_only=True)
            box.add_item(discord.ui.ActionRow(self.button('저장값 다시 반영', reapply, disabled=bool(count))))
        box.add_item(discord.ui.TextDisplay(f'변경 예정 {count}개 · 적용 시 모든 페이지의 변경을 저장합니다.\n취소하거나 15분 동안 조작하지 않으면 임시 변경을 버립니다.'))
        box.add_item(discord.ui.ActionRow(self.button('취소', self.cancel), self.button('적용', self.apply_changes, style=discord.ButtonStyle.primary, disabled=not count)))
        self.add_item(box)

    async def cancel(self, interaction):
        self.closed, self.status = True, '취소했습니다. 기존 설정을 유지합니다.'
        self.draft = copy.deepcopy(self.base)
        await self.redraw(interaction)
        self.stop()

    async def apply_changes(self, interaction, refresh_only=False):
        await interaction.response.defer(ephemeral=True)
        self.busy = True
        try:
            async with asyncio.timeout(120):
                changed = await self.feature.apply(self, interaction)
                if refresh_only:
                    changed = {k for _, keys in PAGES[self.category] for k in keys if self.feature.allowed(interaction, FIELDS[k].permission)}
        except (ValueError, sqlite3.Error, discord.HTTPException, TimeoutError) as exc:
            self.busy = False
            self.status = str(exc) if isinstance(exc, ValueError) else f'저장하지 못했습니다. ({type(exc).__name__})'
            self.build()
            await interaction.edit_original_response(view=self, allowed_mentions=discord.AllowedMentions.none())
            return
        self.closed = True
        self.status = '저장된 현재 설정으로 자동 기능을 다시 반영 중입니다.' if refresh_only else f'설정 {len(changed)}개를 저장했습니다. 관련 자동 기능을 갱신 중입니다.'
        self.build()
        try:
            await interaction.edit_original_response(view=self, allowed_mentions=discord.AllowedMentions.none())
        except discord.HTTPException:
            LOG.warning('설정 저장 메시지 갱신 실패 · 자동 반영은 계속합니다.')
        try:
            async with asyncio.timeout(600):
                problems = await self.feature.refresh(self.guild, changed)
            self.status = '설정 적용 완료. 자동 역할·닉네임 작업이 필요한 경우 순서대로 처리됩니다.'
            if problems:
                self.pending_refresh = changed
                self.status = '설정 저장 완료 · 일부 자동 반영 확인 필요\n' + '\n'.join(problems)
        except Exception as exc:
            LOG.exception('설정 저장 후 자동 반영 실패')
            self.pending_refresh = changed
            self.status = f'설정은 저장됐습니다. 자동 반영을 완료하지 못했습니다. ({type(exc).__name__})'
        self.busy = False
        self.build()
        try:
            await interaction.edit_original_response(view=self, allowed_mentions=discord.AllowedMentions.none())
        except discord.HTTPException:
            LOG.warning('설정 패널 완료 메시지를 갱신하지 못했습니다.')

    async def retry_refresh(self, interaction):
        if not await self.retry_authorized(interaction):
            return
        self.busy = True
        await interaction.response.defer(ephemeral=True)
        changed = set(self.pending_refresh)
        try:
            async with asyncio.timeout(600):
                problems = await self.feature.refresh(self.guild, changed)
            self.status = '자동 반영을 다시 요청했습니다.' if not problems else '설정은 저장되어 있습니다. 확인 필요:\n' + '\n'.join(problems)
            if not problems:
                self.pending_refresh.clear()
        except Exception as exc:
            LOG.exception('설정 자동 반영 재시도 실패')
            self.status = f'설정은 저장되어 있습니다. 자동 반영 실패: {type(exc).__name__}'
        finally:
            self.busy = False
        self.build()
        await interaction.edit_original_response(view=self, allowed_mentions=discord.AllowedMentions.none())

    async def on_timeout(self):
        if self.busy or self.closed:
            return
        self.closed = True
        self.draft = copy.deepcopy(self.base)
        self.status = '시간이 만료되어 임시 변경을 취소했습니다. /설정패널로 다시 열어 주세요.'
        self.build()
        if self.message:
            try:
                await self.message.edit(view=self, allowed_mentions=discord.AllowedMentions.none())
            except discord.HTTPException:
                pass

    async def on_error(self, interaction, error, item):
        LOG.error('설정 패널 오류', exc_info=error)
        self.busy = False
        if not interaction.response.is_done():
            await interaction.response.send_message('처리하지 못했습니다. 패널을 다시 열어 확인해 주세요.', ephemeral=True)
        else:
            await interaction.followup.send('처리하지 못했습니다. 패널을 다시 열어 저장 상태를 확인해 주세요.', ephemeral=True)


def install(bot, ns):
    feature = PanelFeature(bot, ns)
    bot.mafia_timers = feature.mafia_timers

    @bot.tree.command(name='설정패널', description='·')
    @app_commands.guild_only()
    async def open_panel(interaction: discord.Interaction):
        if not feature.allowed(interaction, 'manager'):
            await interaction.response.send_message('도화 소유자 또는 지정된 서버장만 사용할 수 있습니다.', ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True)
        feature.initialize()
        panel = Panel(feature, interaction)
        panel.message = await interaction.followup.send(view=panel, ephemeral=True, wait=True, allowed_mentions=discord.AllowedMentions.none())

    for name in REPLACED:
        bot.tree.remove_command(name)
    import verification
    feature.verification = verification.install(bot, feature)
    import member_logs
    feature.member_logs = member_logs.install(bot, ns['database'], feature)
    return feature
