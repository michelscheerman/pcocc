import pytest
from click.testing import CliRunner

from pcocc.cli.main import cli


@pytest.fixture
def cli_env(datadir, tmp_path, monkeypatch):
    user_dir = tmp_path / 'userconf'
    user_dir.mkdir()
    repo_parent = tmp_path / 'repos'
    repo_parent.mkdir()

    monkeypatch.setenv('PCOCC_CONFIG_DIR', str(datadir))
    monkeypatch.setenv('PCOCC_USER_CONF_DIR', str(user_dir))
    monkeypatch.setenv('PCOCC_TEST_REPO_DIR', str(repo_parent))
    return CliRunner()


def test_version(cli_env):
    result = cli_env.invoke(cli, ['--version'])
    assert result.exit_code == 0
    assert 'version' in result.output


def test_template_list(cli_env):
    result = cli_env.invoke(cli, ['template', 'list'])
    assert result.exit_code == 0, result.output
    assert 'System templates:' in result.output
    assert 'mytpl' in result.output
    assert 'Test template' in result.output
    assert 'default' in result.output


def test_template_show(cli_env):
    result = cli_env.invoke(cli, ['template', 'show', 'mytpl'])
    assert result.exit_code == 0, result.output
    assert 'resource-set' in result.output
    assert 'image-revision' in result.output

    result = cli_env.invoke(cli, ['template', 'show', 'missing'])
    assert result.exit_code != 0
    assert 'Template not found' in result.output


def test_image_repo_list(cli_env):
    result = cli_env.invoke(cli, ['image', 'repo', 'list'])
    assert result.exit_code == 0, result.output
    assert 'user' in result.output


def test_image_list_empty(cli_env):
    result = cli_env.invoke(cli, ['image', 'list'])
    assert result.exit_code == 0, result.output
