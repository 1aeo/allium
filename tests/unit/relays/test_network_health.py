#!/usr/bin/env python3
"""
Test network health dashboard calculations and metrics
"""

import unittest
from unittest.mock import Mock, patch

from jinja2 import Environment

from allium.lib.network_health import calculate_network_health_metrics
from allium.lib.operator_analysis import compute_contact_display_data
from allium.lib.relays import Relays
from allium.lib.ip_utils import determine_ipv6_support

class TestNetworkHealthDashboard(unittest.TestCase):
    
    def setUp(self):
        """Set up test data"""
        self.sample_relay_data = {
            'relays': [
                {
                    'fingerprint': 'AAAA1111BBBB2222CCCC3333DDDD4444EEEE5555',
                    'contact': 'operator1@example.com',
                    'or_addresses': ['192.168.1.1:9001', '[2001:db8::1]:9001'],
                    'observed_bandwidth': 1000000,
                    'consensus_weight': 100,
                    'advertised_bandwidth': 1200000,
                    'flags': ['Fast', 'Stable', 'Running', 'V2Dir'],
                    'running': True,
                    'country': 'US',
                    'as': '12345',
                    'as_name': 'Test AS',
                    'first_seen': '2023-01-01 00:00:00',
                    'last_seen': '2024-01-01 00:00:00',
                    'platform': 'Tor 0.4.8.10 on Linux',
                    'version': '0.4.8.10',
                    'version_status': 'recommended',
                    'exit_policy': ['accept *:80', 'accept *:443', 'reject *:*'],
                    'uptime': 85.5
                }
            ]
        }

    def test_ipv6_support_detection(self):
        """Test IPv6 support determination"""
        # Both IPv4 and IPv6
        addresses_both = ['192.168.1.1:9001', '[2001:db8::1]:9001']
        self.assertEqual(determine_ipv6_support(addresses_both), 'both')
        
        # IPv4 only
        addresses_ipv4 = ['192.168.1.1:9001']
        self.assertEqual(determine_ipv6_support(addresses_ipv4), 'ipv4_only')
        
        # Empty addresses - updated expectation
        self.assertEqual(determine_ipv6_support([]), 'none')
        
        # IPv6 only
        addresses_ipv6 = ['[2001:db8::1]:9001']
        self.assertEqual(determine_ipv6_support(addresses_ipv6), 'ipv6_only')

    def test_network_health_calculation_basic(self):
        """Test basic network health metrics calculation"""
        relays_obj = Relays(
            output_dir="/tmp/test", 
            onionoo_url="http://test.url", 
            relay_data=self.sample_relay_data,
            use_bits=False,
            progress=False
        )
        calculate_network_health_metrics(relays_obj)
        
        # Should have network health data
        self.assertIn('network_health', relays_obj.json)
        health_data = relays_obj.json['network_health']
        
        # Check basic counts
        self.assertIn('relays_total', health_data)
        self.assertIn('exit_count', health_data)
        self.assertIn('guard_count', health_data)

    def test_ipv6_operator_tracking_fix(self):
        """Test that IPv6 operator tracking uses correct field name"""
        relays_obj = Relays(
            output_dir="/tmp/test", 
            onionoo_url="http://test.url", 
            relay_data=self.sample_relay_data,
            use_bits=False,
            progress=False
        )
        calculate_network_health_metrics(relays_obj)
        
        # Should have IPv6 AROI operator metrics
        health_data = relays_obj.json['network_health']
        self.assertIn('ipv4_only_aroi_operators', health_data)
        self.assertIn('both_ipv4_ipv6_aroi_operators', health_data)
        
    def test_consensus_weight_calculations(self):
        """Test consensus weight percentage calculations"""
        relays_obj = Relays(
            output_dir="/tmp/test", 
            onionoo_url="http://test.url", 
            relay_data=self.sample_relay_data,
            use_bits=False,
            progress=False
        )
        calculate_network_health_metrics(relays_obj)
        
        health_data = relays_obj.json['network_health']
        
        # Test percentage calculations exist
        if isinstance(health_data, dict):
            total_percentage = (
                health_data.get('guard_percentage', 0) +
                health_data.get('middle_percentage', 0) +
                health_data.get('exit_percentage', 0)
            )
            self.assertLessEqual(total_percentage, 100.0)  # Should not exceed 100%
        
    def test_exit_policy_analysis(self):
        """Test exit policy restriction analysis"""
        # Test with unrestricted exit
        unrestricted_relay = self.sample_relay_data['relays'][0].copy()
        unrestricted_relay['exit_policy'] = ['accept *:*']
        
        relays_obj = Relays(
            output_dir="/tmp/test", 
            onionoo_url="http://test.url", 
            relay_data=self.sample_relay_data,
            use_bits=False,
            progress=False
        )
        calculate_network_health_metrics(relays_obj)
        
        # Should have exit policy metrics
        health_data = relays_obj.json['network_health']
        self.assertIn('unrestricted_exits', health_data)
        self.assertIn('restricted_exits', health_data)
        self.assertIn('web_traffic_exits', health_data)

    def test_cw_bw_ratio_calculations(self):
        """Test CW/BW ratio calculations"""
        relays_obj = Relays(
            output_dir="/tmp/test", 
            onionoo_url="http://test.url", 
            relay_data=self.sample_relay_data,
            use_bits=False,
            progress=False
        )
        calculate_network_health_metrics(relays_obj)
        
        health_data = relays_obj.json['network_health']
        
        # Should have CW/BW ratios
        self.assertIn('exit_cw_bw_overall', health_data)
        self.assertIn('guard_cw_bw_overall', health_data)
        self.assertIn('middle_cw_bw_overall', health_data)

    def test_unique_families_count_fix(self):
        """Test that families_count correctly counts unique families, not family member entries"""
        # Create test data with 2 families:
        # Family 1: 3 relays (fingerprints A, B, C) 
        # Family 2: 2 relays (fingerprints D, E)
        # This should result in families_count = 2, not 5
        family_test_data = {
            'relays': [
                {
                    'fingerprint': 'AAAA1111BBBB2222CCCC3333DDDD4444EEEE5555',
                    'contact': 'operator1@example.com',
                    'effective_family': ['AAAA1111BBBB2222CCCC3333DDDD4444EEEE5555', 'BBBB2222CCCC3333DDDD4444EEEE5555AAAA1111', 'CCCC3333DDDD4444EEEE5555AAAA1111BBBB2222'],
                    'or_addresses': ['192.168.1.1:9001'],
                    'observed_bandwidth': 1000000,
                    'consensus_weight': 100,
                    'flags': ['Fast', 'Running'],
                    'running': True,
                    'country': 'US',
                    'first_seen': '2023-01-01 00:00:00',
                    'platform': 'Tor 0.4.8.10 on Linux',
                    'contact_md5': 'hash1'
                },
                {
                    'fingerprint': 'BBBB2222CCCC3333DDDD4444EEEE5555AAAA1111', 
                    'contact': 'operator1@example.com',
                    'effective_family': ['AAAA1111BBBB2222CCCC3333DDDD4444EEEE5555', 'BBBB2222CCCC3333DDDD4444EEEE5555AAAA1111', 'CCCC3333DDDD4444EEEE5555AAAA1111BBBB2222'],
                    'or_addresses': ['192.168.1.2:9001'],
                    'observed_bandwidth': 1000000,
                    'consensus_weight': 100,
                    'flags': ['Fast', 'Running'],
                    'running': True,
                    'country': 'US',
                    'first_seen': '2023-01-01 00:00:00',
                    'platform': 'Tor 0.4.8.10 on Linux',
                    'contact_md5': 'hash1'
                },
                {
                    'fingerprint': 'CCCC3333DDDD4444EEEE5555AAAA1111BBBB2222',
                    'contact': 'operator1@example.com',
                    'effective_family': ['AAAA1111BBBB2222CCCC3333DDDD4444EEEE5555', 'BBBB2222CCCC3333DDDD4444EEEE5555AAAA1111', 'CCCC3333DDDD4444EEEE5555AAAA1111BBBB2222'],
                    'or_addresses': ['192.168.1.3:9001'],
                    'observed_bandwidth': 1000000,
                    'consensus_weight': 100,
                    'flags': ['Fast', 'Running'],
                    'running': True,
                    'country': 'US',
                    'first_seen': '2023-01-01 00:00:00',
                    'platform': 'Tor 0.4.8.10 on Linux',
                    'contact_md5': 'hash1'
                },
                {
                    'fingerprint': 'DDDD4444EEEE5555AAAA1111BBBB2222CCCC3333',
                    'contact': 'operator2@example.com',
                    'effective_family': ['DDDD4444EEEE5555AAAA1111BBBB2222CCCC3333', 'EEEE5555AAAA1111BBBB2222CCCC3333DDDD4444'],
                    'or_addresses': ['192.168.1.4:9001'],
                    'observed_bandwidth': 1000000,
                    'consensus_weight': 100,
                    'flags': ['Fast', 'Running'],
                    'running': True,
                    'country': 'DE',
                    'first_seen': '2023-01-01 00:00:00',
                    'platform': 'Tor 0.4.8.10 on Linux',
                    'contact_md5': 'hash2'
                },
                {
                    'fingerprint': 'EEEE5555AAAA1111BBBB2222CCCC3333DDDD4444',
                    'contact': 'operator2@example.com',
                    'effective_family': ['DDDD4444EEEE5555AAAA1111BBBB2222CCCC3333', 'EEEE5555AAAA1111BBBB2222CCCC3333DDDD4444'],
                    'or_addresses': ['192.168.1.5:9001'],
                    'observed_bandwidth': 1000000,
                    'consensus_weight': 100,
                    'flags': ['Fast', 'Running'],
                    'running': True,
                    'country': 'DE',
                    'first_seen': '2023-01-01 00:00:00',
                    'platform': 'Tor 0.4.8.10 on Linux',
                    'contact_md5': 'hash2'
                }
            ]
        }
        
        relays_obj = Relays(
            output_dir="/tmp/test", 
            onionoo_url="http://test.url", 
            relay_data=family_test_data,
            use_bits=False,
            progress=False
        )
        
        # Process data to create family sorted data structure
        relays_obj._categorize()
        calculate_network_health_metrics(relays_obj)
        
        # Verify the fix: should count 2 unique families, not 5 family member entries
        health_data = relays_obj.json['network_health']
        self.assertEqual(health_data['families_count'], 2, 
                         "families_count should count unique families (2), not family member entries (5)")
        
        # Verify that the old incorrect calculation would have returned 5
        # by checking the length of the sorted family data structure
        raw_family_count = len(relays_obj.json["sorted"].get('family', {}))
        self.assertEqual(raw_family_count, 5, 
                         "The raw family data structure should have 5 entries (one per family member)")
        
        # Verify families_count is different from raw count (proves the fix works)
        self.assertNotEqual(health_data['families_count'], raw_family_count,
                           "families_count should be different from raw family member count")

    def test_intelligence_engine_families_count_fix(self):
        """Test that intelligence engine also correctly counts unique families, not family member entries"""
        # Use the same test data as the previous test
        family_test_data = {
            'relays': [
                {
                    'fingerprint': 'AAAA1111BBBB2222CCCC3333DDDD4444EEEE5555',
                    'contact': 'operator1@example.com',
                    'effective_family': ['AAAA1111BBBB2222CCCC3333DDDD4444EEEE5555', 'BBBB2222CCCC3333DDDD4444EEEE5555AAAA1111', 'CCCC3333DDDD4444EEEE5555AAAA1111BBBB2222'],
                    'or_addresses': ['192.168.1.1:9001'],
                    'observed_bandwidth': 1000000,
                    'consensus_weight': 100,
                    'flags': ['Fast', 'Running'],
                    'running': True,
                    'country': 'US',
                    'first_seen': '2023-01-01 00:00:00',
                    'platform': 'Tor 0.4.8.10 on Linux',
                    'contact_md5': 'hash1'
                },
                {
                    'fingerprint': 'BBBB2222CCCC3333DDDD4444EEEE5555AAAA1111', 
                    'contact': 'operator1@example.com',
                    'effective_family': ['AAAA1111BBBB2222CCCC3333DDDD4444EEEE5555', 'BBBB2222CCCC3333DDDD4444EEEE5555AAAA1111', 'CCCC3333DDDD4444EEEE5555AAAA1111BBBB2222'],
                    'or_addresses': ['192.168.1.2:9001'],
                    'observed_bandwidth': 1000000,
                    'consensus_weight': 100,
                    'flags': ['Fast', 'Running'],
                    'running': True,
                    'country': 'US',
                    'first_seen': '2023-01-01 00:00:00',
                    'platform': 'Tor 0.4.8.10 on Linux',
                    'contact_md5': 'hash1'
                },
                {
                    'fingerprint': 'CCCC3333DDDD4444EEEE5555AAAA1111BBBB2222',
                    'contact': 'operator1@example.com',
                    'effective_family': ['AAAA1111BBBB2222CCCC3333DDDD4444EEEE5555', 'BBBB2222CCCC3333DDDD4444EEEE5555AAAA1111', 'CCCC3333DDDD4444EEEE5555AAAA1111BBBB2222'],
                    'or_addresses': ['192.168.1.3:9001'],
                    'observed_bandwidth': 1000000,
                    'consensus_weight': 100,
                    'flags': ['Fast', 'Running'],
                    'running': True,
                    'country': 'US',
                    'first_seen': '2023-01-01 00:00:00',
                    'platform': 'Tor 0.4.8.10 on Linux',
                    'contact_md5': 'hash1'
                },
                {
                    'fingerprint': 'DDDD4444EEEE5555AAAA1111BBBB2222CCCC3333',
                    'contact': 'operator2@example.com',
                    'effective_family': ['DDDD4444EEEE5555AAAA1111BBBB2222CCCC3333', 'EEEE5555AAAA1111BBBB2222CCCC3333DDDD4444'],
                    'or_addresses': ['192.168.1.4:9001'],
                    'observed_bandwidth': 1000000,
                    'consensus_weight': 100,
                    'flags': ['Fast', 'Running'],
                    'running': True,
                    'country': 'DE',
                    'first_seen': '2023-01-01 00:00:00',
                    'platform': 'Tor 0.4.8.10 on Linux',
                    'contact_md5': 'hash2'
                },
                {
                    'fingerprint': 'EEEE5555AAAA1111BBBB2222CCCC3333DDDD4444',
                    'contact': 'operator2@example.com',
                    'effective_family': ['DDDD4444EEEE5555AAAA1111BBBB2222CCCC3333', 'EEEE5555AAAA1111BBBB2222CCCC3333DDDD4444'],
                    'or_addresses': ['192.168.1.5:9001'],
                    'observed_bandwidth': 1000000,
                    'consensus_weight': 100,
                    'flags': ['Fast', 'Running'],
                    'running': True,
                    'country': 'DE',
                    'first_seen': '2023-01-01 00:00:00',
                    'platform': 'Tor 0.4.8.10 on Linux',
                    'contact_md5': 'hash2'
                }
            ]
        }
        
        relays_obj = Relays(
            output_dir="/tmp/test", 
            onionoo_url="http://test.url", 
            relay_data=family_test_data,
            use_bits=False,
            progress=False
        )
        
        # Process data to create sorted data structure and generate smart context
        relays_obj._categorize()
        relays_obj._generate_smart_context()
        
        # Verify intelligence engine uses correct unique family count
        smart_context = relays_obj.json.get('smart_context', {})
        basic_relationships = smart_context.get('basic_relationships', {})
        template_optimized = basic_relationships.get('template_optimized', {})
        
        intelligence_families_count = template_optimized.get('total_families', -1)
        self.assertEqual(intelligence_families_count, 2, 
                         "Intelligence engine total_families should count unique families (2), not family member entries (5)")
        
        # Verify this matches the network health dashboard calculation
        calculate_network_health_metrics(relays_obj)
        health_data = relays_obj.json['network_health']
        self.assertEqual(intelligence_families_count, health_data['families_count'],
                        "Intelligence engine total_families should match network health families_count")

    def test_happy_family_migration_metrics(self):
        """Test Happy Family Key Migration metrics with mixed relay versions.
        
        Verifies that hf_ready_authorities only counts VOTING authorities
        (excludes non-voting authorities like Serge who have the Authority flag).
        """
        relay_data = {
            'relays': [
                {
                    'fingerprint': 'A' * 40,
                    'nickname': 'moria1',  # Known voting authority name
                    'contact': 'op@example.com',
                    'or_addresses': ['1.2.3.4:9001'],
                    'observed_bandwidth': 1000000,
                    'consensus_weight': 100,
                    'advertised_bandwidth': 1200000,
                    'flags': ['Fast', 'Guard', 'Running', 'V2Dir', 'Authority'],
                    'running': True,
                    'country': 'US',
                    'as': '12345',
                    'as_name': 'Test AS',
                    'first_seen': '2023-01-01 00:00:00',
                    'platform': 'Tor 0.4.9.5 on Linux',
                    'version': '0.4.9.5',
                    'version_status': 'recommended',
                    'recommended_version': True,
                    'aroi_domain': 'example.com',
                },
                {
                    'fingerprint': 'B' * 40,
                    'contact': 'op@example.com',
                    'or_addresses': ['1.2.3.5:9001'],
                    'observed_bandwidth': 500000,
                    'consensus_weight': 50,
                    'advertised_bandwidth': 600000,
                    'flags': ['Fast', 'Stable', 'Running', 'V2Dir'],
                    'running': True,
                    'country': 'DE',
                    'as': '67890',
                    'as_name': 'Test AS 2',
                    'first_seen': '2023-06-01 00:00:00',
                    'platform': 'Tor 0.4.8.12 on Linux',
                    'version': '0.4.8.12',
                    'version_status': 'recommended',
                    'recommended_version': True,
                    'aroi_domain': 'example.com',
                },
                {
                    'fingerprint': 'C' * 40,
                    'contact': 'op2@example2.com',
                    'or_addresses': ['1.2.3.6:9001'],
                    'observed_bandwidth': 800000,
                    'consensus_weight': 80,
                    'advertised_bandwidth': 900000,
                    'flags': ['Fast', 'Exit', 'Running', 'V2Dir'],
                    'running': True,
                    'country': 'FR',
                    'as': '11111',
                    'as_name': 'Test AS 3',
                    'first_seen': '2024-01-01 00:00:00',
                    'platform': 'Tor 0.4.9.3 on Linux',
                    'version': '0.4.9.3',
                    'version_status': 'recommended',
                    'recommended_version': True,
                    'aroi_domain': 'example2.com',
                },
                {
                    # Serge-like non-voting authority: has Authority flag + v0.4.9.x+
                    # but should NOT be counted in hf_ready_authorities
                    'fingerprint': 'D' * 40,
                    'nickname': 'Serge',
                    'contact': 'serge@example.com',
                    'or_addresses': ['1.2.3.7:9001'],
                    'observed_bandwidth': 200000,
                    'consensus_weight': 20,
                    'advertised_bandwidth': 250000,
                    'flags': ['Fast', 'Running', 'V2Dir', 'Authority'],
                    'running': True,
                    'country': 'US',
                    'as': '12345',
                    'as_name': 'Test AS',
                    'first_seen': '2023-01-01 00:00:00',
                    'platform': 'Tor 0.4.9.5 on Linux',
                    'version': '0.4.9.5',
                    'version_status': 'recommended',
                    'recommended_version': True,
                    'aroi_domain': 'serge.example.com',
                },
            ]
        }
        
        relays_obj = Relays(
            output_dir="/tmp/test",
            onionoo_url="http://test.url",
            relay_data=relay_data,
            use_bits=False,
            progress=False
        )
        calculate_network_health_metrics(relays_obj)
        
        health = relays_obj.json['network_health']
        
        # 3 of 4 relays run v0.4.9.x+ (A=moria1, C=exit, D=Serge)
        self.assertEqual(health['hf_ready_relays'], 3)
        self.assertEqual(health['hf_not_ready_relays'], 1)
        
        # Only 1 VOTING authority on v0.4.9.x+ (moria1).
        # Serge has Authority flag + v0.4.9.x+ but is NOT a voting authority,
        # so it must be excluded from hf_ready_authorities.
        self.assertEqual(health['hf_ready_authorities'], 1,
                         "hf_ready_authorities should only count voting authorities "
                         "(moria1=1), excluding non-voting Serge")
        
        # 1 exit relay ready, 1 guard relay ready (moria1 with Guard flag)
        self.assertEqual(health['hf_ready_exit_relays'], 1)
        self.assertEqual(health['hf_ready_guard_relays'], 1)
        
        # Consensus method should be None (no collector data in unit test)
        self.assertIsNone(health['hf_consensus_method'])
        # No hardcoded "required" method — we only show what Tor says
        self.assertIn('hf_consensus_method_max', health)
        
        # hf_consensus_total_voters falls back to get_voting_authority_count() = 9
        # (not authority_count which would include Serge)
        self.assertEqual(health['hf_consensus_total_voters'], 9,
                         "hf_consensus_total_voters should fall back to "
                         "get_voting_authority_count() (9) when no collector data")
        
        # hf_method_threshold: (9*2)//3 + 1 = 7
        self.assertEqual(health['hf_method_threshold'], 7,
                         "hf_method_threshold should be computed from fallback voter count (9)")
        
        # hf_max_method_support falls back to hf_ready_authorities when no collector data
        self.assertEqual(health['hf_max_method_support'], health['hf_ready_authorities'],
                         "hf_max_method_support should fall back to ready authorities count")
        
        # Family-cert count should be 0 (no descriptor data in unit test)
        self.assertEqual(health['hf_family_cert_count'], 0)
        
        # Consensus params should be None (no collector data)
        self.assertIsNone(health['hf_use_family_ids'])
        self.assertIsNone(health['hf_use_family_lists'])
        
        # Bandwidth: relay A (1000000) + relay C (800000) + relay D (200000) = 2000000
        self.assertEqual(health['hf_ready_bandwidth'], 2000000)
        
        # Ready relay percentage: 3/4 = 75%
        self.assertAlmostEqual(health['hf_ready_relays_percentage'], 3/4 * 100, places=1)

    def test_happy_family_version_edge_cases(self):
        """Test _is_happy_family_ready version parsing edge cases"""
        from allium.lib.network_health import calculate_network_health_metrics
        
        # Access the nested helper by running a minimal calculation
        relay_data = {
            'relays': [
                {
                    'fingerprint': 'A' * 40,
                    'contact': '',
                    'or_addresses': ['1.2.3.4:9001'],
                    'observed_bandwidth': 100,
                    'consensus_weight': 1,
                    'advertised_bandwidth': 100,
                    'flags': ['Running'],
                    'running': True,
                    'country': 'US',
                    'as': '12345',
                    'as_name': 'Test',
                    'first_seen': '2023-01-01 00:00:00',
                    'platform': 'Tor 0.4.9.1-alpha on Linux',
                    'version': '0.4.9.1-alpha',
                    'version_status': 'experimental',
                },
                {
                    'fingerprint': 'B' * 40,
                    'contact': '',
                    'or_addresses': ['1.2.3.5:9001'],
                    'observed_bandwidth': 100,
                    'consensus_weight': 1,
                    'advertised_bandwidth': 100,
                    'flags': ['Running'],
                    'running': True,
                    'country': 'US',
                    'as': '12345',
                    'as_name': 'Test',
                    'first_seen': '2023-01-01 00:00:00',
                    'platform': 'Tor 0.4.9.4-rc-dev on Linux',
                    'version': '0.4.9.4-rc-dev',
                    'version_status': 'experimental',
                },
                {
                    'fingerprint': 'C' * 40,
                    'contact': '',
                    'or_addresses': ['1.2.3.6:9001'],
                    'observed_bandwidth': 100,
                    'consensus_weight': 1,
                    'advertised_bandwidth': 100,
                    'flags': ['Running'],
                    'running': True,
                    'country': 'US',
                    'as': '12345',
                    'as_name': 'Test',
                    'first_seen': '2023-01-01 00:00:00',
                    'platform': 'Tor 0.4.8.22 on Linux',
                    'version': '0.4.8.22',
                    'version_status': 'recommended',
                },
                {
                    'fingerprint': 'D' * 40,
                    'contact': '',
                    'or_addresses': ['1.2.3.7:9001'],
                    'observed_bandwidth': 100,
                    'consensus_weight': 1,
                    'advertised_bandwidth': 100,
                    'flags': ['Running'],
                    'running': True,
                    'country': 'US',
                    'as': '12345',
                    'as_name': 'Test',
                    'first_seen': '2023-01-01 00:00:00',
                    'platform': 'Tor 0.4.9.0 on Linux',
                    'version': '0.4.9.0',
                    'version_status': 'experimental',
                },
            ]
        }
        
        relays_obj = Relays(
            output_dir="/tmp/test",
            onionoo_url="http://test.url",
            relay_data=relay_data,
            use_bits=False,
            progress=False
        )
        calculate_network_health_metrics(relays_obj)
        
        health = relays_obj.json['network_health']
        
        # 0.4.9.1-alpha → ready (>= 0.4.9.1)
        # 0.4.9.4-rc-dev → ready
        # 0.4.8.22 → NOT ready
        # 0.4.9.0 → NOT ready (< 0.4.9.1)
        self.assertEqual(health['hf_ready_relays'], 2, 
                         "0.4.9.1-alpha and 0.4.9.4-rc-dev should be ready, 0.4.8.22 and 0.4.9.0 should not")

    def test_bandwidth_formatting_no_double_conversion(self):
        """Test that bandwidth values are NOT double-converted when use_bits=True.
        
        BandwidthFormatter already converts bytes→bits internally via its divisors
        (e.g. Gbit/s divisor = 10^9/8). Previously, network_health.py had a bw_mult=8
        that caused 8x inflation of all bandwidth values.
        
        This test verifies the fix by checking that the same relay bandwidth value
        produces consistent formatting between relay-level and health-level display.
        """
        # Create a relay with exactly 125,000,000 bytes/s = 1 Gbit/s
        relay_data = {
            'relays': [
                {
                    'fingerprint': 'A' * 40,
                    'contact': 'op@example.com',
                    'or_addresses': ['1.2.3.4:9001'],
                    'observed_bandwidth': 125000000,  # Exactly 1 Gbit/s
                    'consensus_weight': 1000,
                    'advertised_bandwidth': 125000000,
                    'flags': ['Fast', 'Guard', 'Running', 'V2Dir', 'Stable'],
                    'running': True,
                    'country': 'US',
                    'as': '12345',
                    'as_name': 'Test AS',
                    'first_seen': '2023-01-01 00:00:00',
                    'platform': 'Tor 0.4.8.10 on Linux',
                    'version': '0.4.8.10',
                    'version_status': 'recommended',
                    'recommended_version': True,
                },
            ]
        }
        
        # Test with use_bits=True (the default)
        relays_bits = Relays(
            output_dir="/tmp/test",
            onionoo_url="http://test.url",
            relay_data=relay_data,
            use_bits=True,
            progress=False
        )
        calculate_network_health_metrics(relays_bits)
        health_bits = relays_bits.json['network_health']
        
        # 125,000,000 bytes/s = 1.00 Gbit/s — verify it shows ~1 Gbit/s, NOT 8 Gbit/s
        total_bw_bits = health_bits['total_bandwidth_formatted']
        self.assertIn('Gbit/s', total_bw_bits, 
                      f"Expected Gbit/s unit, got: {total_bw_bits}")
        # Extract the numeric value
        numeric_str = total_bw_bits.replace('Gbit/s', '').strip()
        numeric_val = float(numeric_str)
        self.assertAlmostEqual(numeric_val, 1.0, delta=0.1,
                               msg=f"Expected ~1.0 Gbit/s, got {numeric_val} Gbit/s (8x would be {numeric_val})")
        
        # Also test with use_bits=False for comparison
        relays_bytes = Relays(
            output_dir="/tmp/test",
            onionoo_url="http://test.url",
            relay_data=relay_data,
            use_bits=False,
            progress=False
        )
        calculate_network_health_metrics(relays_bytes)
        health_bytes = relays_bytes.json['network_health']
        
        # 125,000,000 bytes/s = 125 MB/s
        total_bw_bytes = health_bytes['total_bandwidth_formatted']
        self.assertIn('MB/s', total_bw_bytes,
                      f"Expected MB/s unit, got: {total_bw_bytes}")

    def test_exit_policy_port_detection_accuracy(self):
        """Test that exit policy port detection doesn't false-positive on similar ports.
        
        Previously used substring matching ('80' in policy) which would match '8080'.
        Now uses proper port range parsing via _port_in_rules().
        """
        relay_data = {
            'relays': [
                {
                    'fingerprint': 'A' * 40,
                    'contact': '',
                    'or_addresses': ['1.2.3.4:9001'],
                    'observed_bandwidth': 100000,
                    'consensus_weight': 10,
                    'advertised_bandwidth': 100000,
                    'flags': ['Exit', 'Fast', 'Running', 'V2Dir'],
                    'running': True,
                    'country': 'US',
                    'as': '12345',
                    'as_name': 'Test',
                    'first_seen': '2023-01-01 00:00:00',
                    'platform': 'Tor 0.4.8.10 on Linux',
                    'version': '0.4.8.10',
                    'exit_policy_summary': {
                        'accept': ['8080', '8443']  # Only proxy ports, NOT 80/443
                    },
                    'exit_policy': ['accept *:8080', 'accept *:8443', 'reject *:*'],
                },
            ]
        }
        
        relays_obj = Relays(
            output_dir="/tmp/test",
            onionoo_url="http://test.url",
            relay_data=relay_data,
            use_bits=False,
            progress=False
        )
        calculate_network_health_metrics(relays_obj)
        health = relays_obj.json['network_health']
        
        # Port 8080 should NOT count as web traffic (ports 80/443)
        self.assertEqual(health['web_traffic_exits'], 0,
                         "Relay with only port 8080/8443 should NOT be counted as web traffic exit")
        
        # Should NOT be unrestricted (only 2 specific ports)
        self.assertEqual(health['unrestricted_exits'], 0,
                         "Relay with only ports 8080/8443 should NOT be unrestricted")


