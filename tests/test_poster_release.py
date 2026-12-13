import sys
from pathlib import Path
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'agents/perception'))
import commission_poster_studio as release

class PosterReleaseTests(unittest.TestCase):
    def test_override_exact_single_image(self):
        old=b'services:\n  blackbox-bridge:\n    image: old\n'
        self.assertEqual(release.replace_image(old),old.replace(b'old',release.TAG.encode()))
        for raw in (b'services:\n',old+b'    image: another\n'):
            with self.assertRaises(RuntimeError):release.replace_image(raw)

    def test_retention_fails_closed(self):
        old={'vectors':['v'],'captions':['c'],'keeps':['k'],'jobs':['j'],'policy':'same','activation':['yes']}
        new={**old,'vectors':['v','v2'],'posters':0,'poster_activation':None}
        with patch.object(release,'bridge',return_value=True):
            release.check_retention(old,new)
            for delta in ({'vectors':[]},{'captions':[]},{'keeps':[]},{'policy':'different'},
                          {'activation':None},{'posters':1},{'poster_activation':['enabled']}):
                with self.assertRaises(RuntimeError):release.check_retention(old,{**new,**delta})
        with patch.object(release,'bridge',return_value=False):
            with self.assertRaises(RuntimeError):release.check_retention(old,new)

    def test_activation_refuses_old_image(self):
        with patch.object(release,'inspect',return_value={'Image':release.BASE}), patch.object(release,'api') as api:
            with self.assertRaises(RuntimeError):release.activate()
            api.assert_not_called()


    def test_upgrade_retains_poster_lineage_and_activation(self):
        old={'vectors':['v'],'captions':['c'],'keeps':['k'],'jobs':['j'],'policy':'same','activation':['yes'],
             'posters':1,'poster_ids':['p'],'poster_activation':['qualified']}
        new={**old,'vectors':['v','v2'],'posters':2,'poster_ids':['p','p2']}
        with patch.object(release,'UPGRADE',True),patch.object(release,'bridge',return_value=True):
            release.check_retention(old,new)
            for delta in ({'poster_ids':[]},{'poster_activation':None},{'posters':None}):
                with self.assertRaises(RuntimeError):release.check_retention(old,{**new,**delta})


    def test_readiness_retries_are_concise_and_bounded(self):
        import subprocess
        with patch.object(release,'api',side_effect=[subprocess.CalledProcessError(1,['probe']),{'state':'ready'}]) as api, patch.object(release.time,'sleep'),patch('builtins.print') as report:
            release.wait_ready()
            self.assertEqual(api.call_count,2)
            self.assertTrue(all(c.kwargs.get('quiet') for c in api.call_args_list))
            self.assertIn('readiness pending',report.call_args.args[0])
        # A slow startup can recover beyond the old eight-attempt limit.
        with patch.object(release,'api',side_effect=[OSError('starting')]*9+[{'state':'ready'}]) as api,patch.object(release.time,'sleep'),patch('builtins.print'):
            release.wait_ready()
            self.assertEqual(api.call_count,10)
        with patch.object(release,'api',side_effect=OSError('not ready')) as api,patch.object(release.time,'sleep'),patch('builtins.print'):
            with self.assertRaisesRegex(RuntimeError,'readiness unverified'):release.wait_ready()
            self.assertEqual(api.call_count,40)
        with patch.object(release,'api',side_effect=OSError('not ready')) as api,patch.object(release.time,'monotonic',side_effect=[0,121]),patch.object(release.time,'sleep') as sleep,patch('builtins.print'):
            with self.assertRaisesRegex(RuntimeError,'readiness unverified'):release.wait_ready()
            self.assertEqual(api.call_count,1)
            sleep.assert_not_called()


    def test_chained_upgrade_requires_exact_verified_predecessor_receipt(self):
        import json,tempfile
        from pathlib import Path
        predecessor='a'*40;prior_image='sha256:'+'b'*64
        successor='c'*40;next_image='sha256:'+'d'*64
        with tempfile.TemporaryDirectory() as tmp, patch.multiple(release,
                SOURCE=release.SOURCE,BASE=release.BASE,IMAGE=release.IMAGE,TAG=release.TAG,
                RECEIPT=release.RECEIPT,BACKUP=release.BACKUP,UPGRADE=release.UPGRADE,
                OVERRIDE=Path(tmp)/'candidate.yaml'):
            receipt=release.OVERRIDE.with_name('poster-scheduler-'+predecessor[:7]+'-receipt.json')
            receipt.write_text(json.dumps({'source':predecessor,'image':'wrong','state':'verified'}))
            with self.assertRaises(RuntimeError):release.configure_upgrade(successor,next_image,predecessor,prior_image)
            receipt.write_text(json.dumps({'source':predecessor,'image':prior_image,'state':'verified'}))
            release.configure_upgrade(successor,next_image,predecessor,prior_image)
            self.assertEqual(release.BASE,prior_image)
            self.assertEqual(release.IMAGE,next_image)
            self.assertTrue(release.UPGRADE)


    def test_upgrade_retains_poster_description_ids_and_activation(self):
        old={'vectors':['v'],'captions':['c'],'keeps':['k'],'jobs':['j'],'policy':'same','activation':['yes'],
             'posters':1,'poster_ids':['p'],'poster_activation':['qualified'],
             'poster_description_ids':['description'],'poster_description_activation':['caption-qualified']}
        new={**old,'vectors':['v','v2'],'poster_description_ids':['description','description2']}
        with patch.object(release,'UPGRADE',True),patch.object(release,'bridge',return_value=True):
            release.check_retention(old,new)
            for delta in ({'poster_description_ids':[]},{'poster_description_activation':None}):
                with self.assertRaises(RuntimeError):release.check_retention(old,{**new,**delta})

    def test_render_override_is_exact_and_rejects_duplicate_keys(self):
        raw=b'services:\n  blackbox-bridge:\n    image: old\n'
        overlay=release.render_override(raw)
        self.assertEqual(overlay.count(b'COMPANION_RENDER_OUTPUT_ROOT'),1)
        self.assertEqual(overlay.count(b'COMPANION_RENDER_SOURCE_ROOT'),1)
        self.assertIn(release.TAG.encode(),overlay)
        with self.assertRaises(RuntimeError):
            release.render_override(overlay)
        with self.assertRaises(RuntimeError):
            release.render_override(b'services:\n  blackbox-bridge:\n    image: old')

    def test_render_compose_allowlist(self):
        from copy import deepcopy
        old={'services':{'blackbox-bridge':{'image':'existing','environment':{'INVENTORY_DB':'/var/lib/blackbox/inventory.sqlite3'},'volumes':['existing']},'caddy':{'image':'existing-dashboard'}}}
        updated=deepcopy(old)
        updated['services']['blackbox-bridge']['image']=release.TAG
        updated['services']['blackbox-bridge']['environment'].update(release.RENDER_ENV)
        release.verify_render_configuration(old,updated)
        for altered in (
            {'services':{'blackbox-bridge':{'image':'new'}}},
            {**updated,'networks':{'unapproved':{}}},
            {**updated,'services':{**updated['services'],'caddy':{'image':'replacement'}}},
            {**updated,'services':{**updated['services'],'blackbox-bridge':{**updated['services']['blackbox-bridge'],'volumes':['changed']}}},
        ):
            with self.assertRaises(RuntimeError):
                release.verify_render_configuration(old,altered)
        bad=deepcopy(updated)
        bad['services']['blackbox-bridge']['environment']['COMPANION_RENDER_SOURCE_ROOT']='/var/spool/blackbox'
        with self.assertRaises(RuntimeError):
            release.verify_render_configuration(old,bad)

    def test_render_runtime_preserves_other_env_mounts(self):
        before={'Config':{'Env':['A=B']},'Mounts':['existing']}
        after={'Config':{'Env':['A=B']+[k+'='+v for k,v in release.RENDER_ENV.items()]},'Mounts':['existing']}
        with patch.object(release,'env',side_effect=lambda x:x['Config']['Env']), patch.object(release,'mounts',side_effect=lambda x:x['Mounts']):
            release.verify_render_runtime(before,after)
            for bad in (
                {'Config':{'Env':['A=unexpected']+[k+'='+v for k,v in release.RENDER_ENV.items()]},'Mounts':['existing']},
                {'Config':after['Config'],'Mounts':['changed']},
                {'Config':{'Env':['A=B','COMPANION_RENDER_OUTPUT_ROOT=/tmp/unexpected','COMPANION_RENDER_SOURCE_ROOT='+release.RENDER_SOURCE]},'Mounts':['existing']}
            ):
                with self.assertRaises(RuntimeError):
                    release.verify_render_runtime(before,bad)

    def test_render_storage_validation_only_on_explicit_apply(self):
        with patch.object(release,'validate_render_paths') as private:
            with self.assertRaisesRegex(RuntimeError,'Bridge is already on candidate'):
                release.deploy({'Image':'other'},[],{},enable_render=True)
            private.assert_not_called()


    def test_render_overlay_merges_existing_final_environment(self):
        old=b'services:\n  blackbox-bridge:\n    image: old\n    environment:\n      NATIVE_INTELLIGENCE_INSPECTION: "1"\n      MEDIA_PREPARED_CAPTION_INFERENCE: "1"\n'
        overlay=release.render_override(old)
        self.assertEqual(overlay.count(b'    environment:\n'),1)
        self.assertIn(b'      NATIVE_INTELLIGENCE_INSPECTION: "1"\n',overlay)
        self.assertIn(b'      MEDIA_PREPARED_CAPTION_INFERENCE: "1"\n',overlay)
        self.assertEqual(overlay.count(b'COMPANION_RENDER_SOURCE_ROOT:'),1)
        self.assertEqual(overlay.count(b'COMPANION_RENDER_OUTPUT_ROOT:'),1)
        with self.assertRaises(RuntimeError):
            release.render_override(old+b'  second-service:\n    image: unexpected\n')
