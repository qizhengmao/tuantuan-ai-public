import json

import pytest

from src.pet_settings import PetSettingsStore


@pytest.mark.parametrize('skin_id,name,symbol', [
    ('builtin', '小蓝 · 像素伙伴', 'pixel-bot'),
    ('builtin-cat', '奶糖 · 像素猫', 'pixel-cat'),
    ('builtin-orb', '云团 · 云朵伙伴', 'cloud-orb'),
    ('builtin-tuan', '团团 · 云朵帽衫', 'mint-friend'),
    ('builtin-ling', '铃音 · 青绿双马尾', 'mint-ling'),
])
def test_builtin_selection_survives_restart_without_any_asset(tmp_path, skin_id, name, symbol):
    store = PetSettingsStore(tmp_path)
    result = store.save({'skin_id': skin_id})
    assert result['settings']['skin_id'] == skin_id
    restarted = PetSettingsStore(tmp_path)
    public = restarted.public()
    assert public['settings']['skin_id'] == skin_id
    assert public['settings']['skin_name'] == name
    assert public['settings']['skin_url'] == ''
    selected = next(skin for skin in public['skins'] if skin['id'] == skin_id)
    assert selected == {'id': skin_id, 'name': name, 'url': '', 'builtin': True, 'symbol': symbol}
    assert restarted.asset(skin_id) is None
    assert not restarted.skins.exists()


@pytest.mark.parametrize('invalid', [
    [], {}, True, None, 42, 'builtin-other', 'builtin-cat/../../outside',
    'builtin-orb.svg', 'BUILTIN-CAT', '<svg onload=alert(1)>',
])
def test_unknown_or_non_string_builtin_selection_is_rejected_without_changing_current(tmp_path, invalid):
    store = PetSettingsStore(tmp_path)
    store.save({'skin_id': 'builtin-cat'})
    before = store.path.read_bytes()
    with pytest.raises(ValueError): store.save({'skin_id': invalid})
    assert store.path.read_bytes() == before
    assert PetSettingsStore(tmp_path).load()['skin_id'] == 'builtin-cat'


@pytest.mark.parametrize('invalid', [[], {}, True, None, 'builtin-invalid'])
def test_corrupt_persisted_skin_id_falls_back_to_default_companion(tmp_path, invalid):
    store = PetSettingsStore(tmp_path)
    store.directory.mkdir(parents=True)
    store.path.write_text(json.dumps({'skin_id': invalid, 'context_days': 5}), encoding='utf-8')
    assert store.load()['skin_id'] == 'builtin-tuan'
    assert store.load()['context_days'] == 5


def test_public_builtin_records_are_fresh_and_cannot_mutate_registry(tmp_path):
    store = PetSettingsStore(tmp_path)
    first = store.public()
    first['skins'][1]['name'] = 'changed'
    first['skins'][1]['symbol'] = 'untrusted'
    assert store.public()['skins'][1]['name'] == '奶糖 · 像素猫'
    assert store.public()['skins'][1]['symbol'] == 'pixel-cat'


def test_switching_back_to_builtin_keeps_imported_image_and_original(tmp_path):
    from PIL import Image
    source = tmp_path / 'my-pet.png'
    Image.new('RGBA', (8, 8), (10, 120, 250, 180)).save(source)
    original = source.read_bytes()
    store = PetSettingsStore(tmp_path / 'app')
    imported = store.import_skin(source)['settings']['skin_id']
    asset = store.asset(imported)
    store.save({'skin_id': 'builtin-orb'})
    assert source.read_bytes() == original and asset.read_bytes() == original
    assert len(store.public()['skins']) == 6
    assert store.save({'skin_id': imported})['settings']['skin_id'] == imported