def _relay(fingerprint, contact, weight, version, status, recommended):
    return {
        'fingerprint': fingerprint,
        'contact': contact,
        'or_addresses': ['1.2.3.4:9001'],
        'observed_bandwidth': 100000,
        'consensus_weight': weight,
        'advertised_bandwidth': 100000,
        'flags': ['Running', 'Fast'],
        'running': True,
        'country': 'DE',
        'as': '1',
        'as_name': 'Test',
        'first_seen': '2024-01-01 00:00:00',
        'platform': f'Tor {version} on Linux',
        'version': version,
        'version_status': status,
        'recommended_version': recommended,
    }


class TestObsoleteOperatorRanking(unittest.TestCase):
    """Highest-weight obsolete operators reuse the network-health relay scan."""

    def test_ranks_named_operators_and_skips_empty_contacts(self):
        relays = []
        relays.append(_relay('A' * 40, 'big@example.com', 500, '0.4.9.11', 'obsolete', False))
        relays.append(_relay('B' * 40, 'big@example.com', 500, '0.4.9.11', 'obsolete', False))
        relays.append(_relay('C' * 40, 'part@example.com', 300, '0.4.9.5', 'obsolete', False))
        relays.append(_relay('D' * 40, 'part@example.com', 100, '0.4.9.14', 'recommended', True))
        relays.append(_relay('E' * 40, 'mid@example.com', 100, '0.4.9.11', 'obsolete', False))
        relays.append(_relay('F' * 40, 'low@example.com', 50, '0.4.9.11', 'obsolete', False))
        relays.append(_relay('1' * 40, 'tail@example.com', 40, '0.4.9.11', 'obsolete', False))
        relays.append(_relay('2' * 40, 'tiny@example.com', 10, '0.4.9.11', 'obsolete', False))
        relays.append(_relay('3' * 40, '', 9000, '0.4.9.11', 'obsolete', False))
        relays.append(_relay('4' * 40, 'odd@example.com', 10, '0.4.8.22', 'recommended', True))
        for i in range(10):
            relays.append(_relay(f'{i:040x}', 'rec@example.com', 10, '0.4.9.14', 'recommended', True))

        relays_obj = Relays(
            output_dir="/tmp/test", onionoo_url="http://test.url",
            relay_data={'relays': relays}, use_bits=False, progress=False,
        )
        calculate_network_health_metrics(relays_obj)
        health = relays_obj.json['network_health']
        top = health['obsolete_operator_top']
        self.assertEqual([row['display_name'] for row in top], [
            'big@example.com', 'part@example.com', 'mid@example.com', 'low@example.com',
        ])
        self.assertEqual(top[0]['count_label'], '2 relays')
        self.assertIn('al-status-danger-bold', top[0]['weight_html'])
        self.assertIn('2 relays on 0.4.9.11', top[0]['weight_html'])
        self.assertIn('Recommended now: 0.4.9.14.', top[0]['weight_suffix'])
        self.assertNotIn('0.4.8.22', top[0]['weight_suffix'])
        self.assertEqual(top[1]['count_label'], '1 of 2')
        self.assertIn('The other relay is on 0.4.9.14.', top[1]['weight_suffix'])
        self.assertNotIn('tail@example.com', health['obsolete_operators'])
        # Empty contact never becomes a linked operator.
        self.assertTrue(all(row['display_name'] != 'none' for row in top))

        big_hash = top[0]['contact_hash']
        blank = {
            'guard_count': 0, 'middle_count': 0, 'exit_count': 0,
            'guard_bandwidth': 0, 'middle_bandwidth': 0, 'exit_bandwidth': 0,
            'guard_consensus_weight_fraction': 0, 'middle_consensus_weight_fraction': 0,
            'exit_consensus_weight_fraction': 0,
        }
        shown = compute_contact_display_data(
            blank, 'Mbit/s', {}, big_hash,
            [r for r in relays_obj.json['relays'] if r.get('contact_md5') == big_hash],
            relays_obj,
        )
        li = shown['operator_intelligence']['obsolete_weight_li']
        self.assertIn('class="al-status-danger-bold"', li)
        self.assertIn('Obsolete consensus weight', li)
        tail = next(r for r in relays_obj.json['relays'] if r.get('contact') == 'tail@example.com')
        hidden = compute_contact_display_data(
            blank, 'Mbit/s', {}, tail['contact_md5'], [tail], relays_obj,
        )
        self.assertNotIn('obsolete_weight_li', hidden['operator_intelligence'])

    def test_contact_and_relay_markup_is_absent_for_other_operators(self):
        """Unaffected pages keep the previous version-compliance markup."""
        from pathlib import Path
        env = Environment(trim_blocks=True, lstrip_blocks=True, autoescape=True)
        contact_src = Path('allium/templates/contact.html').read_text()
        start = contact_src.index('{% if intelligence.version_compliance %}')
        end = contact_src.index('{% if intelligence.family_support_counts %}')
        contact_html = env.from_string(contact_src[start:end]).render(intelligence={
            'version_compliance': '<span class="al-rating-poor">Poor</span>, 0 (0%) compliant',
            'version_status': '<span class="al-rating-poor">Poor</span>, 1 (100%) obsolete',
        })
        self.assertNotIn('version-compliance', contact_html)
        self.assertNotIn('Obsolete consensus weight', contact_html)
        self.assertIn('Version Status', contact_html)

        relay_src = Path('allium/templates/relay-info.html').read_text()
        marker = 'Update urgently. See'
        line_start = relay_src.rfind('<span class="al-text-small-muted">', 0, relay_src.index(marker))
        line_end = relay_src.index('{% elif', relay_src.index(marker))
        relay_html = env.from_string(relay_src[line_start:line_end]).render(
            relay={'version_status': 'obsolete', 'contact_md5': 'abc', 'version': '0.4.9.11'},
            relays={'json': {'network_health': {'obsolete_operators': {}}}},
            page_ctx=type('P', (), {'path_prefix': ''})(),
        )
        self.assertIn('Update urgently', relay_html)
        self.assertNotIn('Operator versions', relay_html)

    def test_dashboard_header_names_consensus_weight(self):
        """The version-compliance list is ranked by obsolete consensus weight."""
        from pathlib import Path
        env = Environment(trim_blocks=True, lstrip_blocks=True, autoescape=True)
        src = Path('allium/templates/network-health-dashboard.html').read_text()
        start = src.index('{% if relays.json.network_health.obsolete_operator_top %}')
        end = src.index('{% endif %}', start) + len('{% endif %}')
        operators = [
            {
                'contact_hash': f'hash{i}',
                'weight_pct': pct,
                'display_name': name,
                'count_label': count,
                'title': f'{pct} from {count}',
            }
            for i, (pct, name, count) in enumerate((
                ('1.75%', 'relayon.org', '83 relays'),
                ('0.93%', 'KeFF NOC', '39 relays'),
                ('0.58%', 'abuse@datalix.de', '10 relays'),
                ('0.37%', 'nos-oignons.net', '20 of 54'),
            ))
        ]
        html = env.from_string(src[start:end]).render(
            relays={'json': {'network_health': {'obsolete_operator_top': operators}}},
            page_ctx=type('P', (), {'path_prefix': ''})(),
        )
        self.assertIn(
            'Top 4 obsolete operators<br>by consensus weight',
            html,
        )
        self.assertLess(
            html.index('obsolete operators'),
            html.index('by consensus weight'),
        )

