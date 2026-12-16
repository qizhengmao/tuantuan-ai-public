from webview.window import FixPoint
from io import BytesIO
import json
from pathlib import Path
import sys
import types

from PIL import Image, features
import pytest

from src.pet_desktop import COLLAPSED, MENU, EXPANDED, PetDesktopApi
from src.pet_settings import PetSettingsStore


def picture(path, *, format='PNG', size=(8,8)):
    Image.new('RGBA',size,(10,100,220,180)).convert('RGB' if format=='JPEG' else 'RGBA').save(path,format=format)
    return path


@pytest.mark.parametrize('format,extension',[('PNG','.png'),('GIF','.gif'),('WEBP','.webp')])
def test_skin_import_uses_verified_format_and_copies_without_touching_original(tmp_path,format,extension):
    if format=='WEBP' and not features.check('webp'):
        pytest.skip('Pillow WebP support not installed')
    source=picture(tmp_path/'chosen.wrong-extension',format=format)
    original=source.read_bytes()
    store=PetSettingsStore(tmp_path/'application')
    result=store.import_skin(source)
    skin_id=result['settings']['skin_id']; asset=store.asset(skin_id)
    assert asset.suffix==extension
    assert asset.read_bytes()==original and source.read_bytes()==original
    assert asset.parent==store.skins
    assert result['settings']['skin_url']==f'/api/pet/skins/{skin_id}/asset'


def test_skin_validation_and_storage_use_same_byte_snapshot_when_source_changes(tmp_path,monkeypatch):
    source=picture(tmp_path/'source.png'); original=source.read_bytes()
    actual_open=Image.open; calls=[]
    def validating_open(value,*args,**kwargs):
        assert isinstance(value,BytesIO)
        calls.append(value.getvalue())
        # An external actor replaces the user-selected pathname after capture.
        source.write_bytes(b'<html>changed after the one bounded read</html>')
        return actual_open(value,*args,**kwargs)
    monkeypatch.setattr('src.pet_settings.Image.open',validating_open)
    store=PetSettingsStore(tmp_path/'app')
    result=store.import_skin(source)
    assert store.asset(result['settings']['skin_id']).read_bytes()==original
    assert calls and all(value==original for value in calls)


@pytest.mark.parametrize('payload',[b'<svg xmlns="http://www.w3.org/2000/svg"></svg>',b'<html>not an image</html>',b'',b'PNG not really PNG'])
def test_skin_rejects_disguised_active_content_and_invalid_images(tmp_path,payload):
    path=tmp_path/'looks-like.png';path.write_bytes(payload)
    store=PetSettingsStore(tmp_path/'app')
    with pytest.raises(ValueError):store.import_skin(path)
    assert store.load()['skin_id']=='builtin-tuan'
    assert not store.skins.exists()


def test_skin_rejects_jpeg_oversize_dimensions_and_truncation(tmp_path):
    store=PetSettingsStore(tmp_path/'app')
    jpeg=picture(tmp_path/'jpeg.png',format='JPEG')
    wide=picture(tmp_path/'wide.png',size=(4097,1))
    truncated=picture(tmp_path/'broken.png');truncated.write_bytes(truncated.read_bytes()[:40])
    for source in (jpeg,wide,truncated):
        with pytest.raises(ValueError):store.import_skin(source)
    assert not store.skins.exists()


