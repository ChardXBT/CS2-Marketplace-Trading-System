SCHEMA='mvp-pricing-gates/v1';OUT='mvp-pricing-go-no-go/v1'
REQUIRED={'canonical-item-identity','base-price','sticker-aware-unknown-state','provenance','fees','liquidity','human-review','rollback'}
def build_go_no_go_checklist(d):
 if not isinstance(d,dict) or d.get('schema')!=SCHEMA:raise ValueError('schema')
 gates=d.get('gates');features=d.get('proposed_features')
 if not isinstance(gates,list) or not isinstance(features,list):raise ValueError('gates/features')
 by={}
 for g in gates:
  if not isinstance(g,dict) or not isinstance(g.get('key'),str):raise ValueError('gate')
  if g['key'] in by:raise ValueError('duplicate gate')
  by[g['key']]=g
 missing=sorted(REQUIRED-set(by));blocking=sorted(k for k in REQUIRED if k in by and by[k].get('status')!='ready')
 slice_keys=sorted(REQUIRED-set(missing)-set(blocking))
 disabled=sorted(set(features)-REQUIRED)
 go=not missing and not blocking
 lines=[]
 for k in sorted(REQUIRED):
  state='missing' if k in missing else ('ready' if k in by and by[k].get('status')=='ready' else 'blocking')
  lines.append(f'{k}: {state}')
 return {'schema':OUT,'decision':'conditional-go-fixture-only' if go else 'no-go','minimum_slice':slice_keys,'missing_gates':missing,'blocking_gates':blocking,'disabled_until_evidence':disabled,'upstream_issues':list(dict.fromkeys(d.get('upstream_issues',[]))),'go_no_go_checklist':lines,'non_goals':['deployment','live orders','live pricing changes'],'note':'Consumes upstream research issue evidence without duplicating it; conditional go is fixture-only and not launch authorization.'}
if __name__=='__main__':
 import json,sys
 o=build_go_no_go_checklist(json.load(open(sys.argv[1])));open(sys.argv[2],'w').write(json.dumps(o,indent=2));print('mvp pricing gates complete: decision='+o['decision'])
