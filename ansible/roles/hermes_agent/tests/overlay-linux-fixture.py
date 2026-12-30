import importlib.util, json, os, shutil, tempfile
from pathlib import Path

spec = importlib.util.spec_from_file_location('backup', '/role/files/backup-state.py')
b = importlib.util.module_from_spec(spec)
spec.loader.exec_module(b)
base = Path('/srv/overlay-fixture')
base.mkdir(mode=0o755)
home = base / 'home'
home.mkdir(mode=0o700)
os.chown(home, 1001, 1001)
for name, data in {
    'config.yaml': 'model: manual\nplugins:\n  enabled: [custom]\nmcp_servers:\n  custom: {command: example}\n',
    '.hermes-mcp-bootstrap-v1': 'completed-v1\n',
    'skills/custom/SKILL.md': 'manual skill\n',
    'plugins/custom/node_modules/dependency/index.js': 'manual dependency\n',
    'cron/jobs.json': '{"jobs":[{"name":"manual"}]}\n',
}.items():
    dst = home / name
    dst.parent.mkdir(parents=True, exist_ok=True)
    dst.write_text(data)
for directory, dirs, files in os.walk(home):
    os.chown(directory, 1001, 1001)
    for name in files:
        os.chown(Path(directory) / name, 1001, 1001)
        os.chmod(Path(directory) / name, 0o600)
out = base / 'output'
out.mkdir(mode=0o700)
os.chown(out, 1001, 1001)
install = base / 'install'
install.mkdir(mode=0o755)
managed = install / '.hermes-managed'
managed.mkdir(mode=0o750)
os.chown(managed, 0, 1001)
for name in ['config.yaml', 'tool-policy.json']:
    p = managed / name
    p.write_text('{"fixture":true}')
    os.chown(p, 0, 1001)
    p.chmod(0o640)
guard = install / '.hermes-managed-guard.py'
guard.write_text('fixture')
guard.chmod(0o644)
venv_state = install / '.hermes-venv-managed.yml'
venv_state.write_text('fixture-revision-and-dependency-digest')
venv_state.chmod(0o600)
secrets = base / 'secrets'
secrets.mkdir(mode=0o750)
for name in ['unifi.env', 'webui-password', 'webui.env']:
    p = secrets / name
    p.write_text('private-' + name)
    p.chmod(0o600)
# Refuse unsafe entries before any staging publication.
def reject(paths):
    try:
        b.validate_external_sources(home, paths)
    except (ValueError, OSError):
        return
    raise AssertionError("unsafe external file accepted")

reject([secrets/'unifi.env', secrets/'unifi.env'])
(secrets/'link').symlink_to(secrets/'unifi.env')
reject([secrets/'link'])
(secrets/'link').unlink()
os.link(secrets/'unifi.env', secrets/'hardlink')
reject([secrets/'unifi.env'])
(secrets/'hardlink').unlink()
(secrets/'unifi.env').chmod(0o666)
reject([secrets/'unifi.env'])
(secrets/'unifi.env').chmod(0o600)
secrets.chmod(0o777)
reject([secrets/'unifi.env'])
secrets.chmod(0o750)
reject([home/'config.yaml'])
models = base / 'models'
models.mkdir(mode=0o755)
model = models / 'custom.gguf'
model.write_bytes(b'manual-model-data')
model.chmod(0o644)
plugin_link = home / 'plugins/custom/external-model'
plugin_link.symlink_to(model)
os.lchown(plugin_link, 1001, 1001)
stage = b.private_stage(home)
stage.mkdir(mode=0o750)
os.chown(stage, 0, 1001)
os.setegid(1001)
b.stage_private(home, stage, managed, guard, [secrets/'unifi.env', secrets/'webui-password', secrets/'webui.env'])
pid = os.fork()
if pid == 0:
    os.setgid(1001)
    os.setuid(1001)
    b.backup(home, out, 30, stage, True, [model])
    os._exit(0)
_, status = os.waitpid(pid, 0)
assert os.waitstatus_to_exitcode(status) == 0
archive = next(out.glob('*.zip'))
restore = base / 'restore'
restore.mkdir(mode=0o700)
b.restore(archive, restore)
for name in ['config.yaml', '.hermes-mcp-bootstrap-v1', 'skills/custom/SKILL.md', 'plugins/custom/node_modules/dependency/index.js', 'cron/jobs.json']:
    assert (restore/name).read_bytes() == (home/name).read_bytes(), name
inventory = json.loads((restore/b.EXTERNAL/'inventory.json').read_text())
for item in inventory:
    restored = restore/b.EXTERNAL/item['entry']
    original = Path(item['source'])
    assert restored.read_bytes() == original.read_bytes()
    assert (restored.stat().st_uid, restored.stat().st_gid, restored.stat().st_mode & 0o777) == (
        original.stat().st_uid, original.stat().st_gid, original.stat().st_mode & 0o777
    )
assert (restore/'.hermes-mcp-bootstrap-v1').stat().st_uid == 1001
assert (restore/b.OVERLAY/'config.yaml').read_bytes() == (managed/'config.yaml').read_bytes()
assert (restore/b.OVERLAY/'tool-policy.json').exists()
assert (restore/b.OVERLAY/'guard.py').exists()
assert (restore/b.OVERLAY/'venv-state.yml').read_bytes() == venv_state.read_bytes()
assert os.readlink(restore/'plugins/custom/external-model') == str(model)
artifact_inventory = json.loads((restore/b.ARTIFACTS/'inventory.json').read_text())
assert artifact_inventory[0]['source'] == str(model)
assert (restore/b.ARTIFACTS/artifact_inventory[0]['entry']).read_bytes() == model.read_bytes()
assert archive.stat().st_mode & 0o777 == 0o600
print('BACKUP_RESTORE_FIXTURE_OK files=3 credentials=3 overlay=4 marker=1 model=1')
