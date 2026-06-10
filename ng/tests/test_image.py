import hashlib
import os

import pytest
import yaml

from pcocc.config.loader import resolve_path
from pcocc.errors import InvalidConfigurationError, ObjectNotFound, PcoccError
from pcocc.images.manager import ImageMgr
from pcocc.images.store import ObjectStore


def write_repos_config(tmp_path, filename, repos):
    """Writes a repos.yaml listing (name, repo_dir) pairs."""
    config_file = tmp_path / filename
    config_file.write_text(yaml.safe_dump(
        {'repos': [{'name': name, 'path': str(path)} for name, path in repos]}))
    return str(config_file)


@pytest.fixture
def mgr(fake_runner):
    return ImageMgr(resolve_path, fake_runner)


def test_init_mgr(datadir, tmp_path, mgr):
    repos1 = write_repos_config(tmp_path, 'repos1.yaml',
                                [('system', tmp_path / 'system-repo')])
    repos2 = write_repos_config(tmp_path, 'repos2.yaml',
                                [('user', tmp_path / 'user-repo')])

    mgr.load_repos(repos1, 'system')

    # Reload same repos
    with pytest.raises(PcoccError):
        mgr.load_repos(repos1, 'user')

    # Load badly formatted repos
    with pytest.raises(PcoccError):
        mgr.load_repos(str(datadir / 'repos_bad.yaml'), 'user')

    # Load other repos
    mgr.load_repos(repos2, None)

    assert [r.name for r in mgr.list_repos()] == ['system', 'user']
    assert [r.name for r in mgr.list_repos('system')] == ['system']
    assert mgr.list_repos('bogus') == []


def test_store_layout(tmp_path):
    """The on-disk layout must stay byte-compatible with legacy repos."""
    store = ObjectStore(str(tmp_path / 'repo'), 'test')

    # Repo skeleton
    assert (tmp_path / 'repo' / 'data').is_dir()
    assert (tmp_path / 'repo' / 'meta').is_dir()
    assert (tmp_path / 'repo' / '.tmp').is_dir()
    assert yaml.safe_load((tmp_path / 'repo' / '.config').read_text()) == {
        'version': 1}

    # Data blobs are content-addressed by sha256
    content = b'pcocc-test-data'
    blob_file = tmp_path / 'blob'
    blob_file.write_bytes(content)
    h = store.put_data_blob(str(blob_file))

    assert h == hashlib.sha256(content).hexdigest()
    blob_path = tmp_path / 'repo' / 'data' / h[:2] / h
    assert blob_path.read_bytes() == content

    # Metadata is hashed from "name\nrevision"
    meta = store.put_meta('myimage', 0, 'vm', [h], {})
    mh = hashlib.sha256(b'myimage\n0').hexdigest()
    meta_path = tmp_path / 'repo' / 'meta' / mh[:2] / mh
    assert meta_path.is_file()

    on_disk = yaml.safe_load(meta_path.read_text())
    assert on_disk['name'] == 'myimage'
    assert on_disk['revision'] == 0
    assert on_disk['kind'] == 'vm'
    assert on_disk['data_blobs'] == [h]
    assert meta['owner'] == on_disk['owner']


def test_store_meta_and_delete(tmp_path):
    store = ObjectStore(str(tmp_path / 'repo'), 'test')

    blob_file = tmp_path / 'blob'
    blob_file.write_bytes(b'data-rev')
    h = store.put_data_blob(str(blob_file))

    store.put_meta('img', 0, 'vm', [h], {})
    store.put_meta('img', 1, 'vm', [h], {})

    assert sorted(store.get_revisions('img')) == [0, 1]
    assert store.get_meta('img')['revision'] == 1
    assert store.get_meta('img', 0)['revision'] == 0

    with pytest.raises(ObjectNotFound):
        store.get_meta('missing')

    # Referencing a missing blob is rejected
    with pytest.raises(PcoccError):
        store.put_meta('img', 2, 'vm', ['0' * 64], {})

    store.delete('img')
    with pytest.raises(ObjectNotFound):
        store.get_revisions('img')


def test_store_garbage_collect(tmp_path):
    store = ObjectStore(str(tmp_path / 'repo'), 'test')

    used_file = tmp_path / 'used'
    used_file.write_bytes(b'used')
    unused_file = tmp_path / 'unused'
    unused_file.write_bytes(b'unused')

    used = store.put_data_blob(str(used_file))
    unused = store.put_data_blob(str(unused_file))
    store.put_meta('img', 0, 'vm', [used], {})

    leftover = store.tmp_file()

    store.garbage_collect()

    assert os.path.exists(store.get_obj_path('data', used))
    assert not os.path.exists(
        os.path.join(str(tmp_path / 'repo' / 'data'), unused[:2], unused))
    assert not os.path.exists(leftover)


