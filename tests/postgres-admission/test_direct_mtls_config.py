import unittest
from pathlib import Path


class DirectMTLSConfiguration(unittest.TestCase):
    def test_pooler_and_identity_mapping_share_first_hba_rule(self):
        root = Path(__file__).resolve().parents[2]
        text = (root / 'kubernetes/apps/postgres/cnpg/cluster/cluster.yaml').read_text()
        self.assertIn('hostssl all all all cert clientcert=verify-full map=pooler-map', text)
        self.assertIn('pooler-map pooler-rw +poolable', text)
        self.assertIn('- name: poolable', text)
        rgd = (root / 'kubernetes/apps/kro-system/kro/config/postgresdatabase-rgd.yaml').read_text()
        self.assertEqual(rgd.count('inRoles: [poolable]'), 2)
        self.assertIn(r'pooler-map /^(.*)$ \1', text)


if __name__ == '__main__':
    unittest.main()