def _ratio_relay(index, contact, country, asn):
    """One relay for the avg_aroi_per_as ordering test."""
    return {
        'fingerprint': f'{index}' * 40,
        'nickname': f'r{index}',
        'contact': contact,
        'or_addresses': [f'192.0.2.{index}:9001'],
        'observed_bandwidth': 1000000,
        'consensus_weight': 100,
        'flags': ['Running', 'Valid'],
        'running': True,
        'country': country,
        'country_name': country,
        'as': asn,
        'as_name': asn,
        'first_seen': '2024-01-01 00:00:00',
        'last_seen': '2026-11-28 00:00:00',
        'last_restarted': '2026-11-01 00:00:00',
        'platform': 'Tor 0.4.8.12 on Linux',
        'version': '0.4.8.12',
        'recommended_version': True,
    }


def _ratio_relay_set(tmp_path, contacts=None, **enrich):
    """Bandwidth enrichment. Default contacts: one operator and one short contact."""
    if contacts is None:
        contacts = (('operator@example.com', 'de', 'AS1'), ('x', 'us', 'AS2'))
    relay_set = Relays(
        output_dir=str(tmp_path),
        onionoo_url='https://onionoo.example.invalid/details',
        relay_data={
            'relays_published': '2026-11-28 00:00:00',
            'relays': [
                _ratio_relay(index, contact, country, asn)
                for index, (contact, country, asn) in enumerate(contacts, start=1)
            ],
        },
        filter_downtime_days=0,
        mp_workers=0,
        defer_leaderboards=True,
    )
    relay_set.enrich_with_api_data(
        bandwidth_data={'relays': [], 'relays_published': '2026-11-28 00:00:00'},
        **enrich,
    )
    return relay_set


