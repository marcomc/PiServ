"""Offline tests of system DNS, route transitions and lifecycle ownership."""

import importlib.util
import ipaddress
import plistlib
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
        for name in ('STATE', 'PENDING', 'LOCK'):
            p = patch.object(routes, name, Path(temp.name) / name)
            p.start()
            self.addCleanup(p.stop)

    def test_lan_without_tailscale_uses_system_path_without_mutation(self):
        with patch.object(routes, 'system_address', return_value=ADDRESS), patch.object(
                routes, 'lan_paths', return_value=[LAN]), patch.object(
                routes, 'tunnel_peer', return_value={'interface': None, 'state': 'offline'}), patch.object(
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
                routes, 'host_route_exists', return_value=False), patch.object(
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
                routes, 'host_route_exists', return_value=False), patch.object(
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

    def test_failed_add_with_matching_concurrent_route_is_never_owned(self):
        view = {'address': ADDRESS, 'lan': [LAN], 'tunnel': 'utun4',
                'tunnel_https': True, 'system_https': False, 'selected': 'utun4'}
        with patch.object(routes, 'inspect', return_value=view), patch.object(
                routes, 'route_interface', return_value='utun4'), patch.object(
                routes, 'route_matches', return_value=True), patch.object(
                routes, 'host_route_exists', return_value=True), patch.object(
                routes, 'change_route', side_effect=RuntimeError('add failed')) as change:
            with self.assertRaisesRegex(RuntimeError, 'Ambiguous'):
                routes.reconcile({'service': 'service.example'})
            self.assertFalse(routes.STATE.exists())
            self.assertEqual(routes.read_state(routes.PENDING), {ADDRESS: LAN})
            with self.assertRaisesRegex(ValueError, 'Ambiguous'):
                routes.reconcile({'service': 'service.example'})
            with self.assertRaisesRegex(ValueError, 'Pending'):
                routes.check_remove()
            change.assert_called_once_with('add', ADDRESS, LAN)

    def test_pending_unexpected_host_route_requires_manual_review(self):
        routes.save_state({ADDRESS: LAN}, routes.PENDING)
        with patch.object(routes, 'host_route_exists', return_value=True), patch.object(
                routes, 'change_route') as change:
            with self.assertRaisesRegex(ValueError, 'Ambiguous'):
                routes.recover_pending({})
            change.assert_not_called()
        self.assertTrue(routes.PENDING.exists())

    def test_pending_clone_without_explicit_host_entry_is_recoverable(self):
        routes.save_state({ADDRESS: LAN}, routes.PENDING)
        table = ("Destination        Gateway       Flags Netif\n"
                 "198.51.100        link#42        UCS   utun4\n")
        with patch.object(routes, 'run', return_value=subprocess.CompletedProcess(
                [], 0, table, '')):
            routes.recover_pending({})
        self.assertFalse(routes.PENDING.exists())

    def test_route_inspection_failure_preserves_owned_state(self):
        routes.save_state({ADDRESS: LAN})
        with patch.object(routes, 'route_matches', return_value=None):
            with self.assertRaisesRegex(RuntimeError, 'preserving state'):
                routes.check_remove()
            with self.assertRaisesRegex(RuntimeError, 'preserving state'):
                routes.reconcile({'service': 'service.example'})
        self.assertTrue(routes.STATE.exists())

    def test_netstat_failure_is_unknown_and_does_not_drop_state(self):
        lookup = ("destination: 198.51.100.7\n"
                  "gateway: 192.0.2.1\n"
                  "interface: en1\n"
                  "flags: <UP,GATEWAY,HOST,DONE>\n")
        with patch.object(routes, 'run', side_effect=[
                subprocess.CompletedProcess([], 0, lookup, ''),
                subprocess.CompletedProcess([], 1, '', 'netstat failed')]):
            self.assertIsNone(routes.route_matches(ADDRESS, LAN))

    def test_empty_route_lookup_is_unknown_and_preserves_state(self):
        with patch.object(routes, 'run', return_value=subprocess.CompletedProcess(
                [], 0, '', '')):
            self.assertIsNone(routes.route_matches(ADDRESS, LAN))

    def test_partial_route_lookup_is_unknown_and_preserves_state(self):
        for lookup in (
                'destination: 198.51.100.7\nflags: <UP,GATEWAY,HOST,DONE>\n',
                'destination: 198.51.100.7\ninterface: en1\nflags: <UP,GATEWAY,HOST,DONE>\n'):
            with patch.object(routes, 'run', return_value=subprocess.CompletedProcess(
                    [], 0, lookup, '')):
                self.assertIsNone(routes.route_matches(ADDRESS, LAN))

    def test_blank_lookup_field_cannot_consume_the_next_line(self):
        lookup = ('destination:\n'
                  'gateway: 192.0.2.1\n'
                  'interface: en1\n'
                  'flags: <UP,GATEWAY,HOST,DONE>\n')
        with patch.object(routes, 'run', return_value=subprocess.CompletedProcess(
                [], 0, lookup, '')):
            self.assertIsNone(routes.route_matches(ADDRESS, LAN))

    def test_duplicate_route_lookup_field_is_ambiguous(self):
        lookup = ('destination: 198.51.100.7\n'
                  'destination: 198.51.100.8\n'
                  'gateway: 192.0.2.1\n'
                  'interface: en1\n'
                  'flags: <UP,GATEWAY,HOST,DONE>\n')
        with patch.object(routes, 'run', return_value=subprocess.CompletedProcess(
                [], 0, lookup, '')):
            self.assertIsNone(routes.route_matches(ADDRESS, LAN))

    def test_blank_duplicate_lookup_field_is_ambiguous(self):
        lookup = ('destination: 198.51.100.7\n'
                  'destination:\n'
                  'gateway: 192.0.2.1\n'
                  'interface: en1\n'
                  'flags: <UP,GATEWAY,HOST,DONE>\n')
        with patch.object(routes, 'run', return_value=subprocess.CompletedProcess(
                [], 0, lookup, '')):
            self.assertIsNone(routes.route_matches(ADDRESS, LAN))

    def test_duplicate_flags_are_ambiguous(self):
        lookup = ('destination: 198.51.100.7\n'
                  'gateway: 192.0.2.1\n'
                  'interface: en1\n'
                  'flags: <UP,GATEWAY,HOST,DONE>\n'
                  'flags:\n')
        with patch.object(routes, 'run', return_value=subprocess.CompletedProcess(
                [], 0, lookup, '')):
            self.assertIsNone(routes.route_matches(ADDRESS, LAN))

    def test_malformed_flags_are_unknown(self):
        lookup = ('destination: 198.51.100.7\n'
                  'gateway: 192.0.2.1\n'
                  'interface: en1\n'
                  'flags: <UP,,HOST>\n')
        with patch.object(routes, 'run', return_value=subprocess.CompletedProcess(
                [], 0, lookup, '')):
            self.assertIsNone(routes.route_matches(ADDRESS, LAN))

    def test_unknown_numeric_lookup_flags_are_unknown(self):
        for flag in ('PROTO4', 'GATEWAY3'):
            lookup = ('destination: 198.51.100.7\n'
                      'gateway: 192.0.2.1\n'
                      'interface: en1\n'
                      f'flags: <UP,GATEWAY,HOST,{flag}>\n')
            with self.subTest(flag=flag), patch.object(
                    routes, 'run', return_value=subprocess.CompletedProcess(
                        [], 0, lookup, '')):
                self.assertIsNone(routes.route_matches(ADDRESS, LAN))

    def test_cloned_host_cache_is_not_an_explicit_pending_route(self):
        table = ("Destination        Gateway       Flags Netif\n"
                 "198.51.100.7      192.0.2.1    UHLWI en1\n")
        with patch.object(routes, 'run', return_value=subprocess.CompletedProcess(
                [], 0, table, '')):
            self.assertFalse(routes.host_route_exists(ADDRESS))

    def test_static_route_and_cloned_cache_for_same_target_are_not_ambiguous(self):
        header = "Destination        Gateway       Flags Netif\n"
        static = "198.51.100.7      192.0.2.1    UGHS   en1\n"
        cache = "198.51.100.7      link#42      UHW3Ig utun4\n"
        for rows in (static + cache, cache + static):
            with self.subTest(rows=rows), patch.object(
                    routes, 'run', return_value=subprocess.CompletedProcess(
                        [], 0, header + rows, '')):
                self.assertTrue(routes.host_route_exists(ADDRESS))

    def test_numeric_protocol_cache_alone_is_not_owned(self):
        for flag in '123':
            table = ("Destination        Gateway       Flags Netif\n"
                     f"198.51.100.7      link#42      UHW{flag}Ig utun4\n")
            with self.subTest(flag=flag), patch.object(
                    routes, 'run', return_value=subprocess.CompletedProcess(
                        [], 0, table, '')):
                self.assertIs(routes.host_route_exists(ADDRESS), False)

    def test_pending_static_route_with_cloned_cache_stays_manual(self):
        routes.save_state({ADDRESS: LAN}, routes.PENDING)
        table = ("Destination        Gateway       Flags Netif\n"
                 "198.51.100.7      192.0.2.1    UGHS  en1\n"
                 "198.51.100.7      link#42      UHW3Ig utun4\n")
        with patch.object(routes, 'run', return_value=subprocess.CompletedProcess(
                [], 0, table, '')):
            with self.assertRaisesRegex(ValueError, 'Ambiguous'):
                routes.recover_pending({})
        self.assertTrue(routes.PENDING.exists())

    def test_route_match_accepts_static_route_with_cloned_cache(self):
        header = "Destination        Gateway       Flags Netif\n"
        static = "198.51.100.7      192.0.2.1    UGHS   en1\n"
        cache = "198.51.100.7      link#42      UHW3Ig utun4\n"
        for flag in '123':
            lookup = ("destination: 198.51.100.7\n"
                      "gateway: 192.0.2.1\n"
                      "interface: en1\n"
                      f"flags: <UP,GATEWAY,HOST,DONE,WASCLONED,IFSCOPE,IFREF,GLOBAL,PROTO{flag}>\n")
            for rows in (static + cache, cache + static):
                with self.subTest(flag=flag, rows=rows), patch.object(
                        routes, 'run', side_effect=[
                            subprocess.CompletedProcess([], 0, lookup, ''),
                            subprocess.CompletedProcess([], 0, header + rows, '')]):
                    self.assertTrue(routes.route_matches(ADDRESS, LAN))

    def test_multiple_static_target_routes_remain_ambiguous_with_cache(self):
        table = ("Destination        Gateway       Flags Netif\n"
                 "198.51.100.7      192.0.2.1    UGHS  en1\n"
                 "198.51.100.7      192.0.2.2    UGHS  en2\n"
                 "198.51.100.7      link#42      UHW3Ig utun4\n")
        with patch.object(routes, 'run', return_value=subprocess.CompletedProcess(
                [], 0, table, '')):
            self.assertIsNone(routes.host_route_exists(ADDRESS))

    def test_reconcile_commits_state_after_static_and_cache_verification(self):
        view = {'address': ADDRESS, 'lan': [LAN], 'tunnel': 'utun4',
                'tunnel_https': True, 'system_https': False, 'selected': 'utun4'}
        lookup = ("destination: 198.51.100.7\n"
                  "gateway: 192.0.2.1\n"
                  "interface: en1\n"
                  "flags: <UP,GATEWAY,HOST,DONE,WASCLONED,IFSCOPE,IFREF,GLOBAL>\n")
        table = ("Destination        Gateway       Flags Netif\n"
                 "198.51.100.7      192.0.2.1    UGHS  en1\n"
                 "198.51.100.7      link#42      UHW3Ig utun4\n")
        with patch.object(routes, 'inspect', return_value=view), patch.object(
                routes, 'route_interface', return_value='utun4'), patch.object(
                routes, 'run', side_effect=[
                    subprocess.CompletedProcess([], 0, lookup, ''),
                    subprocess.CompletedProcess([], 0, table, '')]), patch.object(
                routes, 'change_route') as change, patch.object(
                routes, 'https', return_value=True):
            routes.reconcile({'service': 'service.example'})
        change.assert_called_once_with('add', ADDRESS, LAN)
        self.assertEqual(routes.read_state(), {ADDRESS: LAN})
        self.assertFalse(routes.PENDING.exists())

    def test_malformed_route_table_is_unknown(self):
        with patch.object(routes, 'run', return_value=subprocess.CompletedProcess(
                [], 0, 'not a routing table', '')):
            self.assertIsNone(routes.host_route_exists(ADDRESS))

    def test_malformed_target_row_is_unknown_even_with_valid_sibling(self):
        table = ('Destination        Gateway       Flags Netif\n'
                 '198.51.100.7      malformed\n'
                 '198.51.100.8      192.0.2.1    UGS   en1\n')
        with patch.object(routes, 'run', return_value=subprocess.CompletedProcess(
                [], 0, table, '')):
            self.assertIsNone(routes.host_route_exists(ADDRESS))

    def test_target_row_with_unusable_flags_is_unknown(self):
        table = ('Destination        Gateway       Flags Netif\n'
                 '198.51.100.7      192.0.2.1    garbage en1\n')
        with patch.object(routes, 'run', return_value=subprocess.CompletedProcess(
                [], 0, table, '')):
            self.assertIsNone(routes.host_route_exists(ADDRESS))

    def test_target_row_with_unknown_numeric_flag_is_unknown(self):
        table = ('Destination        Gateway       Flags Netif\n'
                 '198.51.100.7      192.0.2.1    UHW4  en1\n')
        with patch.object(routes, 'run', return_value=subprocess.CompletedProcess(
                [], 0, table, '')):
            self.assertIsNone(routes.host_route_exists(ADDRESS))

    def test_route_match_preserves_unknown_for_malformed_target_row(self):
        lookup = ('destination: 198.51.100.7\n'
                  'gateway: 192.0.2.1\n'
                  'interface: en1\n'
                  'flags: <UP,GATEWAY,HOST,DONE>\n')
        table = ('Destination        Gateway       Flags Netif\n'
                 '198.51.100.7      malformed\n'
                 '198.51.100.8      192.0.2.1    UGS   en1\n')
        with patch.object(routes, 'run', side_effect=[
                subprocess.CompletedProcess([], 0, lookup, ''),
                subprocess.CompletedProcess([], 0, table, '')]):
            self.assertIsNone(routes.route_matches(ADDRESS, LAN))

    def test_duplicate_target_rows_are_ambiguous(self):
        table = ('Destination        Gateway       Flags Netif\n'
                 '198.51.100.7      192.0.2.1    UGHS  en1\n'
                 '198.51.100.7      192.0.2.1    UGHS  en1\n')
        with patch.object(routes, 'run', return_value=subprocess.CompletedProcess(
                [], 0, table, '')):
            self.assertIsNone(routes.host_route_exists(ADDRESS))

    def test_route_match_does_not_choose_between_duplicate_target_rows(self):
        lookup = ('destination: 198.51.100.7\n'
                  'gateway: 192.0.2.1\n'
                  'interface: en1\n'
                  'flags: <UP,GATEWAY,HOST,DONE>\n')
        table = ('Destination        Gateway       Flags Netif\n'
                 '198.51.100.7      192.0.2.1    UGHS  en1\n'
                 '198.51.100.7      192.0.2.2    UGHS  en1\n')
        with patch.object(routes, 'run', side_effect=[
                subprocess.CompletedProcess([], 0, lookup, ''),
                subprocess.CompletedProcess([], 0, table, '')]):
            self.assertIsNone(routes.route_matches(ADDRESS, LAN))

    def test_mismatched_lookup_and_duplicate_rows_preserve_reconcile_state(self):
        routes.save_state({ADDRESS: LAN})
        lookup = ('destination: 198.51.100.7\n'
                  'gateway: 192.0.2.1\n'
                  'interface: en2\n'
                  'flags: <UP,GATEWAY,HOST,DONE>\n')
        table = ('Destination        Gateway       Flags Netif\n'
                 '198.51.100.7      192.0.2.1    UGHS  en1\n'
                 '198.51.100.7      192.0.2.2    UGHS  en2\n')
        view = {'address': ADDRESS, 'lan': [LAN], 'tunnel': None,
                'tunnel_https': False, 'system_https': True, 'selected': 'en1'}
        with patch.object(routes, 'inspect', return_value=view), patch.object(
                routes, 'run', side_effect=[
                    subprocess.CompletedProcess([], 0, lookup, ''),
                    subprocess.CompletedProcess([], 0, table, '')]):
            with self.assertRaisesRegex(RuntimeError, 'preserving state'):
                routes.reconcile({'service': 'service.example'})
        self.assertEqual(routes.read_state(), {ADDRESS: LAN})

    def test_mismatched_lookup_against_owned_table_is_unknown(self):
        routes.save_state({ADDRESS: LAN})
        lookup = ('destination: 198.51.100.7\n'
                  'gateway: 192.0.2.2\n'
                  'interface: en2\n'
                  'flags: <UP,GATEWAY,HOST,DONE>\n')
        table = ('Destination        Gateway       Flags Netif\n'
                 '198.51.100.7      192.0.2.1    UGHS  en1\n')
        with patch.object(routes, 'run', side_effect=[
                subprocess.CompletedProcess([], 0, lookup, ''),
                subprocess.CompletedProcess([], 0, table, '')]):
            self.assertIsNone(routes.route_matches(ADDRESS, LAN))

    def test_route_interface_rejects_blank_or_duplicate_fields(self):
        for output in (
                'interface:\n',
                'interface: en1\ninterface: en2\n'):
            with patch.object(routes, 'run', return_value=subprocess.CompletedProcess(
                    [], 0, output, '')):
                self.assertIsNone(routes.route_interface(ADDRESS))

    def test_interrupted_committed_intent_is_recovered_without_deleting_route(self):
        routes.save_state({ADDRESS: LAN})
        routes.save_state({ADDRESS: LAN}, routes.PENDING)
        with patch.object(routes, 'change_route') as change:
            routes.recover_pending(routes.read_state())
        change.assert_not_called()
        self.assertFalse(routes.PENDING.exists())
        self.assertEqual(routes.read_state(), {ADDRESS: LAN})

    def test_tailscale_off_preserves_verified_owned_lan_route(self):
        routes.save_state({ADDRESS: LAN})
        view = {'address': ADDRESS, 'lan': [LAN], 'tunnel': None, 'tunnel_https': False,
                'tunnel_state': 'offline', 'system_https': True, 'selected': 'en1'}
        with patch.object(routes, 'inspect', return_value=view), patch.object(
                routes, 'route_matches', return_value=True), patch.object(
                routes, 'route_interface', return_value='en1'), patch.object(
                routes, 'change_route') as change, patch.object(routes, 'https', return_value=False) as probe:
            routes.reconcile({'service': 'service.example'})
        change.assert_not_called()
        probe.assert_not_called()
        self.assertEqual(routes.read_state(), {ADDRESS: LAN})

    def test_tailscale_off_releases_owned_route_when_lan_path_changes(self):
        routes.save_state({ADDRESS: LAN})
        view = {'address': ADDRESS, 'lan': [], 'tunnel': None, 'tunnel_https': False,
                'tunnel_state': 'offline', 'system_https': True, 'selected': 'en1'}
        with patch.object(routes, 'inspect', return_value=view), patch.object(
                routes, 'route_matches', return_value=True), patch.object(
                routes, 'route_interface', return_value='en1'), patch.object(
                routes, 'change_route') as change, patch.object(routes, 'https', return_value=True) as probe:
            routes.reconcile({'service': 'service.example'})
        change.assert_called_once_with('delete', ADDRESS, LAN)
        probe.assert_called_once_with('service.example', ADDRESS)
        self.assertFalse(routes.STATE.exists())

    def test_tailscale_off_releases_unhealthy_owned_route_and_checks_fallback(self):
        routes.save_state({ADDRESS: LAN})
        view = {'address': ADDRESS, 'lan': [LAN], 'tunnel': None, 'tunnel_https': False,
                'tunnel_state': 'offline', 'system_https': False, 'selected': 'en1'}
        with patch.object(routes, 'inspect', return_value=view), patch.object(
                routes, 'route_matches', return_value=True), patch.object(
                routes, 'route_interface', return_value='en1'), patch.object(
                routes, 'change_route') as change, patch.object(routes, 'https', return_value=False) as probe:
            with self.assertRaisesRegex(RuntimeError, 'System HTTPS failed'):
                routes.reconcile({'service': 'service.example'})
        change.assert_called_once_with('delete', ADDRESS, LAN)
        probe.assert_called_once_with('service.example', ADDRESS)
        self.assertFalse(routes.STATE.exists())

    def test_tailscale_off_releases_owned_route_after_dns_address_changes(self):
        routes.save_state({ADDRESS: LAN})
        new_address = '198.51.100.8'
        view = {'address': new_address, 'lan': [LAN], 'tunnel': None, 'tunnel_https': False,
                'tunnel_state': 'offline', 'system_https': True, 'selected': 'en1'}
        with patch.object(routes, 'inspect', return_value=view), patch.object(
                routes, 'route_matches', return_value=True), patch.object(
                routes, 'route_interface', return_value='en1'), patch.object(
                routes, 'change_route') as change, patch.object(routes, 'https', return_value=True) as probe:
            routes.reconcile({'service': 'service.example'})
        change.assert_called_once_with('delete', ADDRESS, LAN)
        probe.assert_called_once_with('service.example', new_address)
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
            recorded = routes.PENDING if action == 'add' else routes.STATE
            self.assertEqual(routes.read_state(recorded)[address], route)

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

    def test_tailscale_status_sets_terminal_environment_for_launchd(self):
        status = {
            'MagicDNSSuffix': 'tailnet.example',
            'BackendState': 'Running',
            'Peer': {'node': {
                'Online': True,
                'HostName': 'peer',
                'DNSName': 'peer.tailnet.example',
                'TailscaleIPs': ['100.64.0.10'],
                'PrimaryRoutes': ['198.51.100.0/24'],
            }},
            'TailscaleIPs': ['100.64.0.10'],
        }

        def fake_run(*args, **kwargs):
            if args[0] == routes.TAILSCALE:
                self.assertEqual(kwargs['environment']['TAILSCALE_BE_CLI'], '1')
                return subprocess.CompletedProcess(args, 0, json.dumps(status), '')
            if args[:4] == ('/sbin/route', '-n', 'get', '100.64.0.10'):
                return subprocess.CompletedProcess(args, 0, 'interface: utun4\n', '')
            if args[:2] == ('/sbin/ifconfig', 'utun4'):
                return subprocess.CompletedProcess(args, 0, 'inet 100.64.0.10\n', '')
            self.fail(f'unexpected command: {args}')

        with patch.object(routes, 'run', side_effect=fake_run):
            self.assertEqual(routes.tunnel_peer('peer', ADDRESS),
                             {'interface': 'utun4', 'state': 'ready'})

    def test_launchd_tailscale_gui_message_does_not_replace_json_with_guesswork(self):
        status = {
            'MagicDNSSuffix': 'tailnet.example',
            'BackendState': 'Running',
            'Peer': {'node': {
                'Online': True,
                'HostName': 'peer',
                'DNSName': 'peer.tailnet.example',
                'TailscaleIPs': ['100.64.0.10'],
                'PrimaryRoutes': ['198.51.100.0/24'],
            }},
            'TailscaleIPs': ['100.64.0.10'],
        }

        def fake_run(*args, **kwargs):
            if args[0] == routes.TAILSCALE:
                if kwargs['environment'].get('TAILSCALE_BE_CLI') != '1':
                    return subprocess.CompletedProcess(
                        args, 0, '', 'The Tailscale GUI failed to start')
                return subprocess.CompletedProcess(args, 0, json.dumps(status), '')
            if args[:4] == ('/sbin/route', '-n', 'get', '100.64.0.10'):
                return subprocess.CompletedProcess(args, 0, 'interface: utun4\n', '')
            if args[:2] == ('/sbin/ifconfig', 'utun4'):
                return subprocess.CompletedProcess(args, 0, 'inet 100.64.0.10\n', '')
            self.fail(f'unexpected command: {args}')

        with patch.object(routes, 'run', side_effect=fake_run):
            self.assertEqual(routes.tunnel_peer('peer', ADDRESS),
                             {'interface': 'utun4', 'state': 'ready'})

    def test_tailscale_status_failure_is_unknown(self):
        with patch.object(routes, 'run', return_value=subprocess.CompletedProcess(
                [], 1, '', 'status failed')):
            self.assertEqual(routes.tunnel_peer('peer', ADDRESS),
                             {'interface': None, 'state': 'unknown'})

    def test_malformed_tailscale_status_is_unknown(self):
        with patch.object(routes, 'run', return_value=subprocess.CompletedProcess(
                [], 0, 'not json', '')):
            self.assertEqual(routes.tunnel_peer('peer', ADDRESS),
                             {'interface': None, 'state': 'unknown'})

    def test_running_status_with_invalid_shape_is_unknown(self):
        invalid = [
            {'BackendState': 'Running', 'MagicDNSSuffix': '', 'Peer': {},
             'TailscaleIPs': []},
            {'BackendState': 'Running', 'MagicDNSSuffix': 'tailnet.example',
             'Peer': {}, 'TailscaleIPs': []},
            {'BackendState': 'Running', 'MagicDNSSuffix': 'tailnet.example',
             'Peer': {'node': None}, 'TailscaleIPs': ['100.64.0.10']},
            {'BackendState': 'Running', 'MagicDNSSuffix': 'tailnet.example',
             'Peer': {}, 'TailscaleIPs': ['not-an-ip']},
            {'BackendState': 'Running', 'MagicDNSSuffix': 'tailnet.example',
             'Peer': {'node': {'HostName': '', 'DNSName': ''}},
             'TailscaleIPs': ['100.64.0.10']},
            {'BackendState': 'Running', 'MagicDNSSuffix': 'tailnet.example',
             'Peer': {'node': {'HostName': 'peer',
                               'DNSName': 'peer.tailnet.example', 'Online': True,
                               'TailscaleIPs': [], 'PrimaryRoutes': []}},
             'TailscaleIPs': ['100.64.0.10']},
            {'BackendState': 'Running', 'MagicDNSSuffix': 'tailnet.example',
             'Peer': {'node': {'HostName': 'peer',
                               'DNSName': 'peer.tailnet.example'}},
             'TailscaleIPs': ['100.64.0.10']},
        ]
        for status in invalid:
            with self.subTest(status=status), patch.object(
                    routes, 'run', return_value=subprocess.CompletedProcess(
                        [], 0, json.dumps(status), '')):
                self.assertEqual(routes.tunnel_peer('peer', ADDRESS),
                                 {'interface': None, 'state': 'unknown'})

    def test_duplicate_matching_tailscale_peers_are_unknown(self):
        peer = {'Online': True, 'HostName': 'peer',
                'DNSName': 'peer.tailnet.example',
                'TailscaleIPs': ['100.64.0.10'],
                'PrimaryRoutes': ['198.51.100.0/24']}
        status = {'MagicDNSSuffix': 'tailnet.example', 'BackendState': 'Running',
                  'Peer': {'one': peer, 'two': dict(peer)},
                  'TailscaleIPs': ['100.64.0.10']}
        with patch.object(routes, 'run', return_value=subprocess.CompletedProcess(
                [], 0, json.dumps(status), '')):
            self.assertEqual(routes.tunnel_peer('peer', ADDRESS),
                             {'interface': None, 'state': 'unknown'})

    def test_primary_routes_absent_or_null_is_offline_but_malformed_unknown(self):
        for value in (None, 'missing', 'bad'):
            peer = {'Online': True, 'HostName': 'peer',
                    'DNSName': 'peer.tailnet.example',
                    'TailscaleIPs': ['100.64.0.10']}
            if value != 'missing':
                peer['PrimaryRoutes'] = value
            status = {'MagicDNSSuffix': 'tailnet.example', 'BackendState': 'Running',
                      'Peer': {'node': peer}, 'TailscaleIPs': ['100.64.0.10']}
            expected = ({'interface': None, 'state': 'unknown'} if value == 'bad'
                        else {'interface': None, 'state': 'offline'})
            with self.subTest(value=value), patch.object(
                    routes, 'run', return_value=subprocess.CompletedProcess(
                        [], 0, json.dumps(status), '')):
                self.assertEqual(routes.tunnel_peer('peer', ADDRESS), expected)

    def test_tailscale_stopped_status_is_known_offline(self):
        status = {'BackendState': 'Stopped'}
        with patch.object(routes, 'run', return_value=subprocess.CompletedProcess(
                [], 0, json.dumps(status), '')):
            self.assertEqual(routes.tunnel_peer('peer', ADDRESS),
                             {'interface': None, 'state': 'offline'})

    def test_unknown_tailscale_status_preserves_owned_route(self):
        routes.save_state({ADDRESS: LAN})
        view = {'address': ADDRESS, 'lan': [], 'tunnel': 'utun4',
                'tunnel_state': 'unknown', 'tunnel_https': False,
                'system_https': False, 'selected': 'utun4'}
        with patch.object(routes, 'inspect', return_value=view), patch.object(
                routes, 'route_matches', return_value=True), patch.object(
                routes, 'route_interface', return_value='utun4'), patch.object(
                routes, 'https', return_value=True), patch.object(
                routes, 'change_route') as change:
            routes.reconcile({'service': 'service.example'})
        change.assert_not_called()
        self.assertEqual(routes.read_state(), {ADDRESS: LAN})

    def test_dns_resolution_failure_is_unknown_and_preserves_owned_route(self):
        routes.save_state({ADDRESS: LAN})
        with patch.object(routes, 'system_address', return_value=None):
            view = routes.inspect({'peer': 'peer', 'service': 'service.example'})
        self.assertEqual(view['tunnel_state'], 'unknown')
        with patch.object(routes, 'inspect', return_value=view), patch.object(
                routes, 'route_matches', return_value=True), patch.object(
                routes, 'change_route') as change:
            with self.assertRaisesRegex(RuntimeError, 'Service unavailable'):
                routes.reconcile({'peer': 'peer', 'service': 'service.example'})
        change.assert_not_called()
        self.assertEqual(routes.read_state(), {ADDRESS: LAN})

    def test_system_resolution_rejects_ambiguous_or_public_results(self):
        for output in ('192.0.2.1\n192.0.2.2\n', '8.8.8.8\n', ''):
            with patch.object(routes, 'run', return_value=subprocess.CompletedProcess(
                    [], 0, output, '')):
                self.assertIsNone(routes.system_address('service.example'))

    def test_mac_host_route_lookup_uses_explicit_static_table_entry(self):
        lookup = ("destination: 198.51.100.7\n"
                  "gateway: 192.0.2.1\n"
                  "interface: en1\n"
                  "flags: <UP,GATEWAY,HOST,DONE,WASCLONED,IFSCOPE,IFREF,GLOBAL>\n")
        table = ("Destination        Gateway       Flags Netif\n"
                 "198.51.100.7      192.0.2.1    UGHS  en1\n")
        route = {'interface': 'en1', 'gateway': '192.0.2.1', 'direct': False}
        with patch.object(routes, 'run', side_effect=[
                subprocess.CompletedProcess([], 0, lookup, ''),
                subprocess.CompletedProcess([], 0, table, '')]):
            self.assertTrue(routes.route_matches(ADDRESS, route))

        for replacement in (
                table.replace('UGHS', 'UGH'),
                table.replace('192.0.2.1', '192.0.2.2'),
                table.replace('en1', 'en2'),
                "Destination Gateway Flags Netif\n198.51.100 en0 UCS utun4\n"):
            with patch.object(routes, 'run', side_effect=[
                    subprocess.CompletedProcess([], 0, lookup, ''),
                    subprocess.CompletedProcess([], 0, replacement, '')]):
                self.assertFalse(routes.route_matches(ADDRESS, route))

    def test_static_direct_host_route_still_matches_exact_interface(self):
        lookup = ("destination: 198.51.100.7\n"
                  "interface: en1\n"
                  "flags: <UP,HOST,STATIC,DONE>\n")
        table = ("Destination        Gateway       Flags Netif\n"
                 "198.51.100.7      link#14       UHS   en1\n")
        route = {'interface': 'en1', 'gateway': '192.0.2.1', 'direct': True}
        with patch.object(routes, 'run', side_effect=[
                subprocess.CompletedProcess([], 0, lookup, ''),
                subprocess.CompletedProcess([], 0, table, '')]):
            self.assertTrue(routes.route_matches(ADDRESS, route))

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
                     'OLD_HASH', 'REMOTE_STATE', 'LEGACY_STATE', 'LIFECYCLE_LOCK'):
            p = patch.object(life, name, Path(temp.name) / name)
            p.start()
            self.addCleanup(p.stop)
        for name in ('STATE', 'PENDING', 'LOCK'):
            p = patch.object(life.routes, name, Path(temp.name) / name)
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

    def test_failed_bootstrap_restores_prior_files_and_daemon(self):
        self.install_fixture()
        config = life.CONFIG.with_name('new-config')
        config.write_bytes(b'new config')
        previous = {p: p.read_bytes() for p in (life.HELPER, life.PLIST, life.CONFIG, life.RECEIPT)}
        active = [True]
        calls = []

        def launch(*args):
            calls.append(args[0])
            if args[0] == 'bootout':
                active[0] = False
            elif calls.count('bootstrap') == 1:
                raise RuntimeError('bootstrap failed')
            else:
                active[0] = True

        with patch.object(life, 'check_install', return_value=(True, True, (b'new helper', b'new plist', b'new config'))), patch.object(
                life, 'loaded', side_effect=lambda: active[0]), patch.object(
                life, 'command', side_effect=launch):
            with self.assertRaisesRegex(RuntimeError, 'prior installation restored'):
                life.install(config)
        self.assertTrue(active[0])
        self.assertEqual(calls, ['bootout', 'bootstrap', 'bootstrap'])
        for path, content in previous.items():
            self.assertEqual(path.read_bytes(), content)

    def test_failed_remove_restarts_verified_prior_daemon(self):
        self.install_fixture()
        active = [True]
        calls = []

        def launch(*args):
            calls.append(args[0])
            active[0] = args[0] == 'bootstrap'

        with patch.object(life, 'loaded', side_effect=lambda: active[0]), patch.object(
                life, 'command', side_effect=launch), patch.object(
                life.subprocess, 'run', return_value=subprocess.CompletedProcess([], 1)):
            with self.assertRaisesRegex(RuntimeError, 'prior installation restored'):
                life.remove()
        self.assertTrue(active[0])
        self.assertEqual(calls, ['bootout', 'bootstrap'])
        self.assertTrue(life.RECEIPT.exists())

    def test_remove_interrupted_before_state_save_restarts_verified_daemon(self):
        self.install_fixture()
        active = [True]
        interrupted = [False]
        calls = []

        def launch(*args):
            calls.append(args[0])
            active[0] = args[0] == 'bootstrap'

        def check_routes():
            if interrupted[0]:
                raise ValueError('route disappeared before state was saved')

        def remove_command(*args, **kwargs):
            interrupted[0] = True
            return subprocess.CompletedProcess([], 1)

        with patch.object(life, 'loaded', side_effect=lambda: active[0]), patch.object(
                life, 'command', side_effect=launch), patch.object(
                life.routes, 'check_remove', side_effect=check_routes), patch.object(
                life.subprocess, 'run', side_effect=remove_command):
            with self.assertRaisesRegex(RuntimeError, 'prior installation restored'):
                life.remove()
        self.assertTrue(active[0])
        self.assertEqual(calls, ['bootout', 'bootstrap'])

    def test_preflight_and_publication_use_same_configuration_snapshot(self):
        config = life.CONFIG.with_name('input-config')
        original = b'{"peer":"peer","service":"service.example"}'
        config.write_bytes(original)
        source_plist = life.CONFIG.with_name('source.plist')
        source_plist.write_bytes(plistlib.dumps({'Label': life.LABEL,
            'ProgramArguments': ['/usr/bin/python3', str(life.HELPER)]}))

        def preflight(*args, **kwargs):
            self.assertEqual(kwargs['input'], original)
            config.write_bytes(b'{"peer":"other","service":"other.example"}')
            return subprocess.CompletedProcess([], 0)

        with patch.object(life, 'SOURCE_PLIST', source_plist), patch.object(
                life, 'identities', return_value=(False, False)), patch.object(
                life.subprocess, 'run', side_effect=preflight):
            installed, active, snapshot = life.check_install(config)
        self.assertFalse(installed or active)
        self.assertEqual(snapshot[2], original)
        with patch.object(life, 'check_install', return_value=(False, False, snapshot)), patch.object(
                life, 'command'):
            life.install(config)
        self.assertEqual(life.CONFIG.read_bytes(), original)

    def test_failed_publication_restores_prior_installation(self):
        self.install_fixture()
        config = life.CONFIG.with_name('input-config')
        config.write_bytes(b'new')
        previous = {p: p.read_bytes() for p in (life.HELPER, life.PLIST, life.CONFIG, life.RECEIPT)}
        active = [True]
        failed = [False]
        write = life.write

        def launch(*args):
            active[0] = args[0] == 'bootstrap'

        def publish(path, data, mode):
            if path == life.PLIST and not failed[0]:
                failed[0] = True
                raise OSError('publication failed')
            write(path, data, mode)

        snapshot = (b'new helper', b'new plist', b'new config')
        with patch.object(life, 'check_install', return_value=(True, True, snapshot)), patch.object(
                life, 'loaded', side_effect=lambda: active[0]), patch.object(
                life, 'command', side_effect=launch), patch.object(life, 'write', side_effect=publish):
            with self.assertRaisesRegex(RuntimeError, 'prior installation restored'):
                life.install(config)
        self.assertTrue(active[0])
        for path, data in previous.items():
            self.assertEqual(path.read_bytes(), data)

    def test_failed_fresh_install_removes_only_published_files(self):
        config = life.CONFIG.with_name('new-config')
        config.write_bytes(b'new config')
        with patch.object(life, 'check_install', return_value=(False, False, (b'new helper', b'new plist', b'new config'))), patch.object(
                life, 'loaded', return_value=False), patch.object(
                life, 'command', side_effect=RuntimeError('bootstrap failed')):
            with self.assertRaisesRegex(RuntimeError, 'prior installation restored'):
                life.install(config)
        for path in (life.HELPER, life.PLIST, life.CONFIG, life.RECEIPT):
            self.assertFalse(path.exists())

    def test_destination_parent_symlink_and_writable_directory_are_rejected(self):
        base = life.RECEIPT.parent
        target = base / 'target'
        target.mkdir(mode=0o700)
        link = base / 'link'
        link.symlink_to(target, target_is_directory=True)
        with self.assertRaises((ValueError, OSError)):
            life.write(link / 'receipt', b'data', 0o600)
        self.assertFalse((target / 'receipt').exists())
        target.chmod(0o777)
        with self.assertRaisesRegex(ValueError, 'Unsafe destination directory'):
            life.write(target / 'receipt', b'data', 0o600)
        self.assertFalse((target / 'receipt').exists())

    def test_parent_inode_change_is_rejected(self):
        parent = life.RECEIPT.parent / 'destination'
        parent.mkdir(mode=0o700)
        with life.parent_fd(parent / 'receipt') as fd:
            parent.rename(parent.with_name('old'))
            parent.mkdir(mode=0o700)
            with self.assertRaisesRegex(ValueError, 'directory changed'):
                life.same_parent(parent / 'receipt', fd)

    def test_receipt_parent_is_checked_before_bootout(self):
        self.install_fixture()
        self.loaded.return_value = True
        bad = life.RECEIPT.parent / 'unsafe'
        bad.symlink_to(life.RECEIPT.parent, target_is_directory=True)
        life.RECEIPT = bad / 'receipt'
        with patch.object(life, 'command') as command:
            with self.assertRaises((ValueError, OSError)):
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
        with self.assertRaises((ValueError, OSError)):
            life.identities()

    def test_aggregate_checks_both_components_before_mutation(self):
        output = subprocess.run(['make', '-n', 'install'], cwd=ROOT.parent,
                                capture_output=True, text=True, check=True).stdout
        self.assertLess(output.index('unittest'), output.index('hermes_desktop.py install'))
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
