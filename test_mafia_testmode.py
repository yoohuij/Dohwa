import asyncio
import runpy
import tempfile
from pathlib import Path
from types import SimpleNamespace as S
from unittest.mock import AsyncMock, MagicMock, patch

g=runpy.run_path(str(Path(__file__).with_name('mafia.py')),run_name='test')['load_night'].__globals__
d=g['discord']
client=d.Client(intents=d.Intents.default())
client.tree=d.app_commands.CommandTree(client)
client.owner_id=1
feature=g['register'](client)

async def checks():
    with tempfile.TemporaryDirectory() as tmp:
        g['DB_PATH']=Path(tmp)/'state.db'
        g['initialize_lobbies']()
        g['load_room_ids'](10)
        guild=S(id=10,default_role=MagicMock(spec=d.Role),me=MagicMock(spec=d.Member))
        guild.default_role.id=10
        guild.me.id=99
        members={}
        for uid in (1,2,3):
            m=MagicMock(spec=d.Member)
            m.id,m.guild,m.bot,m.voice=uid,guild,False,None
            m.display_name=f'Tester{uid}'
            m.edit=AsyncMock()
            members[uid]=m
        guild.get_member=lambda uid: guild.me if uid==99 else members.get(uid)
        guild.fetch_member=AsyncMock(side_effect=lambda uid: members[uid])
        guild.get_role=lambda uid:guild.default_role if uid==10 else None
        rooms={}
        messages={}
        count=[100]
        for index,kind in enumerate(('main','mafia','police','doctor','ghost','category','voice'),20):
            spec=d.VoiceChannel if kind=='voice' else d.CategoryChannel if kind=='category' else d.TextChannel
            room=MagicMock(spec=spec)
            room.id,room.guild=index,guild
            room.members=[]
            room.overwrites={guild.default_role:d.PermissionOverwrite(view_channel=kind=='main')}
            async def edit(room=room,**kwargs):
                room.overwrites=kwargs['overwrites']
            async def send(room=room,**kwargs):
                count[0]+=1
                message=S(id=count[0],embeds=[kwargs['embed']] if 'embed' in kwargs else [],edit=AsyncMock())
                messages[message.id]=message
                return message
            async def fetch(mid):
                return messages[mid]
            room.edit=AsyncMock(side_effect=edit)
            room.send=AsyncMock(side_effect=send)
            room.fetch_message=AsyncMock(side_effect=fetch)
            room.purge=AsyncMock()
            rooms[kind]=room
            g['save_room_id'](10,kind,index)
        guild.get_channel=lambda cid:next((r for r in rooms.values() if r.id==cid),None)
        guild.fetch_channels=AsyncMock(return_value=list(rooms.values()))
        client.get_channel=guild.get_channel
        g['save_main_channel'](10,rooms['main'].id)
        g['save_night'](10,{'phase':'idle'})
        def interaction(uid=1):
            state=g['load_night'](10)
            return S(user=members[uid],guild=guild,guild_id=10,permissions=S(manage_guild=False),
                channel=rooms['main'],channel_id=rooms['main'].id,message=S(id=state.get('test_panel_id')),
                response=S(defer=AsyncMock(),send_message=AsyncMock(),send_modal=AsyncMock()),followup=S(send=AsyncMock()))
        denied=interaction(2)
        await g['start_test'].callback(denied)
        assert not g['load_night'](10).get('test_mode')
        await g['start_test'].callback(interaction())
        state=g['load_night'](10)
        assert state['test_mode'] and state['alive']==[1]
        assert g['action_limit'](state,'mafia')==1 and g['winner_of'](state) is None
        assert all(not r.overwrites[guild.default_role].view_channel for r in rooms.values())
        assert all(r.overwrites[members[1]].view_channel for r in rooms.values())
        assert not await feature.command_check(interaction(3))
        for target in ('night','meeting','voting','defense'):
            await g['test_phase'](interaction(),target)
            state=g['load_night'](10)
            assert state['phase']==target
        assert state['day']==2
        await g['test_phase'](interaction(),'night')
        await g['test_phase'](interaction(),'meeting')
        assert rooms['main'].send.call_args.kwargs['content']=='# 3일차 아침이 밝았습니다'
        await g['test_phase'](interaction(),'meeting')
        assert g['load_night'](10)['day']==3
        await g['test_phase'](interaction(),'defense')
        state=g['load_night'](10)
        state['deadline']=0
        g['save_night'](10,state)
        await g['tick_game'](10)
        assert g['load_night'](10)['phase']=='defense'
        await g['manage_testers'].callback(interaction(),'추가',members[2])
        state=g['load_night'](10)
        assert 2 in state['test_members'] and 2 in g['tester_ids'](10)
        for role in ('mafia','police','doctor','citizen','tester'):
            modal=g['TestRoleModal'](g['load_night'](10),2)
            modal.pick._values=[role]
            await modal.on_submit(interaction(2))
            assert g['load_night'](10)['assignments']['2']==role
            for kind in ('main','mafia','police','doctor','ghost'):
                expected=kind=='main' or role=='tester' or kind==role
                assert rooms[kind].overwrites[members[2]].view_channel==expected,(role,kind)
        await g['test_phase'](interaction(2),'night')
        state=g['load_night'](10)
        for kind in ('mafia','police','doctor'):
            g['validate_action'](state,2,kind)
        assert await g['mafia_admin_check'](interaction(2))
        state['assignments']['1']='doctor'
        g['mark_ghost'](state,1,'밤 사망')
        g['save_night'](10,state)
        with patch.dict(g, sync_game_voice=AsyncMock()) as _:
            await g['revive_test_player'].callback(interaction(2),members[1])
            assert g['sync_game_voice'].await_count==1
        revived=g['load_night'](10)
        assert 1 in revived['alive'] and '1' not in revived['ghosts']
        assert revived['assignments']['1']=='doctor' and revived['phase']=='night'
        assert rooms['doctor'].overwrites[members[1]].view_channel
        assert not rooms['ghost'].overwrites[members[1]].view_channel
        await g['revive_test_player'].callback(interaction(2),members[1])
        assert g['load_night'](10)['alive'].count(1)==1
        before=g['load_night'](10)
        await g['revive_test_player'].callback(interaction(3),members[1])
        await g['revive_test_player'].callback(interaction(2),members[3])
        assert g['load_night'](10)==before
        members[1].voice=S(channel=rooms['voice'],mute=False)
        for testing in (True, False):
            for phase,alive,muted in [('night',[1],True),('meeting',[1],False),('defense',[1],True),('meeting',[],True)]:
                voiced=dict(revived,test_mode=testing,phase=phase,alive=alive,speaker_id=2)
                with patch.dict(g,set_owned_mute=AsyncMock()):
                    await g['sync_member_voice'](members[1],voiced)
                    g['set_owned_mute'].assert_awaited_once_with(members[1],False if testing else muted)
        with patch.object(members[1], 'edit', AsyncMock()) as edit:
            members[1].voice.mute=True
            await g['sync_member_voice'](members[1],revived)
            edit.assert_not_awaited()
            members[1].voice.mute=False
            await g['set_owned_mute'](members[1],True)
            members[1].voice.mute=True
            await g['sync_member_voice'](members[1],revived)
            assert edit.await_args.kwargs['mute'] is False
        members[1].voice=None
        for kind in ('아침','밤'):
            await g['send_event'](rooms['main'],kind)
            sent=rooms['main'].send.call_args.kwargs
            assert sent['content'].startswith('# ') and sent['embed'].title is None
        state['police_submitted']=True
        g['ActionModal'](state,'police',2)
        oldmodal=g['TestRoleModal'](state,2)
        oldmodal.pick._values=['police']
        await g['manage_testers'].callback(interaction(),'삭제',members[2])
        await oldmodal.on_submit(interaction(2))
        assert '2' not in g['load_night'](10)['assignments']
        assert all(members[2] not in r.overwrites for r in rooms.values())
        await g['stop_test'].callback(interaction(2))
        assert g['load_night'](10)['test_mode']
        rooms['voice'].edit.side_effect=d.Forbidden(S(status=403,reason='forbidden'),'failed')
        await g['stop_test'].callback(interaction())
        assert g['load_night'](10)['test_ending']
        rooms['voice'].edit.side_effect=None
        await g['stop_test'].callback(interaction())
        assert g['load_night'](10)=={'phase':'idle'}
        await g['revive_test_player'].callback(interaction(),members[1])
        assert g['load_night'](10)=={'phase':'idle'}
        assert all(r.purge.await_count>=1 for k,r in rooms.items() if k not in ('voice','category'))
        for kind,room in rooms.items():
            ow=room.edit.call_args.kwargs['overwrites']
            assert set(ow)=={guild.default_role} and ow[guild.default_role].view_channel==(kind=='main')
        assert g['TestControlView']().is_persistent()
        commands = client.tree.get_commands()
        assert {'테스트시작','테스트종료','테스터','체크리스트','생존자현황'} <= {c.name for c in commands}
        assert not client.tree.get_command('마피아')
        assert all(c.description.startswith('(마피아 전용) ') for c in commands)

with patch('asyncio.get_running_loop',return_value=MagicMock()):
    coro=checks()
    try:coro.send(None)
    except StopIteration:pass
    else:raise AssertionError('Unexpected suspension')
print('PASS: one-person test, owner-only lifecycle, tester CRUD/revocation, all role views/actions, phase controls, frozen timer/winner, failed cleanup retry and permission restoration')
