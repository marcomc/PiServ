"""Offline tests of system DNS, route transitions and lifecycle ownership."""

import importlib.util
import ipaddress
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]


def module(name, filename):
    spec = importlib.util.spec_from_file_location(name, ROOT / filename)
    value = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(value)
    return value


routes = module('test_routes', 'macos-local-routes.py')
life = module('test_lifecycle', 'route_lifecycle.py')
LAN = {'interface': 'en1', 'gateway': '192.0.2.1', 'direct': False}
ADDRESS = '198.51.100.7'


class RouteTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        # Allow documentation addresses in simulated route state only.
        validate = routes.private_ipv4

        def fixture_address(value):
            if value in ('198.51.100.7', '198.51.100.8', '192.0.2.1'):
                return ipaddress.ip_address(value)
            return validate(value)

        validator = patch.object(routes, 'private_ipv4', side_effect=fixture_address)
        validator.start()
        self.addCleanup(validator.stop)
        for name in ('STATE', 'LOCK'):
            p = patch.object(routes, name, Path(temp.name) / name)
            p.start()
            self.addCleanup(p.stop)

    def test_lan_without_tailscale_uses_system_path_without_mutation(self):
        with patch.object(routes, 'system_address', return_value=ADDRESS), patch.object(
                routes, 'lan_paths', return_value=[LAN]), patch.object(
                routes, 'tunnel_peer', return_value=None), patch.object(
                routes, 'route_interface', return_value='en1'), patch.object(
                routes, 'https', return_value=True), patch.object(routes, 'change_route') as change:
            view = routes.inspect({'peer': 'peer', 'service': 'service.example'})
            self.assertTrue(routes.viable(view))
            routes.reconcile({'peer': 'peer', 'service': 'service.example'})
            change.assert_not_called()
        self.assertFalse(routes.STATE.exists())

    def test_failed_add_keeps_dns_untouched_and_rechecks_fallback(self):
        view = {'address': ADDRESS, 'lan': [LAN], 'tunnel': 'utun4',
                'tunnel_https': True, 'system_https': True, 'selected': 'utun4'}
        with patch.object(routes, 'inspect', return_value=view), patch.object(
                routes, 'route_interface', return_value='utun4'), patch.object(
                routes, 'route_matches', return_value=False), patch.object(
                routes, 'change_route', side_effect=RuntimeError('add failed')), patch.object(
                routes, 'https', return_value=True) as probe:
            routes.reconcile({'service': 'service.example'})
            probe.assert_called_once_with('service.example', ADDRESS)
        self.assertFalse(routes.STATE.exists())

    def test_failed_add_and_fallback_reports_failure(self):
        view = {'address': ADDRESS, 'lan': [LAN], 'tunnel': 'utun4',
                'tunnel_https': True, 'system_https': True, 'selected': 'utun4'}
        with patch.object(routes, 'inspect', return_value=view), patch.object(
                routes, 'route_interface', return_value='utun4'), patch.object(
                routes, 'route_matches', return_value=False), patch.object(
                routes, 'change_route', side_effect=RuntimeError('add failed')), patch.object(
                routes, 'https', return_value=False):
            with self.assertRaisesRegex(RuntimeError, 'fallback'):
                routes.reconcile({'service': 'service.example'})

    def test_address_change_removes_previous_owned_route(self):
        routes.save_state({ADDRESS: LAN})
        new = '198.51.100.8'
        view = {'address': new, 'lan': [], 'tunnel': None, 'tunnel_https': False,
                'system_https': True, 'selected': 'en1'}
        with patch.object(routes, 'inspect', return_value=view), patch.object(
                routes, 'route_matches', return_value=True), patch.object(
                routes, 'route_interface', return_value='en1'), patch.object(
                routes, 'change_route') as change, patch.object(routes, 'https', return_value=True):
            routes.reconcile({'service': 'service.example'})
        change.assert_called_once_with('delete', ADDRESS, LAN)
        self.assertFalse(routes.STATE.exists())

    def test_tailscale_off_releases_owned_override_and_rechecks_system(self):
        routes.save_state({ADDRESS: LAN})
        view = {'address': ADDRESS, 'lan': [LAN], 'tunnel': None, 'tunnel_https': False,
                'system_https': True, 'selected': 'en1'}
        with patch.object(routes, 'inspect', return_value=view), patch.object(
                routes, 'route_matches', return_value=True), patch.object(
                routes, 'route_interface', return_value='en1'), patch.object(
                routes, 'change_route') as change, patch.object(routes, 'https', return_value=True) as probe:
            routes.reconcile({'service': 'service.example'})
        change.assert_called_once_with('delete', ADDRESS, LAN)
        probe.assert_called_once_with('service.example', ADDRESS)
        self.assertFalse(routes.STATE.exists())

    def test_replaced_route_never_deleted_and_remove_preflight_rejects(self):
        routes.save_state({ADDRESS: LAN})
        with patch.object(routes, 'route_matches', return_value=False), patch.object(
                routes, 'change_route') as change:
            with self.assertRaisesRegex(ValueError, 'changed externally'):
                routes.check_remove()
            change.assert_not_called()
        self.assertTrue(routes.STATE.exists())

    def test_intent_persisted_before_add_and_failed_system_https_rolls_back(self):
        view = {'address': ADDRESS, 'lan': [LAN], 'tunnel': 'utun4',
                'tunnel_https': True, 'system_https': False, 'selected': 'utun4'}
        actions = []

        def change(action, address, route):
            actions.append(action)
            self.assertEqual(routes.read_state()[address], route)

        with patch.object(routes, 'inspect', return_value=view), patch.object(
                routes, 'route_interface', return_value='utun4'), patch.object(
                routes, 'route_matches', return_value=True), patch.object(
                routes, 'change_route', side_effect=change), patch.object(
                routes, 'https', side_effect=[False, True]):
            routes.reconcile({'service': 'service.example'})
        self.assertEqual(actions, ['add', 'delete'])
        self.assertFalse(routes.STATE.exists())

    def test_viability_requires_real_tunnel_probe_for_override(self):
        view = {'system_https': False, 'lan': [LAN], 'tunnel': 'utun4',
                'selected': 'utun4', 'tunnel_https': False}
        self.assertFalse(routes.viable(view))
        view['tunnel_https'] = True
        self.assertTrue(routes.viable(view))
        view['selected'] = 'en2'
        self.assertFalse(routes.viable(view))

    def test_system_resolution_rejects_ambiguous_or_public_results(self):
        for output in ('192.0.2.1\n192.0.2.2\n', '8.8.8.8\n', ''):
            with patch.object(routes, 'run', return_value=subprocess.CompletedProcess(
                    [], 0, output, '')):
                self.assertIsNone(routes.system_address('service.example'))

    def test_plan_and_preflight_have_same_failure_contract(self):
        view = {'system_https': False, 'lan': [], 'tunnel': None,
                'selected': None, 'tunnel_https': False}
        for flag in ('--plan', '--preflight'):
            with patch.object(routes.sys, 'argv', ['helper', flag]), patch.object(
                    routes, 'load_config', return_value={}), patch.object(
                    routes, 'inspect', return_value=view):
                with self.assertRaisesRegex(RuntimeError, 'No verified'):
                    routes.main()


class LifecycleTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        for name in ('HELPER', 'PLIST', 'CONFIG', 'RECEIPT', 'RESOLVER_STATE',
                     'OLD_HASH', 'REMOTE_STATE'):
            p = patch.object(life, name, Path(temp.name) / name)
            p.start()
            self.addCleanup(p.stop)
        p = patch.object(life.routes, 'STATE', Path(temp.name) / 'state')
        p.start()
        self.addCleanup(p.stop)
        p = patch.object(life, 'loaded', return_value=False)
        self.loaded = p.start()
        self.addCleanup(p.stop)

    def install_fixture(self):
        data = {}
        for path in (life.HELPER, life.PLIST, life.CONFIG):
            path.write_bytes(b'owned ' + path.name.encode())
            data[str(path)] = life.digest(path.read_bytes())
        life.RECEIPT.write_text(json.dumps(data))

    def test_marker_text_does_not_establish_identity(self):
        life.HELPER.write_text('RESOLVER_STATE = anything')
        with self.assertRaisesRegex(ValueError, 'Unowned'):
            life.identities()

    def test_changed_helper_or_plist_refuses_removal_before_bootout(self):
        self.install_fixture()
        self.loaded.return_value = True
        life.PLIST.write_text('replacement')
        with patch.object(life, 'command') as command:
            with self.assertRaisesRegex(ValueError, 'differs'):
                life.remove()
            command.assert_not_called()

    def test_changed_route_or_previous_resolver_state_refuses_before_bootout(self):
        self.install_fixture()
        self.loaded.return_value = True
        with patch.object(life.routes, 'check_remove', side_effect=ValueError('route changed')), patch.object(
                life, 'command') as command:
            with self.assertRaisesRegex(ValueError, 'route changed'):
                life.remove()
            command.assert_not_called()
        life.RESOLVER_STATE.write_text('{}')
        with patch.object(life, 'command') as command:
            with self.assertRaisesRegex(ValueError, 'separate transition'):
                life.remove()
            command.assert_not_called()

    def test_lifecycle_lock_excludes_concurrent_operations(self):
        path = life.RECEIPT.with_name('lifecycle.lock')
        with routes.locked(path):
            with self.assertRaises(BlockingIOError):
                with routes.locked(path):
                    self.fail('Acquired an already held lock')
        with routes.locked(path):
            pass
        link = path.with_name('link')
        link.symlink_to(path)
        with self.assertRaises(OSError):
            with routes.locked(link):
                self.fail('Followed a symlink')

    def test_valid_receipt_and_symlink_rejection(self):
        self.install_fixture()
        self.assertEqual(life.identities(), (True, False))
        life.CONFIG.unlink()
        life.CONFIG.symlink_to(life.HELPER)
        with self.assertRaisesRegex(ValueError, 'file type'):
            life.identities()

    def test_aggregate_checks_both_components_before_mutation(self):
        output = subprocess.run(['make', '-n', 'install'], cwd=ROOT.parent,
                                capture_output=True, text=True, check=True).stdout
        self.assertLess(output.index('check-install'), output.index('hermes_desktop.py install'))
        self.assertLess(output.index('route_lifecycle.py check-install'),
                        output.index('hermes_desktop.py install'))
        output = subprocess.run(['make', '-n', 'remove'], cwd=ROOT.parent,
                                capture_output=True, text=True, check=True).stdout
        self.assertLess(output.index('check-remove'), output.index('route_lifecycle.py remove'))
        self.assertLess(output.index('route_lifecycle.py check-remove'),
                        output.index('route_lifecycle.py remove'))


if __name__ == '__main__':
    unittest.main()