def test_skin_input_read_is_bounded_and_rejects_too_many_frames(tmp_path):
    store=PetSettingsStore(tmp_path/'app')
    huge=tmp_path/'huge.png'
    with huge.open('wb') as output:
        output.seek(20*1024*1024);output.write(b'x')
    with pytest.raises(ValueError):store.import_skin(huge)
    frames=[Image.new('RGB',(2,2),(index%256,index//256,0)) for index in range(301)]
    animated=tmp_path/'long.gif'
    frames[0].save(animated,save_all=True,append_images=frames[1:],format='GIF',duration=10,optimize=False)
    with pytest.raises(ValueError):store.import_skin(animated)


@pytest.mark.parametrize('skin_id',['../settings','../../outside','/absolute',r'..\outside','A'*24,'f'*23,'https://example.test/pet.png',None])
def test_skin_ids_cannot_traverse_paths(tmp_path,skin_id):
    store=PetSettingsStore(tmp_path)
    assert store.asset(skin_id) is None
    with pytest.raises(ValueError):store.save({'skin_id':skin_id})


def test_skin_directory_symlink_inside_project_is_rejected(tmp_path):
    store=PetSettingsStore(tmp_path)
    (tmp_path/'data').mkdir(); unrelated=tmp_path/'unrelated';unrelated.mkdir()
    try:
        store.directory.symlink_to(unrelated,target_is_directory=True)
    except OSError:
        pytest.skip('Platform does not permit creating directory links')
    source=picture(tmp_path/'chosen.png')
    with pytest.raises(ValueError):store.import_skin(source)
    assert list(unrelated.iterdir())==[]
    assert store.public()['settings']['skin_id']=='builtin-tuan'


@pytest.mark.parametrize('value',[0,8,-1,True,False,1.5,'3',None])
def test_context_days_rejects_values_outside_integer_one_to_seven(tmp_path,value):
    store=PetSettingsStore(tmp_path)
    with pytest.raises(ValueError):store.save({'context_days':value})
    assert store.load()['context_days']==3


@pytest.mark.parametrize('value',[1,7])
def test_valid_days_and_preferences_survive_new_store(tmp_path,value):
    store=PetSettingsStore(tmp_path)
    result=store.save({'context_days':value,'always_on_top':False,'scale':1.6,'ignored_unknown':'ignored'})
    assert result['settings']['context_days']==value
    assert PetSettingsStore(tmp_path).load()=={'skin_id':'builtin-tuan','context_days':value,'always_on_top':False,'scale':1.6}


@pytest.mark.parametrize('scale',[True,float('nan'),float('inf'),.79,1.61,'1'])
def test_invalid_scale_does_not_change_saved_preferences(tmp_path,scale):
    store=PetSettingsStore(tmp_path)
    with pytest.raises(ValueError):store.save({'scale':scale})
    assert store.load()['scale']==1


def test_corrupt_settings_and_non_object_skin_metadata_degrade_to_builtin(tmp_path):
    store=PetSettingsStore(tmp_path)
    store.directory.mkdir(parents=True)
    store.path.write_text('{broken',encoding='utf-8')
    assert store.public()['settings']['context_days']==3
    store.skins.mkdir(); skin='a'*24
    picture(store.skins/(skin+'.png'))
    (store.skins/(skin+'.json')).write_text('[]')
    store.path.write_text(json.dumps({'context_days':99,'always_on_top':'yes','scale':False}))
    assert store.public()['skins']==[
        {'id':'builtin','name':'小蓝 · 像素伙伴','url':'','builtin':True,'symbol':'pixel-bot'},
        {'id':'builtin-cat','name':'奶糖 · 像素猫','url':'','builtin':True,'symbol':'pixel-cat'},
        {'id':'builtin-orb','name':'云团 · 云朵伙伴','url':'','builtin':True,'symbol':'cloud-orb'},
        {'id':'builtin-tuan','name':'团团 · 云朵帽衫','url':'','builtin':True,'symbol':'mint-friend'},
        {'id':'builtin-ling','name':'铃音 · 青绿双马尾','url':'','builtin':True,'symbol':'mint-ling'},
    ]
    assert store.load()['context_days']==3


class FakeWindow:
    def __init__(self,x=1200,y=700,scale=1.0):
        self.x,self.y=x,y
        self.width,self.height=COLLAPSED
        self.moves=[];self.resizes=[];self.destroyed=0;self.on_top=True;self.dialog_result=None
        self.native=types.SimpleNamespace(_scale=scale)

    def resize(self,width,height,fix_point):
        self.resizes.append((width,height,fix_point))
        if fix_point & FixPoint.EAST:self.x-=width-self.width
        if fix_point & FixPoint.SOUTH:self.y-=height-self.height
        self.width,self.height=width,height

    def move(self,x,y):
        self.moves.append((x,y));self.x,self.y=x,y

    def destroy(self):self.destroyed+=1
    def create_file_dialog(self,*args,**kwargs):return self.dialog_result


def fake_screen(x,y,width,height,*,work=None,scale=1.0):
    """WinForms screen bounds/work area are physical even when scale says 1."""
    left,top,right,bottom=work or (x,y,x+width,y+height)
    frame=types.SimpleNamespace(X=left,Y=top,Width=right-left,Height=bottom-top,
        Left=left,Top=top,Right=right,Bottom=bottom)
    return types.SimpleNamespace(x=x,y=y,width=width,height=height,frame=frame,scale=scale)


@pytest.fixture
def fake_webview(monkeypatch):
    module=types.SimpleNamespace(FileDialog=types.SimpleNamespace(OPEN=1),
        screens=[fake_screen(-1920,0,1920,1080),fake_screen(0,0,1920,1080)])
    monkeypatch.setitem(sys.modules,'webview',module)
    return module


def test_expand_and_collapse_preserve_southeast_anchor_on_negative_monitor(tmp_path,fake_webview):
    api=PetDesktopApi(tmp_path);window=FakeWindow(-200,700);api.attach(window)
    api._placed=True  # User already initialized the pet and moved it to this monitor.
    anchor=(window.x+window.width,window.y+window.height)
    assert api.set_pet_expanded(True)=={'ok':True,'expanded':True}
    assert (window.width,window.height)==EXPANDED
    assert (window.x+window.width,window.y+window.height)==anchor
    assert window.resizes[-1][2]==FixPoint.SOUTH|FixPoint.EAST
    api.set_pet_expanded(True)
    assert len(window.resizes)==1
    api.set_pet_expanded(False)
    assert (window.x+window.width,window.y+window.height)==anchor
    assert (window.width,window.height)==COLLAPSED


def test_expand_near_monitor_boundary_stays_on_original_anchor_monitor(tmp_path,fake_webview):
    api=PetDesktopApi(tmp_path);window=FakeWindow(20,700);api.attach(window)
    api._placed=True
    api.set_pet_expanded(True)
    assert window.x==0  # New center is negative; the old anchor is on monitor 2.
    assert window.x+window.width<=1920
    assert window.y+window.height<=1080


def test_move_clamps_negative_top_monitor_and_empty_screens_are_tolerated(tmp_path,fake_webview):
    fake_webview.screens=[fake_screen(-1600,-900,1600,900)]
    api=PetDesktopApi(tmp_path);window=FakeWindow(-1500,-800);api.attach(window)
    assert api.move_pet(-1000,-1000)['ok']
    assert (window.x,window.y)==(-1600,-900)
    assert api.move_pet(3000,2000)['ok']
    assert window.x+window.width==0
    assert window.y+window.height==0
    fake_webview.screens=[]
    assert api.move_pet(-1,-1)['ok']


@pytest.mark.parametrize('scale',[1.25,1.5,2.0])
def test_initial_placement_converts_physical_work_area_using_window_dpi(tmp_path,fake_webview,scale):
    # This is the real failure shape: the screen claims scale 1.0 while the
    # window converts logical positions to physical positions at 125% or more.
    fake_webview.screens=[fake_screen(0,0,1920,1200,work=(0,0,1920,1140),scale=1.0)]
    api=PetDesktopApi(tmp_path);window=FakeWindow(200,200,scale=scale);api.attach(window)
    window.width,window.height=121,120  # Initial WinForms border conversion shrank the viewport.
    assert api.place_initial()['ok']
    assert window.resizes[0]==(*COLLAPSED,FixPoint.NORTH|FixPoint.WEST)
    assert (window.width,window.height)==COLLAPSED
    assert (window.x,window.y)==(int(1920/scale-136-32),int(1140/scale-156-32))
    assert window.x*scale>=0 and window.y*scale>=0
    assert (window.x+window.width)*scale<=1920-32*scale
    assert (window.y+window.height)*scale<=1140-32*scale


def test_initial_placement_without_attached_window_is_explicit_failure(tmp_path,fake_webview):
    assert PetDesktopApi(tmp_path).place_initial()['ok'] is False


def test_qt_work_area_is_already_logical_and_excludes_the_taskbar(tmp_path,fake_webview):
    rectangle=types.SimpleNamespace(x=lambda:0,y=lambda:0,width=lambda:1536,height=lambda:912)
    fake_webview.screens=[types.SimpleNamespace(x=0,y=0,width=1536,height=960,scale=1.25,
        frame=types.SimpleNamespace(availableGeometry=lambda:rectangle))]
    api=PetDesktopApi(tmp_path);window=FakeWindow();api.attach(window)
    assert api.place_initial()['ok']
    assert (window.x,window.y)==(1368,724)
    assert api.set_pet_mode('menu')['ok']
    assert (window.width,window.height)==MENU
    assert (window.x+window.width,window.y+window.height)==(1504,880)
    assert api.move_pet(500,500)['ok']
    assert (window.x+window.width,window.y+window.height)==(1536,912)


def test_native_geometry_transaction_dispatches_before_acquiring_lock(tmp_path,fake_webview):
    api=PetDesktopApi(tmp_path);window=FakeWindow();api.attach(window)
    class Dispatcher:
        active=False
        calls=0
        def is_gui_thread(self): return self.active
        def call(self,fn):
            assert not api._lock._is_owned()
            self.calls+=1; self.active=True
            try:return fn()
            finally:self.active=False
    dispatcher=Dispatcher();api._gui_dispatcher=dispatcher
    api.place_initial()
    api.set_pet_mode('menu')
    api.move_pet(-10,-10)
    assert dispatcher.calls==3
    assert (window.width,window.height)==MENU


def test_125_percent_expand_and_collapse_keep_the_visible_physical_anchor(tmp_path,fake_webview):
    fake_webview.screens=[fake_screen(0,0,1920,1200,work=(0,0,1920,1140))]
    api=PetDesktopApi(tmp_path);window=FakeWindow(scale=1.25);api.attach(window)
    api.place_initial()
    assert (window.x,window.y)==(1368,724)
    anchor=((window.x+window.width)*1.25,(window.y+window.height)*1.25)
    api.set_pet_expanded(True)
    assert (window.x,window.y)==(1074,240)
    assert ((window.x+window.width)*1.25,(window.y+window.height)*1.25)==anchor
    api.set_pet_expanded(False)
    assert (window.x,window.y)==(1368,724)


@pytest.mark.parametrize('scale',[1.0,1.25,1.5,2.0])
def test_hover_uses_compact_menu_then_panel_and_preserves_anchor(tmp_path,fake_webview,scale):
    fake_webview.screens=[fake_screen(0,0,2560,1600,work=(0,0,2560,1540))]
    api=PetDesktopApi(tmp_path);window=FakeWindow(scale=scale);api.attach(window)
    api.place_initial()
    anchor=(window.x+window.width,window.y+window.height)
    for mode,size in [('menu',MENU),('panel',EXPANDED),('menu',MENU),('collapsed',COLLAPSED)]:
        assert api.set_pet_mode(mode)=={'ok':True,'mode':mode,'expanded':mode!='collapsed'}
        assert (window.width,window.height)==size
        assert (window.x+window.width,window.y+window.height)==anchor
        count=len(window.resizes)
        assert api.set_pet_mode(mode)['ok']
        assert len(window.resizes)==count
    diagnostic=json.loads((tmp_path/'output/pet-window-state.json').read_text())
    assert diagnostic['mode']=='collapsed'


def test_early_hover_and_late_loaded_leave_compact_menu_in_place(tmp_path,fake_webview):
    api=PetDesktopApi(tmp_path);window=FakeWindow(scale=1.25);api.attach(window)
    assert api.set_pet_mode('menu')['ok']
    assert (window.width,window.height)==MENU
    api.move_pet(-20,-20)
    before=(window.x,window.y,len(window.resizes))
    assert api.place_initial()['ok']
    assert (window.x,window.y,len(window.resizes))==before
    assert api.get_pet_settings()['surface']['applied'] is False


@pytest.mark.parametrize('mode',[None,True,[],{},'expanded','Menu',''])
def test_unknown_pet_modes_never_resize(tmp_path,fake_webview,mode):
    api=PetDesktopApi(tmp_path);window=FakeWindow();api.attach(window)
    assert api.set_pet_mode(mode)['ok'] is False
    assert window.resizes==[]


@pytest.mark.parametrize('scale',[1.25,1.5,2.0])
def test_drag_clamps_to_work_area_once_without_an_extra_taskbar_deduction(tmp_path,fake_webview,scale):
    fake_webview.screens=[fake_screen(0,0,1920,1200,work=(0,0,1920,1140),scale=2.75)]
    api=PetDesktopApi(tmp_path);window=FakeWindow(10,10,scale=scale);api.attach(window)
    assert api.move_pet(3000,3000)['ok']
    assert (window.x,window.y)==(int(1920/scale-136),int(1140/scale-156))
    assert (window.x+window.width)*scale<=1920
    assert (window.y+window.height)*scale<=1140
    # WorkingArea has already removed the taskbar: no additional 40-pixel gap.
    assert 1140-(window.y+window.height)*scale<scale


def test_negative_monitor_work_area_and_dpi_share_one_coordinate_space(tmp_path,fake_webview):
    fake_webview.screens=[fake_screen(-1920,-1080,1920,1080,work=(-1920,-1080,0,-60),scale=1.0)]
    api=PetDesktopApi(tmp_path);window=FakeWindow(-1000,-400,scale=1.25);api.attach(window)
    assert api.place_initial()['ok']
    assert (window.x,window.y)==(-168,-236)
    api.move_pet(-3000,-3000)
    assert (window.x,window.y)==(-1536,-864)
    api.move_pet(3000,3000)
    assert (window.x,window.y)==(-136,-204)
    assert (window.y+window.height)*1.25==-60


def test_neighboring_monitors_use_current_window_scale_not_screen_scale(tmp_path,fake_webview):
    fake_webview.screens=[fake_screen(-1920,0,1920,1200,scale=2.0),
        fake_screen(0,0,2560,1600,work=(0,0,2560,1536),scale=1.0)]
    api=PetDesktopApi(tmp_path);window=FakeWindow(20,100,scale=1.5);api.attach(window)
    api._placed=True
    api.set_pet_expanded(True)
    # Its new center is on the left monitor; its old bottom-right anchor is
    # on the right. Screen.scale values must not change that physical identity.
    assert window.x==0
    assert (window.x+window.width)*1.5<=2560
    assert (window.y+window.height)*1.5<=1536


def test_expansion_retains_target_monitor_if_current_window_dpi_changes(tmp_path,fake_webview):
    fake_webview.screens=[fake_screen(0,0,1920,1080,work=(0,0,1920,1040),scale=1.0),
        fake_screen(1920,0,2560,1500,work=(1920,0,4480,1440),scale=1.0)]

    class DpiChangingWindow(FakeWindow):
        def resize(self,width,height,fix_point):
            scale=self.native._scale
            super().resize(width,height,fix_point)
            # The window crosses the monitor boundary while expanding.
            # Physical geometry stays fixed while logical getters change basis.
            physical=tuple(value*scale for value in (self.x,self.y,self.width,self.height))
            self.native._scale=1.0
            self.x,self.y,self.width,self.height=physical

    window=DpiChangingWindow(2050/1.5-136,1200/1.5-156,scale=1.5)
    api=PetDesktopApi(tmp_path);api.attach(window)
    api._placed=True
    api.set_pet_expanded(True)
    # Old physical anchor x≈2050 belongs to monitor 2 even though the old
    # logical anchor x≈1367 would incorrectly pick monitor 1 at the new DPI.
    assert window.x>=1920
    assert window.x+window.width<=4480
    assert window.y+window.height<=1440


def test_delayed_loaded_callback_preserves_expanded_user_position(tmp_path,fake_webview):
    api=PetDesktopApi(tmp_path);window=FakeWindow(scale=1.25);api.attach(window)
    # pywebviewready can reach the JS bridge before the native loaded callback.
    assert api.set_pet_expanded(True)=={'ok':True,'expanded':True}
    assert api._placed is True
    assert window.resizes[0][2]==FixPoint.NORTH|FixPoint.WEST
    api.move_pet(-40,-30)
    state=(window.x,window.y,window.width,window.height)
    counts=(len(window.moves),len(window.resizes))
    assert api.place_initial()['ok']
    assert api.place_initial()['ok']
    assert api._expanded is True
    assert (window.x,window.y,window.width,window.height)==state
    assert (len(window.moves),len(window.resizes))==counts


@pytest.mark.parametrize('work_width,work_height,expected_size',[
    (1920,1040,(430,504)),
    (720,1000,(344,484)),
])
def test_200_percent_short_work_area_fits_expanded_panel(tmp_path,fake_webview,work_width,work_height,expected_size):
    fake_webview.screens=[fake_screen(0,0,work_width,work_height+60,
        work=(0,0,work_width,work_height),scale=1.0)]
    api=PetDesktopApi(tmp_path);window=FakeWindow(20,20,scale=2.0);api.attach(window)
    assert api.set_pet_expanded(True)['ok']
    assert (window.width,window.height)==expected_size
    assert window.x>=0 and window.y>=0
    assert (window.x+window.width)*2<=work_width
    assert (window.y+window.height)*2<=work_height
    before=(window.x,window.y,window.width,window.height)
    api.place_initial()  # A late loaded event must not restore oversized dimensions.
    assert (window.x,window.y,window.width,window.height)==before


@pytest.mark.parametrize('dx,dy',[(True,0),(0,None),(float('nan'),0),(0,float('inf')),(5001,0),(0,-5001)])
def test_invalid_window_moves_never_call_native_window(tmp_path,fake_webview,dx,dy):
    api=PetDesktopApi(tmp_path);window=FakeWindow();api.attach(window)
    assert not api.move_pet(dx,dy)['ok']
    assert window.moves==[]


def test_copy_is_clipboard_only_without_window_automation(tmp_path):
    copied=[];api=PetDesktopApi(tmp_path,clipboard_writer=copied.append)
    window=FakeWindow();api.attach(window)
    result=api.copy_text('draft for the user')
    assert result['ok'] and copied==['draft for the user']
    assert '粘贴发送' in result['message']
    assert not hasattr(api,'send_wechat_text')
    assert window.moves==[] and window.resizes==[] and window.destroyed==0
    for value in ('', '  ', 'a\0b', 'x'*20001, None):
        assert not api.copy_text(value)['ok']
    assert len(copied)==1


def test_cancel_import_and_invalid_settings_do_not_affect_window(tmp_path,fake_webview):
    api=PetDesktopApi(tmp_path)
    assert not api.set_pet_expanded(True)['ok']
    assert not api.set_pet_expanded('true')['ok']
    window=FakeWindow();api.attach(window)
    assert api.import_pet_skin()['cancelled']
    assert not api.save_pet_settings({'always_on_top':'yes'})['ok']
    assert window.on_top is True
    assert api.save_pet_settings({'always_on_top':False})['ok']
    assert window.on_top is False
    assert not api.copy_text('no clipboard configured')['ok']
    assert api.close_pet()['ok'] and window.destroyed==1
