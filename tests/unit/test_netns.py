import unittest
from agybox.errors import ManagerError
from agybox.netns import Namespace, firewall_rules
from agybox.model import new_id
from agybox.resolver import resolver_bytes


class NetworkRuleTests(unittest.TestCase):
    def test_firewall_order_and_no_fallback(self):
        rules = firewall_rules("ab0123456789ab", "10.65.0.7/32", ("10.64.0.1",), ("203.0.114.8",)).decode()
        self.assertEqual(rules.count("policy drop;"), 3)
        self.assertLess(rules.index("ip daddr { 203.0.114.8 } drop"), rules.index("udp dport 53 accept"))
        self.assertLess(rules.index("udp dport 53 accept"), rules.index("udp dport 53 drop"))
        self.assertLess(rules.index("udp dport 53 drop"), rules.index("ip daddr @denied_v4 drop"))
        self.assertIn('iifname "ab0123456789ab" meta nfproto ipv4 ct state established,related accept', rules)
        self.assertIn('oifname "ab0123456789ab" meta nfproto ipv4 accept', rules)
        self.assertIn("meta nfproto ipv6 drop", rules)
        self.assertIn("100.64.0.0/10", rules)
        self.assertTrue(firewall_rules("ab0123456789ab", "10.65.0.7/32", ("10.64.0.1",), (), replace=True).startswith(b"delete table inet agy_box\n"))

    def test_no_injected_rule_or_resolver(self):
        for dns in (("10.64.0.1\nflush ruleset",), ("::1",), ()):
            with self.assertRaises(ManagerError):
                firewall_rules("ab0123456789ab", "10.65.0.7/32", dns, ())
            with self.assertRaises(ManagerError):
                resolver_bytes(dns)
        with self.assertRaises(ManagerError):
            firewall_rules('lo"; flush ruleset;', "10.65.0.7/32", ("10.64.0.1",), ())
        self.assertIn(b"nameserver 10.64.0.1\n", resolver_bytes(("10.64.0.1",)))

    def test_generated_identity(self):
        namespace = Namespace(new_id(), new_id(), "a" * 64, 4, 12345)
        self.assertEqual(len(namespace.interface), 14)
        self.assertTrue(namespace.alias.endswith(namespace.operation))
        self.assertEqual(namespace.path.name, "agy-box-" + namespace.operation)
