import json, unittest
from tools.mvp_pricing_review_gates import build_go_no_go_checklist

def gate(key,status='ready',evidence='fixture'):
 return {'key':key,'status':status,'evidence':evidence}
def fixture(**kw):
 d={'schema':'mvp-pricing-gates/v1','upstream_issues':['cs2-trading-site#94','cs2-trading-site#95','csgo-price-checker#17','market-intel#216'],'gates':[gate('canonical-item-identity'),gate('base-price'),gate('sticker-aware-unknown-state'),gate('provenance'),gate('fees'),gate('liquidity'),gate('human-review'),gate('rollback')],'proposed_features':['canonical-item-identity','base-price','sticker-aware-unknown-state','provenance','fees','liquidity','human-review','rollback','automatic-live-trading']}
 d.update(kw);return d
class T(unittest.TestCase):
 def test_all_ready_smallest_safe_slice(self):
  out=build_go_no_go_checklist(fixture())
  self.assertEqual(out['decision'],'conditional-go-fixture-only');self.assertEqual(set(out['minimum_slice']),{'canonical-item-identity','base-price','sticker-aware-unknown-state','provenance','fees','liquidity','human-review','rollback'})
 def test_missing_gate_no_go(self):
  f=fixture();f['gates']=[x for x in f['gates'] if x['key']!='rollback']
  out=build_go_no_go_checklist(f);self.assertEqual(out['decision'],'no-go');self.assertIn('rollback',out['missing_gates'])
 def test_unready_gate_no_go_and_no_duplicate_upstream(self):
  f=fixture();f['gates'][0]['status']='missing-evidence'
  out=build_go_no_go_checklist(f);self.assertEqual(out['decision'],'no-go');self.assertIn('canonical-item-identity',out['blocking_gates']);self.assertEqual(len(out['upstream_issues']),len(set(out['upstream_issues'])))
 def test_disabled_until_evidence(self):
  out=build_go_no_go_checklist(fixture())
  self.assertIn('automatic-live-trading',out['disabled_until_evidence']);self.assertNotIn('automatic-live-trading',out['minimum_slice'])
 def test_validation_and_fixture(self):
  with self.assertRaises(ValueError):build_go_no_go_checklist({'schema':'bad'})
  f=json.load(open('tests/fixtures/mvp_pricing_gates_v1.json'));out=build_go_no_go_checklist(f)
  self.assertEqual(out['schema'],'mvp-pricing-go-no-go/v1');self.assertIn('go_no_go_checklist',out)
if __name__=='__main__':unittest.main()
