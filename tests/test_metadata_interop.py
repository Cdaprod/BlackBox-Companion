import copy
import json
import unittest
from pathlib import Path
from fastapi import FastAPI
from fastapi.testclient import TestClient
from bridge.metadata_observations import valid_value, validate_result, bounded_json
from bridge.metadata_comparison import keyword_key
from bridge.metadata_audit import values_hash
from bridge.metadata_plan_binding import canonical_plan_binding, parse_canonical_plan

FIXTURE=json.loads((Path(__file__).parent/'fixtures/metadata_interop_v1.json').read_text())


class InteropTests(unittest.TestCase):
    def test_normalization_and_typed_observations(self):
        for value,key in FIXTURE['normalization']:
            self.assertEqual(keyword_key(value),key)
        for field,value,state in FIXTURE['observations']:
            with self.subTest(field=field,value=value):
                self.assertEqual(valid_value(field,value),state=='observed')
                raw={'revision_before':'r','revision_after':'r','network_allowed':False,
                     'fields':{field:{'state':state,'value':value if state=='observed' else None}}}
                self.assertEqual(validate_result(raw,'r',[field])[field]['state'],state)
        for field,unit,count,ok in FIXTURE['limits']:
            value=unit*count
            self.assertEqual(valid_value(field,[value] if field=='keywords' else value),ok)
        for v in (False,0.0,'0',None):self.assertFalse(valid_value('creation_date',v))
        self.assertTrue(valid_value('creation_date',0));self.assertTrue(valid_value('favorite',False))
        self.assertFalse(valid_value('favorite',0));self.assertFalse(valid_value('caption','\ud800'))
        self.assertNotEqual(values_hash('é',[]),values_hash('e\u0301',[]))
        self.assertEqual(values_hash(None,['é','e\u0301']),values_hash(None,['e\u0301','é']))
        self.assertNotEqual(values_hash(None,['é']),values_hash(None,['é','e\u0301']))
        for before,after,ok in FIXTURE['revision_cases']:
            body={'revision_before':before,'revision_after':after,'network_allowed':False,'fields':{'caption':{'state':'empty','value':None}}}
            if ok:validate_result(body,before,['caption'])
            else:
                with self.assertRaises(ValueError):validate_result(body,before,['caption'])

    def test_golden_binding_and_strict_plan(self):
        base=FIXTURE['base_plan'];golden=FIXTURE['canonical_binding'].encode('ascii')
        self.assertEqual(canonical_plan_binding(base),golden)
        self.assertEqual(parse_canonical_plan(golden),base)
        self.assertEqual(canonical_plan_binding(dict(reversed(list(base.items())))),golden)
        for label,key,value,ok in FIXTURE['plan_cases']:
            with self.subTest(label=label):
                raw={**base,key:value}
                if ok:self.assertEqual(parse_canonical_plan(canonical_plan_binding(raw)),raw)
                else:
                    with self.assertRaises(ValueError):canonical_plan_binding(raw)
        for bad in (b' '+golden,golden.replace(b'"deadline_seconds":60',b'"deadline_seconds":60.0'),golden.replace(b'"confirmed":true',b'"confirmed":false,"confirmed":true')):
            with self.assertRaises(ValueError):parse_canonical_plan(bad)
        reordered=copy.deepcopy(base);reordered['baseline']['keywords'].reverse()
        self.assertNotEqual(canonical_plan_binding(reordered),golden)
        self.assertNotEqual(canonical_plan_binding({**base,'grant_id':'d'*32}),golden)

    def test_strict_json_ingress(self):
        from fastapi import Request
        app=FastAPI()
        @app.post('/')
        async def read(req:Request):return await bounded_json(req)
        with TestClient(app) as client:
            for raw in (b'{"confirmed":false,"confirmed":true}',b'{"fields":{"caption":null,"caption":null}}',b'{"x":NaN}',b'{"x":1e999}',b'{"x":"\\ud800"}',b'{"x":"\xff"}',b'['*1100+b']'*1100):
                self.assertEqual(client.post('/',content=raw).status_code,422)
            self.assertEqual(client.post('/',content=b'{"caption":"\\ud83d\\ude00","favorite":false}').json(),{'caption':'😀','favorite':False})