@pytest.mark.parametrize('uri, expected', [
    ('img', ('img', None, None)),
    ('repo:img', ('img', 'repo', None)),
    ('img@3', ('img', None, 3)),
    ('repo:img@3', ('img', 'repo', 3)),
])
def test_parse_image_uri(uri, expected):
    assert ImageMgr.parse_image_uri(uri) == expected


def test_parse_image_uri_bad_revision():
    with pytest.raises(PcoccError, match='Bad revision'):
        ImageMgr.parse_image_uri('img@notanumber')


async def test_import_image(tmp_path, mgr, fake_runner):
    repos = write_repos_config(tmp_path, 'repos.yaml',
                               [('user', tmp_path / 'repo')])
    mgr.load_repos(repos, 'user')

    src = tmp_path / 'src.raw'
    src.write_bytes(b'rawdata')

    def fake_convert(argv):
        with open(argv[-1], 'wb') as f:
            f.write(b'converted-qcow2')
        return 0, '', ''

    fake_runner.respond_with(['qemu-img', 'convert'], fake_convert)

    meta = await mgr.import_image('vm', str(src), 'user:img')

    convert_calls = [c for c in fake_runner.calls if c[:2] == ['qemu-img',
                                                               'convert']]
    assert len(convert_calls) == 1
    assert convert_calls[0][2:6] == ['-f', 'raw', '-O', 'qcow2']
    assert convert_calls[0][6] == str(src)

    assert meta['name'] == 'img'
    assert meta['revision'] == 0
    assert meta['kind'] == 'vm'

    found_meta, data_path = mgr.get_image('user:img')
    assert found_meta['revision'] == 0
    with open(data_path, 'rb') as f:
        assert f.read() == b'converted-qcow2'

    # Importing again on the same name is refused
    with pytest.raises(PcoccError, match='already exists'):
        await mgr.import_image('vm', str(src), 'user:img')


async def test_export_image(tmp_path, mgr, fake_runner):
    repos = write_repos_config(tmp_path, 'repos.yaml',
                               [('user', tmp_path / 'repo')])
    mgr.load_repos(repos, 'user')

    blob = tmp_path / 'blob.qcow2'
    blob.write_bytes(b'qcow2data')
    store = mgr.object_store.get_repo('user')
    h = store.put_data_blob(str(blob))
    store.put_meta('img', 0, 'vm', [h], {})

    dst = tmp_path / 'out.qcow2'
    await mgr.export_image('user:img', str(dst), None)

    convert_calls = [c for c in fake_runner.calls if c[:2] == ['qemu-img',
                                                               'convert']]
    assert convert_calls[0][2:6] == ['-f', 'qcow2', '-O', 'qcow2']
    assert convert_calls[0][-1] == str(dst)


def test_copy_image_and_priority(tmp_path, mgr):
    repos = write_repos_config(tmp_path, 'repos.yaml',
                               [('first', tmp_path / 'first'),
                                ('second', tmp_path / 'second')])
    mgr.load_repos(repos, 'system')

    blob = tmp_path / 'blob.qcow2'
    blob.write_bytes(b'imgdata')
    second = mgr.object_store.get_repo('second')
    h = second.put_data_blob(str(blob))
    second.put_meta('img', 0, 'vm', [h], {})

    # Lookup without a repo finds the image in the lower-priority repo
    meta, _ = mgr.get_image('img')
    assert meta['repo'] == 'second'

    mgr.copy_image('second:img', 'first:img2')
    meta, data_path = mgr.get_image('first:img2')
    assert meta['repo'] == 'first'
    with open(data_path, 'rb') as f:
        assert f.read() == b'imgdata'

    mgr.delete_image('second:img')
    with pytest.raises(ObjectNotFound):
        mgr.get_image('second:img')


def test_check_overwrite_shadow_warning(tmp_path, fake_runner):
    warnings = []
    mgr = ImageMgr(resolve_path, fake_runner, warn=warnings.append)
    repos = write_repos_config(tmp_path, 'repos.yaml',
                               [('first', tmp_path / 'first'),
                                ('second', tmp_path / 'second')])
    mgr.load_repos(repos, 'system')

    blob = tmp_path / 'blob.qcow2'
    blob.write_bytes(b'imgdata')
    second = mgr.object_store.get_repo('second')
    h = second.put_data_blob(str(blob))
    second.put_meta('img', 0, 'vm', [h], {})

    # Importing 'img' into 'first' would shadow the one in 'second'
    mgr.check_overwrite('first:img')
    assert len(warnings) == 1
    assert 'another repo' in warnings[0]


def test_missing_repos_config(mgr):
    with pytest.raises(InvalidConfigurationError):
        mgr.load_repos('/nonexistent/repos.yaml', 'system')