def test_bandwidth_health_uses_leaderboard_operator_count(tmp_path):
    """avg_aroi_per_as uses the leaderboard count, not every contact group.

    The short contact is a contact group and not an AROI operator. Health
    runs before the boards exist, so the ratio has to be refreshed after.
    """
    relay_set = _ratio_relay_set(tmp_path)
    health = relay_set.json['network_health']
    operators = relay_set.json['aroi_leaderboards']['summary']['total_operators']
    assert operators == 1
    assert len(relay_set.json['sorted']['contact']) == 2
    assert health['avg_aroi_per_as'] == round(operators / health['unique_as_count'], 1)


def test_empty_leaderboards_use_zero_operator_ratio(tmp_path):
    """No qualifying contact stores {} and the ratio must become zero.

    A truthiness check skips that dict, leaving the contact-group ratio.
    """
    relay_set = _ratio_relay_set(
        tmp_path, contacts=(('x', 'de', 'AS1'), ('ab', 'us', 'AS2')))
    assert relay_set.json['aroi_leaderboards'] == {}
    assert len(relay_set.json['sorted']['contact']) == 2
    assert relay_set.json['network_health']['avg_aroi_per_as'] == 0.0


def test_empty_leaderboards_dns_failure_uses_zero_operator_ratio(tmp_path, monkeypatch):
    """A failed exit-DNS refresh must also accept an empty board dict."""
    def _boom(self):
        raise RuntimeError('dns failed')

    monkeypatch.setattr(Relays, '_attach_exit_dns_health_data', _boom)
    relay_set = _ratio_relay_set(
        tmp_path,
        contacts=(('x', 'de', 'AS1'), ('ab', 'us', 'AS2')),
        exit_dns_health_data={'results': []},
    )
    assert relay_set.json['aroi_leaderboards'] == {}
    assert relay_set.json['network_health']['avg_aroi_per_as'] == 0.0


def test_exit_dns_failure_still_uses_leaderboard_operator_count(tmp_path, monkeypatch):
    """A failed exit-DNS refresh must not leave the pre-leaderboard ratio."""
    def _boom(self):
        raise RuntimeError('dns failed')

    monkeypatch.setattr(Relays, '_attach_exit_dns_health_data', _boom)
    relay_set = _ratio_relay_set(tmp_path, exit_dns_health_data={'results': []})
    health = relay_set.json['network_health']
    operators = relay_set.json['aroi_leaderboards']['summary']['total_operators']
    assert health['avg_aroi_per_as'] == round(operators / health['unique_as_count'], 1)


if __name__ == '__main__':
    unittest.main() 